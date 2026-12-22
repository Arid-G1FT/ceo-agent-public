"""Private pipe + protocol fixtures only; no real user, native account or model session."""
from fastapi import HTTPException
import pytest

from services.control_plane import native_broker as broker, native_late_receipt as late
from services.control_plane.host_common import fingerprint
from tests.addendum.test_native_batch_broker import Seats, setup
from tests.addendum.test_desktop_supervisor import link
from tests.addendum.test_native_dispatch import finished, pilot
from tests.addendum.test_native_run import managed, ready


def sub(sid, n, packet):
    return {"seq":n, "prompt":fingerprint(packet), "request":"key-"+sid+"-"+str(n), "scope":fingerprint(["scope",sid,n])}


def test_old_broker_can_report_one_original_receipt_without_reissuing_a_turn(monkeypatch):
    monkeypatch.setattr(broker, "Client", Seats)
    bank = broker.Bank(None)
    transport = link(bank)
    try:
        client = transport.open()
        a,b = [client.seat("fixture") for _ in range(2)]
        native = bank.clients[client.ref]
        native.expect = [a,b]
        pack = {"private":"no packet or answer text in saved metadata"}
        s1,s2 = sub(a,9,pack),sub(b,9,pack)
        got = client.turn_many_tracked([(a,pack),(b,pack)], [s1,s2])
        assert [seat for seat,_ in got] == [a,b]
        assert sorted(native.sent) == sorted([a,b])
        resumed = transport.resume(client.ref)
        proof = resumed.peek_terminal(a,s1)
        assert isinstance(proof,late.LateTerminal) and proof.usage.input_tokens==3
        assert proof.answer_digest == fingerprint({"sid":a}) and not hasattr(proof,"answer")
        assert resumed.peek_terminal(b,s1) is None
        assert resumed.peek_terminal(a,{**s1,"scope":fingerprint("other approval")}) is None
        assert resumed.peek_terminal(a,s1)==proof and sorted(native.sent)==sorted([a,b])
        with pytest.raises(HTTPException):
            resumed.turn_many_tracked([(a,pack)], [s1])
        assert sorted(native.sent)==sorted([a,b])
        other = transport.open()
        assert bank.originals.get(other.ref) is None
        assert "no packet" not in repr(bank.originals[client.ref].latest)
        client.close()
        assert client.ref not in bank.originals
    finally:
        transport.close()
        bank.close()


def test_uncertain_or_changed_seat_never_produces_an_observation():
    store = late.Originals()
    packet = {"goal":"private"}
    s = sub("a",1,packet)
    store.begin([("a",packet)], [s])
    store.finish((("a",None),),[s])
    assert store.peek("a",s) is None
    with pytest.raises(HTTPException):
        store.begin([("a",packet)], [s])
    with pytest.raises(HTTPException):
        store.begin([("a",{"goal":"different"})], [{**s,"seq":2}])
    with pytest.raises(HTTPException):
        late.decode("a",s,{"seat":"b","subject":s,"terminal":None})

