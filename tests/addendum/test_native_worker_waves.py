"""Kernel fixture orders on isolated SQLite. This suite never measures live provider overlap."""
from services.control_plane import native_parallel
from tests.addendum.test_native_dispatch import CLAIM, approved, board, finished, pilot, split, state, step
from tests.addendum.test_native_run import managed, run, ready


def test_graph_rejects_cycle_or_alias_and_excludes_dependent_jobs():
    from fastapi import HTTPException
    import pytest

    with pytest.raises(HTTPException):
        native_parallel.graph({"one": ["two"], "two": ["one"]})
    with pytest.raises(HTTPException):
        native_parallel.graph({"one": ["foreign"]})
    assert native_parallel.graph({"one": [], "two": ["one"]})["two"] == {"one"}
    assert native_parallel.conflicts(["out/UI"], ["OUT/ui/view.js"])
    assert not native_parallel.conflicts(["out/UI"], ["out/UI2"])
    with pytest.raises((HTTPException, ValueError)):
        native_parallel.conflicts(["out/../UI"], ["out/Q"])


def test_real_board_selects_disjoint_ready_authored_orders(managed):
    p = managed
    for lead in range(3):
        step(p, lead, CLAIM)
        step(p, lead, dict(action="submit", summary="split", split=split()))
        step(p, 12, dict(action="review", conclusion="PASSED", reason="real split"))
    rows = board(p)["orders"]
    selected = native_parallel.select(p.db, state(p), rows)
    assert len(selected) == 3
    assert len({actor for actor, row in selected}) == 3
    assert all(row["kind"] == "worker" and not row["waiting_for"] for actor, row in selected)


import pytest


@pytest.mark.parametrize("fault", ["ok", "unknown_middle", "duplicate_receipt", "cancel_unsent", "paused", "lost_pipe"])
def test_managed_wave_books_before_send_then_reconciles_individual_worker_orders(managed, fault):
    from services.control_plane import native_receipt
    from services.control_plane.codex_session import Reply
    from services.control_plane.planning.contracts import ImportedUsage

    p = managed
    for lead in range(3):
        step(p, lead, CLAIM)
        step(p, lead, dict(action="submit", summary="split", split=split()))
        step(p, 12, dict(action="review", conclusion="PASSED", reason="signed by reviewer"))
    grouped = []

    def many(calls):
        reservations = [t for t in state(p)["engineering"]["execution"] if t["status"] == "RESERVED"]
        assert len(reservations) == len(calls) == 3
        assert len({t["task"] for t in reservations}) == len({t["actor"] for t in reservations}) == 3
        assert len({t["dispatch"]["batch"] for t in reservations}) == 1
        grouped.extend(reservations)
        if fault == "lost_pipe":
            raise OSError("fixture: transport unavailable")
        if fault == "paused":
            from services.control_plane import native_run
            record = state(p)["engineering"]["autonomy"]
            native_run.control(p.db, p.team, "pause", native_run._control(record))
        returned = []
        for index, (sid, _) in enumerate(calls):
            ref = "wave-" + (calls[0][0] if fault == "duplicate_receipt" and index < 2 else sid)
            reply = Reply(ref, CLAIM, ImportedUsage(ref="codex:"+ref, status="OBSERVED",
                          source_ref="codex:"+sid+":"+ref, input_tokens=5, output_tokens=2),
                          {"started_at": 150, "completed_at": 153})
            if fault == "unknown_middle" and index == 1:
                reply = None
            if fault == "cancel_unsent" and index == 0:
                from services.control_plane.codex_session import TurnNotStarted
                reply = TurnNotStarted("CONNECTION_UNAVAILABLE")
            returned.append((sid, reply))
        return tuple(returned)

    p.team.client.turn_many = many
    driver = run(p)
    driver.tick()
    assert len(grouped) == 3
    s = state(p)
    turns = [t for t in s["engineering"]["execution"] if t["key"] in {g["key"] for g in grouped}]
    assert len(turns) == (2 if fault == "cancel_unsent" else 3)
    expected = {"ok": ["APPLIED"]*3, "unknown_middle": ["APPLIED", "RESERVED", "APPLIED"],
                "duplicate_receipt": ["RESERVED", "RESERVED", "APPLIED"], "cancel_unsent": ["APPLIED"]*2,
                "paused": ["REJECTED"]*3, "lost_pipe": ["RESERVED"]*3}[fault]
    assert [t["status"] for t in turns] == expected
    if fault in ("unknown_middle", "duplicate_receipt", "lost_pipe"):
        pending = [t for t in turns if t["status"] == "RESERVED"]
        shown = board(p)["execution"]
        assert shown["blocked"] and shown["actor"] == pending[0]["actor"] and shown["status"] == "RESERVED"
        assert shown["pending_orders"] == [{k: t[k] for k in ("task", "actor", "status", "reserved")} for t in pending]
        assert shown["reserved"] == sum(t["reserved"] for t in pending)
    for entry in turns:
        if entry["status"] == "RESERVED":
            assert "usage" not in entry and entry["reserved"] > 0 and not entry["attempt"]
        if entry["status"] == "APPLIED":
            assert entry["action"] == "claim" and entry["charged"] == 7
            assert entry["native_turn_timing"] == {"started_at": 150, "completed_at": 153}
            aid = p.db.get("attempts", entry["attempt"])
            assert aid["task_id"] == entry["task"] and aid["status"] == "RUNNING"
    native_receipt.history(p.db, s, checkpoint="RESERVED" not in expected)
    if "RESERVED" in expected:
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            native_receipt.history(p.db, s, checkpoint=True)


