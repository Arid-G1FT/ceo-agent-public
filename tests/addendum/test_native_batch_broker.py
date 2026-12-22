"""Offline broker-boundary checks. No native subprocess, account, or provider."""
from threading import Barrier, Event

import pytest
from fastapi import HTTPException

from services.control_plane import native_broker as broker
from services.control_plane.codex_account import AccountCheckFailure
from services.control_plane.codex_session import Reply, TurnFailure, TurnNotStarted
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_desktop_supervisor import Stub, link


def receipt(sid):
    turn = "turn-" + sid
    return ImportedUsage(ref="codex:" + turn, status="OBSERVED", input_tokens=3, output_tokens=2,
                         source_ref=f"codex:{sid}:{turn}")


class Seats(Stub):
    correlated_turns = True

    def __init__(self, desktop):
        super().__init__(desktop)
        self.sent, self.checked = [], []
        self.refuse = None
        self.barrier = None
        self.expect = []
        self.completed = Event()

    def preflight_turn(self, sid):
        self.checked.append(sid)
        if sid == self.refuse:
            raise AccountCheckFailure("ACCOUNT_CHANGED")

    def turn(self, sid, packet):
        self.sent.append(sid)
        assert self.checked == self.expect
        if self.barrier:
            self.barrier.wait(timeout=3)
        if packet.get("wait"):
            assert self.completed.wait(3)
        else:
            self.completed.set()
        how = packet.get("how")
        if how == "unsent":
            raise TurnNotStarted("AUTH_REJECTED")
        if how == "failed":
            raise TurnFailure(receipt(sid), "CONTEXT_COMPACTED", compacted=True)
        if how == "lost":
            raise OSError("nonpublic detail")
        if how == "uncertain":
            raise RuntimeError("nonpublic detail")
        return Reply("turn-" + sid, {"sid": sid}, receipt(sid))


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr(broker, "Client", Seats)
    bank = broker.Bank(None)
    transport = link(bank)
    try:
        client = transport.open()
        sids = [client.seat("unit") for _ in range(3)]
        stub = bank.clients[client.ref]
        stub.expect = sids
        yield client, stub, sids
    finally:
        transport.close()
        bank.close()


def test_three_correlated_turns_cross_one_pipe_and_overlap(setup):
    client, stub, sids = setup
    stub.barrier = Barrier(3)
    got = client.turn_many([(sid, {"wait": i == 0}) for i, sid in enumerate(sids)])
    assert isinstance(got, tuple) and [sid for sid, _ in got] == sids
    assert sorted(stub.sent) == sorted(sids)
    for sid, reply in got:
        assert (reply.turn, reply.answer, reply.usage) == ("turn-" + sid, {"sid": sid}, receipt(sid))


def test_partial_results_preserve_refusal_usage_and_unknown_independently(setup):
    client, stub, sids = setup
    for unknown in ("lost", "uncertain"):
        got = client.turn_many(list(zip(sids, [{"how":"unsent"}, {"how":"failed"}, {"how":unknown}])))
        a, b, c = (value for _, value in got)
        assert isinstance(a, TurnNotStarted) and a.reason == "AUTH_REJECTED"
        assert isinstance(b, TurnFailure) and b.reason == "CONTEXT_COMPACTED" and b.compacted
        assert b.usage == receipt(sids[1]) and c is None
        assert sorted(stub.sent) == sorted(sids)  # the broker never retries
        stub.checked.clear()
        stub.sent.clear()


def test_known_unsent_preflight_failure_starts_no_peer(setup):
    client, stub, sids = setup
    stub.refuse = sids[-1]
    result = client.turn_many([(sid, {}) for sid in sids])
    assert all(isinstance(value, TurnNotStarted) and value.reason == "ACCOUNT_CHANGED" for _, value in result)
    assert not stub.sent


@pytest.mark.parametrize("case", ["empty", "four", "repeat", "other", "shape", "raw"])
def test_invalid_requests_fail_before_first_send_on_either_side(setup, case):
    client, stub, (a,b,c) = setup
    bad = {"empty": [], "four":[(a,{}),(b,{}),(c,{}),(a,{})], "repeat":[(a,{}),(a,{})],
           "other":[(a,{}),("not-this-connection",{})], "shape":[(a,[]), (b,{})], "raw":"turn"}[case]
    for submit in [client.turn_many, lambda calls: client.link.call("turn_many", client.ref, calls)]:
        with pytest.raises(HTTPException):
            submit(bad)
    assert not stub.checked and not stub.sent