@pytest.mark.parametrize("interleave", [False, True, "old-reference"])
def test_kernel_queries_original_broker_only_without_converting_return_into_a_host_effect(managed, interleave):
    from services.control_plane.native_planning import command
    from services.control_plane.native_turn_recovery import inspect_request
    from tests.addendum.test_native_dispatch import CLAIM, split, state, step
    from tests.addendum.test_native_run import run
    p = managed
    for lead in range(3):
        step(p,lead,CLAIM)
        step(p,lead,dict(action="submit",summary="authored split",split=split()))
        step(p,12,dict(action="review",conclusion="PASSED",reason="independent"))
    client = p.team.client
    original = fingerprint(["bank-a","client-a"])
    client.receipt_origin = lambda: original
    seen, cached = [], []
    def execute(calls,subjects):
        rows = []
        for index, ((sid,packet),subj) in enumerate(zip(calls,subjects,strict=True)):
            seen.append(sid)
            ref = "tid-"+str(index)
            if interleave == "old-reference" and index == 1:
                ref = state(p)["engineering"]["execution"][0]["usage"]["ref"].removeprefix("codex:")
            usage = late.ImportedUsage(status="OBSERVED",ref="codex:"+ref,source_ref=f"codex:{sid}:{ref}",
                                       input_tokens=4,output_tokens=2)
            reply = late.Reply(ref,CLAIM,usage)
            if index == 1:
                cached.append((sid,subj,late.LateTerminal(ref,"claim",fingerprint(CLAIM),usage)))
            rows.append((sid,None if index==1 else reply))
        return tuple(rows)
    client.turn_many = lambda calls: pytest.fail("tracked dispatch cannot downgrade")
    client.turn_many_tracked = execute
    reads = []
    def peek(sid,tag):
        reads.append((sid,tag))
        return cached[0][2] if (sid,tag)==cached[0][:2] else None
    client.peek_terminal = peek
    driver=run(p)
    driver.tick()
    s = state(p)
    pending = [t for t in s["engineering"]["execution"] if t["status"]=="RESERVED"]
    assert len(pending)==1 and len(seen)==3
    t = pending[0]
    req = {"op":"reconcile_request","ticket":t["key"]}
    client.receipt_origin = lambda: "different-bank"
    assert command(p.team,req)["reason"] == "MODEL_OUTCOME_UNKNOWN" and not reads
    assert inspect_request(p.db,p.pid,s["authorization"],t["key"])["model"] == "UNKNOWN"
    client.receipt_origin = lambda: original
    if interleave == "old-reference":
        checked=command(p.team,req)
        assert checked["status"]=="CONFLICT" and checked["charged"]==0
        entry=next(t2 for t2 in state(p)["engineering"]["execution"] if t2["key"]==t["key"])
        assert entry["conflict"] and entry["status"]=="REJECTED" and "usage" not in entry
        assert command(p.team,req)["reconciled"] is False
        assert len(reads)==1 and len(seen)==3 and not p.db.get("tasks",t["task"])["attempt_ids"]
        return
    if interleave:
        from services.control_plane.native_turn_recovery import record_terminal
        sid,tag,metadata = cached[0]
        record_terminal(p.db,p.pid,s["authorization"],t,client.peek_terminal(sid,tag),seat=sid)
        raw = late.Reply(metadata.turn,CLAIM,metadata.usage)
        with pytest.raises(HTTPException) as conflict:
            record_terminal(p.db,p.pid,s["authorization"],t,raw,seat=sid,before_apply=True)
        assert conflict.value.status_code == 409 and not p.db.get("tasks",t["task"])["attempt_ids"]
    assert command(p.team,req)["status"] == "RECONCILED_NOT_APPLIED"
    report=inspect_request(p.db,p.pid,s["authorization"],t["key"])
    assert report["model"]=="RETURNED" and report["settlement"]=="REJECTED" and report["effect"]=="UNVERIFIED"
    assert report["usage"]=={"status":"OBSERVED","input_tokens":4,"output_tokens":2}
    assert command(p.team,req)["status"] == "ALREADY_RECORDED"
    assert state(p)["engineering"]["execution"][-2]["charged"] == 6
    assert len(reads)==1 and len(seen)==3 and p.db.get("tasks",t["task"])["attempt_ids"]==[]

def test_older_completion_never_populates_a_newer_slot():
    cache = late.Originals()
    packet = {"x":1}
    before,after = sub("a",1,packet),sub("a",2,packet)
    cache.begin([("a",packet)],[before])
    cache.begin([("a",packet)],[after])
    reply = late.Reply("x",{"action":"claim"},late.ImportedUsage(ref="codex:x"))
    cache.finish([("a",reply)],[before])
    assert cache.peek("a",before) is None and cache.peek("a",after) is None

def test_cached_conflicting_refs_cannot_be_recovered_from_a_sibling(setup):
    client, stub, seats = setup
    orig = stub.turn
    def turn(sid, packet):
        reply = orig(sid,packet)
        if sid == seats[2]:
            return reply
        return late.Reply("collided",reply.answer,late.ImportedUsage(
            ref="codex:collided", status="OBSERVED", source_ref=f"codex:{sid}:collided",
            input_tokens=3, output_tokens=2))
    stub.turn = turn
    calls = [(sid,{}) for sid in seats]
    subs = [sub(sid,7,packet) for sid,packet in calls]
    rows = client.turn_many_tracked(calls,subs)
    assert [r is None for _,r in rows] == [True,True,False]
    assert [client.peek_terminal(sid,key) is None for (sid,_),key in zip(calls,subs)] == [True,True,False]
    assert client.peek_terminal(seats[2],subs[0]) is None
    assert sorted(stub.sent) == sorted(seats)