def test_keyed_accounting_rejects_false_order_and_foreign_settlement():
    from services.control_plane.host_common import fingerprint
    from fastapi import HTTPException
    from copy import deepcopy

    ledger = [dict(key="ticket-"+str(i), actor="worker-"+str(i), task="order-"+str(i), at=str(i), node="shared",
                   attempt=None, prompt=str(i), status="RESERVED", reserved=50,
                   dispatch={"batch":"wave", "original_attempt": None}) for i in range(3)]
    events = [dict(operation="reserve", authorization="grant", key=row["key"], receipt=fingerprint(row))
              for row in ledger]
    for i in (2, 0, 1):
        events.append(dict(operation="execution", authorization="grant", key=ledger[i]["key"]))
    assert [pair[1]["key"] for pair in native_parallel.correlated_log(ledger, events)] == [r["key"] for r in ledger]
    for modify in ("foreign", "double", "scope", "drop", "actor", "mix"):
        bad, rows = deepcopy(events), deepcopy(ledger)
        if modify == "foreign":
            bad[-1]["key"] = "unexpected"
        elif modify == "double":
            bad[-1]["key"] = bad[-2]["key"]
        elif modify == "scope":
            bad[-1]["authorization"] = "other"
        elif modify == "drop":
            del bad[1]
        elif modify == "actor":
            rows[1]["actor"] = rows[0]["actor"]
        else:
            rows[1]["dispatch"]["batch"] = "other"
        with pytest.raises(HTTPException):
            native_parallel.correlated_log(rows, bad)