def test_serial_only_clients_cannot_dispatch_parallel_turns(setup):
    client, stub, sids = setup
    stub.correlated_turns = False
    with pytest.raises(HTTPException):
        client.turn_many([(s, {}) for s in sids])
    assert not stub.sent


class Wire:
    def __init__(self, reply):
        self.reply, self.calls = reply, 0

    def call(self, op, ref, calls, *, client):
        assert op == "turn_many" and ref == "connection"
        self.calls += 1
        return self.reply


def done(sid, **update):
    return {"turn":"turn-" + sid, "answer":None, "usage":receipt(sid).model_dump(mode="json"), **update}


def decode(raw):
    wire = Wire(raw)
    client = broker.Connected(wire, "connection")
    client.threads = {"a":"unit", "b":"unit"}
    try:
        return client.turn_many([("a", {}),("b", {})])
    finally:
        assert wire.calls == 1


@pytest.mark.parametrize("bad", [
    None, [], [["b",done("b")],["a",done("a")]], [["a",done("a")],["a",done("a")]],
    [["a",done("b")],["b",{"unknown":True}]],
    [["a",{"unknown":1}],["b",done("b")]], [["a",{"unknown":True,"unsent":"AUTH_REJECTED"}],["b",done("b")]],
    [["a",{"unsent":"BAD_REASON"}],["b",done("b")]], [["a",done("a",turn="other")],["b",done("b")]],
    [["a",done("a",native_timing={"started_at":3,"completed_at":2})],["b",done("b")]],
    [["a",done("a",native_timing={"started_at":True,"completed_at":2})],["b",done("b")]],
    [["a",done("a",native_timing={"started_at":1,"completed_at":2,"duration_ms":-1})],["b",done("b")]],
    [["a",{"failed":"TURN_FAILED","usage":receipt("b").model_dump(mode="json"),"compacted":False}],["b",done("b")]],
])
def test_malformed_or_unbound_batch_is_indeterminate_not_replayed(bad):
    with pytest.raises(OSError):
        decode(bad)


def test_only_original_provider_timing_is_carried(monkeypatch, setup):
    client, stub, sids = setup
    original = stub.turn
    timing = {"started_at":123, "completed_at":125, "duration_ms":1610}
    def timed(sid, packet):
        reply = original(sid, packet)
        return Reply(reply.turn, reply.answer, reply.usage, timing if sid == sids[0] else None)
    monkeypatch.setattr(stub, "turn", timed)
    got = client.turn_many([(sid,{}) for sid in sids])
    assert [r.native_timing for _, r in got] == [timing, None, None]


def test_pipe_to_native_transport_interleaves_bound_offline_seats():
    from concurrent.futures import ThreadPoolExecutor
    import json
    from types import SimpleNamespace
    from tests.addendum.test_native_parallel_transport import Wire as NativeWire

    class Script(NativeWire):
        def write(self, raw):
            frame = json.loads(raw)
            if frame.get("method") == "account/read":
                self.emit({"id": frame["id"], "result": {"requiresOpenaiAuth": True,
                           "account": {"type": "chatgpt"}, "userId": "fixture"}})
            else:
                super().write(raw)

    script = Script()
    bank = broker.Bank(SimpleNamespace(process=lambda *a, **kw: script))
    pipe = link(bank)
    try:
        client = pipe.open()  # Real account binding compares a fixed synthetic identifier only.
        seats = ["red", "green", "blue"]
        bank.clients[client.ref].threads = {s: "fixture" for s in seats}
        client.threads = dict(bank.clients[client.ref].threads)
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(client.turn_many, [(s, {"seat": s}) for s in seats])
            try:
                assert script.ready.wait(3), "all three starts must reach native stdio before replying"
                for sid in reversed(seats):
                    turn = f"turn-{sid}"
                    script.emit({"id": script.starts[sid], "result": {"turn": {"id": turn}}})
                    base = {"threadId": sid, "turnId": turn}
                    script.emit({"method": "thread/tokenUsage/updated", "params": {**base, "tokenUsage": {
                        "last": {"inputTokens": 3, "outputTokens": 2, "totalTokens": 5}}}})
                    script.emit({"method": "item/completed", "params": {**base, "item": {
                        "type": "agentMessage", "text": json.dumps({"sid": sid})}}})
                    script.emit({"method": "turn/completed", "params": {**base, "turn": {
                        "id": turn, "status": "interrupted" if sid == "green" else "completed",
                        "items": [], "startedAt": 100, "completedAt": 102}}})
                outcomes = result.result(timeout=3)
                assert [s for s, _ in outcomes] == seats
                for sid, value in outcomes:
                    assert value.usage == receipt(sid)
                    if sid == "green":
                        assert isinstance(value, TurnFailure)
                    else:
                        assert value.answer == {"sid": sid}
                        assert value.native_timing == {"started_at": 100, "completed_at": 102}
            finally:
                script.output.put(None)
    finally:
        script.output.put(None)
        pipe.close()