@pytest.mark.parametrize("owner_pause", [False, True])
def test_original_reconcile_rechecks_same_driver_on_next_tick_only(managed, owner_pause):
    from services.control_plane import native_planning as plan, native_run
    from tests.addendum.test_native_dispatch import CLAIM, split, state, step
    from tests.addendum.test_native_run import run
    p = managed
    for lead in range(3):
        step(p,lead,CLAIM)
        step(p,lead,dict(action="submit",summary="split",split=split()))
        step(p,12,dict(action="review",conclusion="PASSED",reason="independent"))
    client = p.team.client
    client.receipt_origin = lambda: fingerprint(["old-bank","same-client"])
    sent, cached = [], {}
    def many(calls,subjects):
        wave = len(sent)
        sent.append([tag["request"] for tag in subjects])
        out = []
        for i,((sid,packet),tag) in enumerate(zip(calls,subjects,strict=True)):
            turn = f"returned-{wave}-{i}"
            usage = late.ImportedUsage(status="OBSERVED",ref="codex:"+turn,source_ref=f"codex:{sid}:{turn}",
                                       input_tokens=2,output_tokens=1)
            cached[(sid,tag["request"])] = late.LateTerminal(turn,"claim",fingerprint(CLAIM),usage)
            out.append((sid, None if not wave else late.Reply(turn,CLAIM,usage)))
        return tuple(out)
    client.turn_many_tracked = many
    client.turn_many = lambda calls: pytest.fail("no untracked redispatch")
    client.peek_terminal = lambda sid,tag: cached.get((sid,tag["request"]))
    driver = run(p)
    driver.tick()
    assert driver.status == "RECONCILE" and len(sent) == 1 and len(sent[0]) == 3
    driver.tick()
    assert len(sent) == 1
    run_id = driver.run_id
    if owner_pause:
        control = native_run.view(state(p),p.team)["control"]
        native_run.control(p.db,p.team,"pause",control,owner=lambda s: True)
    for key in sent[0]:
        assert plan.command(p.team,{"op":"reconcile_request","ticket":key})["status"] == "RECONCILED_NOT_APPLIED"
    settled = state(p)
    assert len(sent)==1 and driver.run_id==run_id
    assert native_run.view(settled,p.team)["status"] == ("PAUSED" if owner_pause else "RUNNING")
    if not owner_pause:
        # A crash after SQLite commit but before an in-memory status update is safely recoverable.
        driver.status = "RECONCILE"
        assert plan.command(p.team, {"op":"reconcile_request","ticket":sent[0][0]})["status"] == "ALREADY_RECORDED"
        assert driver.status == "RUNNING" and len(sent) == 1
    assert all(not p.db.get("tasks",t["task"])["attempt_ids"] for t in settled["engineering"]["execution"][-3:])
    driver.tick()
    assert len(sent)==(1 if owner_pause else 2)
    if not owner_pause:
        assert set(sent[0]).isdisjoint(sent[1]) and all(t["status"]=="APPLIED" for t in state(p)["engineering"]["execution"][-3:])

def test_returned_reference_from_previous_wave_is_marked_conflicting_without_recharging(managed):
    from tests.addendum.test_native_dispatch import CLAIM, split, state, step
    from tests.addendum.test_native_run import run
    p=managed
    for lead in range(3):
        step(p,lead,CLAIM)
        step(p,lead,dict(action="submit",summary="split",split=split()))
        step(p,12,dict(action="review",conclusion="PASSED",reason="independent"))
    waves=[]
    def many(calls):
        n=len(waves)
        waves.append(list(calls))
        out=[]
        for i,(sid,packet) in enumerate(calls):
            ref = "w0-0" if n and i==0 else f"w{n}-{i}"
            use = late.ImportedUsage(status="OBSERVED",ref="codex:"+ref,source_ref=f"codex:{sid}:{ref}",input_tokens=2,output_tokens=1)
            out.append((sid,late.Reply(ref, CLAIM if not n else {"action":"heartbeat"}, use)))
        return tuple(out)
    p.team.client.turn_many=many
    driver=run(p)
    driver.tick()
    driver.tick()
    ledger = state(p)["engineering"]["execution"]
    original,next_wave = ledger[-6:-3],ledger[-3:]
    assert len(waves)==2 and original[0]["usage"]["ref"]=="codex:w0-0" and original[0]["charged"]==3
    assert next_wave[0]["status"]=="REJECTED" and next_wave[0]["conflict"] and next_wave[0]["charged"]==0
    assert "usage" not in next_wave[0] and "action" not in next_wave[0] and next_wave[0]["duplicate"]==fingerprint("codex:w0-0")
    driver.tick()
    assert len(waves)==2 and driver.status=="RECONCILE"
