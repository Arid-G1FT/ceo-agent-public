"""Offline fixtures only: real pipe/process, isolated ledger, synthetic SDK, no model or native owner."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from services.control_plane import native_direct_meter as funding, native_dsh_interruption as diag
from services.control_plane.dsh_native_team import ClosedDshSeat, DshProjectClient
from services.control_plane.dsh_sdk_pipe import PrivateDshPipe, DshUnavailable
from services.control_plane.host_common import fingerprint
from tests.addendum.test_dsh_external_window import kit, grant, book, row


async def make(case,sid):
    proc=await asyncio.create_subprocess_exec(sys.executable,str(Path(__file__).with_name("dsh_interruption_stream.py")),case,
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
    pipe=PrivateDshPipe(proc, SimpleNamespace(version="fixture"), Path(__file__).parent)
    pipe.session_id=sid
    seat=ClosedDshSeat(pipe,provider="fixture",model="fixture",effort="max",server_version="fixture")
    seat.startup_receipt=fingerprint(["synthetic",sid])
    seat.sdk_output_tokens=512
    seat._confirmed=True;seat._last_seq=28
    return seat


@pytest.mark.parametrize("case,code,phase,seq",[
    ("eof","STDOUT_EOF","WAIT_RPC",33), ("wait-error","SDK_RPC_ERROR","WAIT_RPC",33),
    ("provider-reported-error","HOST_REPORTED_ERROR","WAIT_RPC",34), ("frame","FRAME_DECODING","WAIT_RPC",33),
    ("correlation","RESPONSE_CORRELATION","WAIT_RPC",33), ("wrong-seat","EVIDENCE_REJECTED","WAIT_RPC",33),
    ("seq-gap","EVIDENCE_REJECTED","WAIT_RPC",33), ("before-ack-eof","STDOUT_EOF","PROMPT_RPC",28),
    ("deadline","LOCAL_DEADLINE","WAIT_RPC",33)])
def test_started_exchange_reports_only_host_observations(case,code,phase,seq):
    async def run():
        sid=str(uuid4()); seat=await make(case,sid)
        bank=object.__new__(DshProjectClient);bank._seats={sid:seat}
        sent=[]; acks=[]; packet={"goal":"PRIVATE_TEST_CONTENT"}
        def before(): sent.append(True)
        before.observation_token=object()
        before.on_prompt_ack=lambda sid,mid:acks.append(mid)
        try:
            with pytest.raises(DshUnavailable):
                await seat.propose(packet,timeout=1.5 if case=="deadline" else 8,before_send=before)
            obs=bank.interrupted_call(sid,packet,before)
            assert (obs["failure_class"],obs["phase"],obs["native_seq"])==(code,phase,seq)
            assert obs["matched_user_message"] == bool(acks) and sent==[True]
            assert obs["prompt_ref"]==(fingerprint(acks[0]) if acks else None)
            assert obs["prior_zero_tool_seat"] and not obs["native_completed"]
            assert "PRIVATE_TEST_CONTENT" not in repr(obs) and not seat._pipe.live()
            assert bank.interrupted_call(sid,packet,lambda:None) is None
            assert bank.recovery_fence(sid, fingerprint({})) is None
            fence=bank.recovery_fence(sid, fingerprint(packet))
            assert fence["process_reaped"] and fence["observation_ref"]==fingerprint(obs)
            with pytest.raises(DshUnavailable): await seat.propose(packet,before_send=before)
            assert sent==[True] and seat._pipe._proc.returncode is not None
        finally:
            await seat.close()
    asyncio.run(run())


def test_actual_private_pipe_keeps_original_ledger_and_no_second_charge(kit,monkeypatch):
    db,team,*_=kit
    # Real private-bank class and raw process. Only entry, pre-admission and model transport
    # use synthetic offline fixtures. Reuse a nominal worker to test the ledger contract.
    old=team.client; b=object.__new__(DshProjectClient);b.pid=team.pid
    for method in ("funding_route","control_evidence","sdk_output_limit"):
        setattr(b,method,getattr(old,method))
    b.actors={"r1":team.actors[0],"w1":team.actors[1],"r2":team.actors[2]}
    team.client=b
    def turn(sid,packet,*,sdk_output_tokens,before_send):
        async def run():
            seat=await make("eof",sid); b._seats={sid:seat}
            try: await seat.propose(packet,before_send=before_send,timeout=10)
            finally: await seat.close()
        return asyncio.run(run())
    b.turn_metered=turn
    grant(kit); pkt=book(kit)
    with pytest.raises(DshUnavailable):funding.turn(db,team,"k","w1",pkt)
    value=diag.inspect(db,"p","k")
    assert value["phase"]=="STARTED" and value["cost_status"]=="PENDING" and value["old_outcome"]=="UNKNOWN"
    assert value["diagnostic"]["failure_class"]=="STDOUT_EOF" and value["diagnostic"]["native_seq"]==33
    assert value["prompt_ref"]==value["diagnostic"]["prompt_ref"] and value["diagnostic"]["matched_user_message"]
    assert value["diagnostic"]["observation_ref"]==b.recovery_fence("w1",fingerprint(pkt))["observation_ref"]
    for name in ("input_tokens","output_tokens","provider_ref"): assert name not in row(kit)
    assert row(kit)["billed_micros"] is None
    with pytest.raises(HTTPException):book(kit,key="retry")
    with pytest.raises(HTTPException):diag.inspect(db,"other","k")
    assert diag.inspect(db,"p","k")==value
    with db.connect() as con:
        con.execute("DELETE FROM events WHERE event_id=?",(row(kit)["interruption_ref"],))
    with pytest.raises(HTTPException,match="incomplete interruption"):diag.inspect(db,"p","k")


def test_preinstrumentation_started_row_is_not_reconstructed_or_settled(kit):
    db,t,*_=kit; grant(kit); pkt=book(kit)
    funding.start_for_transport(db,t,"k","w1",pkt)
    saved=row(kit); view=diag.inspect(db,t.pid,"k")
    assert view["diagnostic"] is None and view["prompt_ref"] is None
    assert view["phase"]=="STARTED" and view["cost_status"]=="PENDING" and not view["automatic_replay"]
    assert saved==row(kit)


def test_receipt_for_different_message_cannot_settle_acknowledged_turn(kit):
    from tests.addendum.test_dsh_external_window import observed
    db,t,*_=kit
    grant(kit); pkt=book(kit)
    funding.start_for_transport(db,t,"k","w1",pkt)
    r=row(kit)
    db.update("settings",r["setting_id"],{"native_prompt_ref":fingerprint("original-message")},expected_version=r["version"])
    with pytest.raises(HTTPException,match="not attributable"):
        funding._observe(db,t,"k","w1",observed("w1","different-message"))
    assert row(kit)["phase"]=="STARTED" and "input_tokens" not in row(kit)


def test_durable_ack_is_not_a_terminal_or_authority_for_fresh_paid_turn(kit):
    db,t,*_=kit
    grant(kit);pkt=book(kit); funding.start_for_transport(db,t,"k","w1",pkt)
    bank=object.__new__(DshProjectClient);bank.pid=t.pid;bank.actors={"w1":t.actors[1]}
    t.client=bank;mid=str(uuid4())
    diag.prompt_ack(db,t,"k","w1",pkt,mid)
    for sid,p,second in [("w1",pkt,mid),("w1",pkt,str(uuid4())),("w1",{"foreign":1},mid)]:
        with pytest.raises(HTTPException):diag.prompt_ack(db,t,"k",sid,p,second)
    assert diag.inspect(db,"p","k")["diagnostic"] is None and row(kit)["phase"]=="STARTED"


def test_known_local_rejection_precedes_funding_hook_no_dispatch():
    from services.control_plane.codex_session import TurnNotStarted
    b=object.__new__(DshProjectClient); actual=[]
    def refused(sid): raise HTTPException(403,"synthetic disconnected seat")
    b.preflight_turn=refused
    b._send=lambda *a,**kw:actual.append("sent")
    with pytest.raises(TurnNotStarted):
        b.turn_metered("unavailable",{},sdk_output_tokens=40,before_send=lambda:actual.append("funded"))
    assert actual==[]


def test_orphaned_hold_is_not_a_signed_workbench_history(tmp_path):
    from services.control_plane import workbench_external_funding, native_admission
    from services.control_plane.store import Store
    db=Store(tmp_path/"readonly.sqlite")
    state={"project_id":"p","pending":"ticket","authorization":"original","revoked":False,"stage":"PROPOSE",
           "engineering":{"initial_roster":{"kind":"INITIAL"}}}
    team=SimpleNamespace(pid="p",mode="INITIAL",direct_external_project_id="p",seat_verifier=native_admission.DSH)
    rid=funding._row_id("p","ticket")
    db.insert("settings",dict(setting_id=rid,project_id="p",key="ticket",kind="planning",session="seat",
                        phase="STARTED",cost_status="PENDING",packet="body",original="original",direct_window="old"))
    before=db.get("settings",rid)
    # An orphaned synthetic row is enough only for an internal storage check,
    # never for a project presentation without the genuine signed window.
    assert diag.suspended_planning(db,state)["interruption"]["phase"]=="NO_SAVED_DIAGNOSTIC"
    assert workbench_external_funding.historical_hold(db,state,team) is None
    assert db.get("settings",rid)==before


def test_terminal_aborted_is_not_classified_as_local_timeout_or_provider_error():
    from services.control_plane.dsh_sdk_pipe import _ProbeEvents
    for kind,code in {"aborted":"HOST_ABORTED","max-tokens":"HOST_OUTPUT_LIMIT","interrupted":"HOST_INTERRUPTED",
                      "blocked":"HOST_BLOCKED","forked":"HOST_FORKED","nonstandard":"EVIDENCE_REJECTED"}.items():
        events=_ProbeEvents("seat","prov","model","max");events.armed=True;events.start_turn=1
        with pytest.raises(DshUnavailable) as err:
            events.observe("session.event",{"sessionId":"seat","event":{"seq":2,"type":"turn/end",
                          "data":{"turn":1,"reason":{"kind":kind,"message":"PRIVATE_TEST_CONTENT"}}}})
        assert err.value.code==code and events.end_turn is None
        assert "PRIVATE_TEST_CONTENT" not in str(err.value)


def test_only_same_completed_pipe_can_peek_lost_commit_without_applying_or_charging(tmp_path):
    from threading import Thread
    from services.control_plane import native_admission
    from services.control_plane.store import Store
    db=Store(tmp_path/"return-before-commit.sqlite")
    pid="p"; key="original"; sid=str(uuid4()); packet={"goal":"fixture"}
    who={"harness":"dsh","provider_session_id":sid,"agent_id":sid}
    actor=fingerprint(who);db.insert("host_capabilities",dict(capability_id=actor,declaration={"identity":who}))
    rid=funding._row_id(pid,key)
    db.insert("settings",dict(setting_id=rid,project_id=pid,key=key,actor=actor,kind="planning",session=fingerprint(sid),
        phase="STARTED",cost_status="PENDING",packet=fingerprint(packet),original="stored-packet",direct_window="scope",
        project_version=3,billed_micros=None))
    bank=object.__new__(DshProjectClient);bank.pid=pid;bank._latest_usage={};bank.actors={sid:actor}
    team=SimpleNamespace(client=bank,pid=pid,seat_verifier=native_admission.DSH)
    bank.loop=asyncio.new_event_loop();thread=Thread(target=bank.loop.run_forever,daemon=True);thread.start()
    seat=asyncio.run_coroutine_threadsafe(make("happy",sid),bank.loop).result(timeout=10)
    try:
        bank._seats={sid:seat};bank.preflight_turn=lambda s:None  # Other roles are out of this offline unit's scope.
        def start(): start.booking_ref=diag.booking_ref(db.get("settings",rid))
        start.on_prompt_ack=lambda s,mid:diag.prompt_ack(db,team,key,s,packet,mid)
        assert diag.peek_original_usage(db,team,key) is None
        reply=bank.turn_metered(sid,packet,sdk_output_tokens=512,before_send=start)
        assert reply.answer=={"sample":"PRIVATE_TEST_CONTENT"}
        before=db.get("settings",rid)
        value=diag.peek_original_usage(db,team,key)
        assert value=={"status":"ORIGINAL_HOST_USAGE_OBSERVED","input_tokens":22,"output_tokens":7,
                       "observed_steps":1,"cost_status":"PENDING","settled":False,"proposal_applied":False}
        assert "PRIVATE_TEST_CONTENT" not in repr(bank._latest_usage)
        assert db.get("settings",rid)==before and not db.list("native_turn_terminals")
        assert diag.peek_original_usage(db,team,key)==value  # idempotent, read-only
        db.update("settings",rid,{"native_prompt_ref":fingerprint("other")},expected_version=before["version"])
        assert diag.peek_original_usage(db,team,key) is None
        other=object.__new__(DshProjectClient);other.pid=pid;other._seats={};other.actors={};other._latest_usage={}
        assert diag.peek_original_usage(db,SimpleNamespace(client=other,pid=pid,seat_verifier=native_admission.DSH),key) is None
    finally:
        asyncio.run_coroutine_threadsafe(seat.close(),bank.loop).result(timeout=8)
        bank.loop.call_soon_threadsafe(bank.loop.stop);thread.join(timeout=8);bank.loop.close()