@pytest.mark.parametrize("duplicate", [False, True])
def test_kernel_wave_reaches_bound_native_stdio_via_real_private_broker(managed, tmp_path, duplicate):
    import json
    from types import SimpleNamespace
    from services.control_plane import native_broker
    from tests.addendum.test_desktop_supervisor import link
    from tests.addendum.test_native_parallel_transport import Wire

    p = managed
    for lead in range(3):
        step(p, lead, CLAIM)
        step(p, lead, dict(action="submit", summary="split", split=split()))
        step(p, 12, dict(action="review", conclusion="PASSED", reason="signed order split"))

    class Script(Wire):
        def __init__(self):
            super().__init__()
            self.wave = 0
            self.packets = {}

        def write(self, raw):
            frame = json.loads(raw)
            if frame.get("method") == "account/read":
                self.emit({"id": frame["id"], "result": {"requiresOpenaiAuth": True,
                           "account": {"type": "chatgpt"}, "userId": "fixture"}})
                return
            if frame.get("method") == "turn/start":
                self.packets[frame["params"]["threadId"]] = json.loads(frame["params"]["input"][0]["text"])
            super().write(raw)
            if frame.get("method") == "turn/start" and len(self.starts) == 3:
                # Return nothing before the third distinct turn/start is on the actual pipe.
                for sid, request in reversed(list(self.starts.items())):
                    turn = f"turn-{self.wave}-{sid}"
                    n = self.wave + 1
                    self.emit({"id": request, "result": {"turn": {"id": turn}}})
                    data = {"threadId": sid, "turnId": turn}
                    self.emit({"method": "thread/tokenUsage/updated", "params": {**data, "tokenUsage": {
                        "last": {"inputTokens": 8, "outputTokens": 2, "totalTokens": 10},
                        "total": {"inputTokens": 8*n, "outputTokens": 2*n, "totalTokens": 10*n}}}})
                    if self.wave == 0:
                        answer = CLAIM
                    elif self.wave == 1:
                        answer = {"action": "files", "write": [
                            {"path": path, "content": "written-by-"+sid} for path in self.packets[sid]["paths"]["write"]]}
                    else:
                        answer = {"action": "submit", "summary": "completed", "artifacts": [
                            {"name": "report.md", "content": "delivered-by-"+sid, "statement": "fixture output"}]}
                    self.emit({"method": "item/completed", "params": {**data, "item": {
                        "type": "agentMessage", "text": json.dumps(answer)}}})
                    self.emit({"method": "turn/completed", "params": {**data, "turn": {
                        "id": turn, "status":"completed", "items":[], "startedAt": 100, "completedAt": 105}}})

    wire = Script()
    broker = native_broker.Bank(SimpleNamespace(process=lambda *a, **kw: wire))
    if duplicate:
        # Fault at the real broker boundary, before its anonymous pipe serializer:
        # two structurally valid, seat-local terminal receipts disagree about ownership.
        dispatch = broker._dispatch
        def two_claim_one_ref(op, ref, args):
            rows = dispatch(op, ref, args)
            if op == "turn_many":
                sid, disputed = rows[1]
                turn = rows[0][1]["turn"]
                disputed["turn"] = turn
                disputed["usage"].update(ref="codex:"+turn, source_ref=f"codex:{sid}:{turn}")
            return rows
        broker._dispatch = two_claim_one_ref
    private = link(broker)
    try:
        connected = private.open()
        # Reuse the already-approved fixture seats. The test does not create a real model or owner.
        connected.threads = dict(p.team.client.threads)
        broker.clients[connected.ref].threads = dict(connected.threads)
        p.team.client.turn_many = connected.turn_many
        driver = run(p)
        for wave, action in enumerate(("claim", "files", "submit")):
            wire.starts.clear()
            wire.wave = wave
            driver.tick()
            after = state(p)
            entries = [t for t in after["engineering"]["execution"] if t.get("dispatch", {}).get("batch")]
            assert len(wire.starts) == 3 and len(entries) == 3 * (1 + wave)
            if duplicate:
                assert [e["status"] for e in entries] == ["RESERVED", "RESERVED", "APPLIED"]
                assert all("usage" not in e and not e["attempt"] for e in entries[:2])
                kept = entries[2]
                sid = p.db.get("host_capabilities", kept["actor"])["declaration"]["identity"]["provider_session_id"]
                assert kept["charged"] == 10 and kept["usage"]["source_ref"] == f"codex:{sid}:turn-0-{sid}"
                assert p.db.get("attempts", kept["attempt"])["task_id"] == kept["task"]
                from services.control_plane import native_receipt
                native_receipt.history(p.db, after, checkpoint=False)
                return
            for entry in entries[-3:]:
                sid = p.db.get("host_capabilities", entry["actor"])["declaration"]["identity"]["provider_session_id"]
                assert sid in wire.starts and entry["usage"]["source_ref"] == f"codex:{sid}:turn-{wave}-{sid}"
                assert entry["status"] == "APPLIED" and entry["action"] == action and entry["charged"] == 10
                attempt = p.db.get("attempts", entry["attempt"])
                assert attempt["task_id"] == entry["task"]
                if wave == 1:
                    for path in entry["result"]["written"]:
                        assert (tmp_path / "workspaces" / p.pid / path).read_text() == "written-by-"+sid
                if wave == 2:
                    assert attempt["status"] == "SUBMITTED" and attempt["artifact_ids"] == entry["result"]["artifacts"]
        from services.control_plane import native_receipt
        native_receipt.history(p.db, after, checkpoint=True)
    finally:
        wire.output.put(None)
        private.close()