@pytest.mark.parametrize("raw", [[], {}, {"value": [], "unsent": "AUTH_REJECTED"},
                                 {"unsent": "AUTH_REJECTED"}, {"interrupted": 0}, {"error": "403"}])
def test_batch_rejects_malformed_outer_frame_and_never_sends_again(raw):
    import json
    class Pipe:
        sends = 0

        def send_bytes(self, body):
            self.sends += 1

        def recv_bytes(self, limit):
            return json.dumps(raw).encode()
    pipe = Pipe()
    c = broker.Connected(broker.Link(pipe), "fixture")
    c.threads = {"seat": "fixture"}
    with pytest.raises(OSError):
        c.turn_many([("seat", {})])
    assert pipe.sends == 1


def test_duplicate_terminal_reference_is_uncertain_even_without_usage_source():
    value = {"turn": "same", "answer": {}, "usage": ImportedUsage(ref="codex:same").model_dump(mode="json")}
    assert decode([["a", value], ["b", value]]) == (("a", None), ("b", None))


@pytest.mark.parametrize("all_conflict", [False, True])
def test_duplicate_provider_reference_holds_every_conflict_only_no_replay(setup, all_conflict):
    client, stub, seats = setup
    original = stub.turn
    def collide(sid, packet):
        reply = original(sid, packet)
        if all_conflict or sid != seats[2]:
            usage = ImportedUsage(ref="codex:shared", status="OBSERVED",
                                  source_ref=f"codex:{sid}:shared", input_tokens=3, output_tokens=2)
            if sid == seats[1]:
                raise TurnFailure(usage, "CONTEXT_COMPACTED", compacted=True)
            return Reply("shared", reply.answer, usage)
        return reply
    stub.turn = collide
    rows = client.turn_many([(sid, {}) for sid in seats])
    assert [sid for sid, _ in rows] == seats
    assert rows[0][1] is None and rows[1][1] is None
    if all_conflict:
        assert rows[2][1] is None
    else:
        kept = rows[2][1]
        assert kept.turn == "turn-"+seats[2] and kept.usage == receipt(seats[2])
    assert sorted(stub.sent) == sorted(seats)


def test_loss_is_not_zero_usage_and_keeps_healthy_sibling_receipts(setup):
    client, stub, sids = setup
    got = dict(client.turn_many([(s, {"how": "lost" if s == sids[1] else "ok"}) for s in sids]))
    assert got[sids[1]] is None
    assert got[sids[0]].usage == receipt(sids[0]) and got[sids[2]].usage == receipt(sids[2])
    assert sorted(stub.sent) == sorted(sids)


def test_real_seat_from_another_connection_is_not_eligible(setup):
    client, stub, sids = setup
    other = client.link.open()
    try:
        foreign = other.seat("unit")
        with pytest.raises(HTTPException) as error:
            client.link.call("turn_many", client.ref, [[sids[0], {}], [foreign, {}]])
        assert error.value.status_code == 403 and not stub.sent and not stub.checked
    finally:
        other.close()


@pytest.mark.parametrize("after_enqueue", [False, True])
def test_submit_failure_preserves_sibling_and_does_not_invent_retry(monkeypatch, setup, after_enqueue):
    client, stub, sids = setup
    original = broker.ThreadPoolExecutor.submit
    attempted = []

    def submit(pool, fn, sid, packet):
        attempted.append(sid)
        if len(attempted) == 2:
            if after_enqueue:
                original(pool, fn, sid, packet)
            raise RuntimeError("fixture: no thread resource")
        return original(pool, fn, sid, packet)

    monkeypatch.setattr(broker.ThreadPoolExecutor, "submit", submit)
    responses = dict(client.turn_many([(sid, {}) for sid in sids]))
    assert responses[sids[0]].usage == receipt(sids[0])
    assert responses[sids[1]] is None  # even if the broker cannot observe the submitted future
    assert isinstance(responses[sids[2]], TurnNotStarted)
    assert responses[sids[2]].reason == "CONNECTION_UNAVAILABLE"
    assert attempted == sids[:2]
    assert sorted(stub.sent) == sorted(sids[:2] if after_enqueue else sids[:1])
