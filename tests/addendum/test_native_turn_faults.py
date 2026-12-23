"""Private test database and synthetic broker replies; no live hosts or owner impersonation."""
import sqlite3
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services.control_plane import native_turn_recovery as recover
from services.control_plane.codex_session import Reply
from services.control_plane.host_common import emit, fingerprint
from services.control_plane.planning.contracts import ImportedUsage
from services.control_plane.store import Store
from tests.addendum.test_native_delegation import finished, pilot, ready


@pytest.fixture
def local(tmp_path):
    db = Store(tmp_path / "fault.sqlite")
    who = {"harness": "codex", "provider_session_id": "seat-a", "agent_id": "worker-a"}
    actor = fingerprint(who)
    db.insert("host_capabilities", dict(capability_id=actor, declaration={"identity": who}))
    dispatch = dict(approval="approval-a", batch="batch-a", task="task-a")
    ticket = dict(key="ticket-a", actor=actor, task="task-a", attempt="attempt-a",
                  reserved=64, status="RESERVED", at="2026-01-01", prompt="prompt-a", dispatch=dispatch)
    # Only the original, unmarked Codex source projection is needed by this
    # terminal-storage unit. This synthetic record is not a real owner approval;
    # actual service-generated roster compatibility is tested in test_native_planning.
    roster = {"project_id": "project-a", "actors": [actor],
              "roles": [{"actor": actor, "declaration": fingerprint({"identity": who})}]}
    state = dict(project_id="project-a", authorization="auth-a", approval="decision-a", calls=[],
                 engineering={"execution": [ticket], "receipt": {"digest": "approval-a"},
                              "succession": {**roster, "digest": fingerprint(roster)}})
    db.insert("planning_cases", state)
    emit(db, "project-a", "PLANNING_APPROVED", dict(authorization="auth-a", receipt="approval-a", decision="decision-a"))
    emit(db, "project-a", "WORKBENCH_UPDATED", dict(operation="reserve", key=ticket["key"],
         receipt=fingerprint(ticket), authorization="auth-a"))
    return db, ticket


def reply(turn="turn-a", seat="seat-a", *, observed=True, action="submit"):
    usage = dict(ref="codex:" + turn)
    if observed:
        usage.update(status="OBSERVED", input_tokens=11, output_tokens=7, source_ref=f"codex:{seat}:{turn}")
    return Reply(turn, {"action": action, "summary": "private material should not be retained"}, ImportedUsage(**usage))


def inspect(db, key="ticket-a"):
    return recover.inspect_request(db, "project-a", "auth-a", key)


def record(db, ticket, result=None, seat="seat-a"):
    return recover.record_terminal(db, "project-a", "auth-a", ticket, result or reply(), seat=seat)


@pytest.mark.parametrize("source", ["absent", "dsh"])
def test_codex_terminal_needs_its_original_source(local, source):
    db, ticket = local
    state = db.get("planning_cases", "project-a")
    if source == "absent":
        del state["engineering"]["succession"]
    else:
        state["engineering"]["succession"]["seat_source_v1"] = source
    db.put("planning_cases", state, expected_version=state["version"])
    before = db.get("planning_cases", "project-a")
    with pytest.raises(HTTPException) as denied:
        record(db, ticket)
    assert denied.value.status_code == 403
    assert not db.list("native_turn_terminals")
    assert db.get("planning_cases", "project-a") == before


def test_unknown_is_reserved_without_replay_or_publication_across_restarts(local):
    db, ticket = local
    before = db.get("planning_cases", "project-a")
    for _ in range(3):
        db = Store(db.path)
        report = inspect(db)
        assert (report["model"], report["settlement"], report["effect"], report["reserved"]) == (
            "UNKNOWN", "RESERVED", "UNVERIFIED", 64)
        assert report["request"] == "ticket-a" and report["task"] == "task-a"
        assert db.get("planning_cases", "project-a") == before
    assert not db.list("native_turn_terminals") and not db.list("host_results")


def test_terminal_is_durable_private_and_idempotent_but_not_an_effect_or_settlement(local):
    db, ticket = local
    before = db.get("planning_cases", "project-a")
    stamp = record(db, ticket)
    db = Store(db.path)
    assert stamp == record(db, ticket)
    report = inspect(db)
    assert (report["model"], report["settlement"], report["effect"]) == ("RETURNED", "RESERVED", "UNVERIFIED")
    assert report["usage"] == {"status":"OBSERVED", "input_tokens":11, "output_tokens":7}
    assert db.get("planning_cases", "project-a") == before and len(db.list("native_turn_terminals")) == 1
    assert "private material" not in repr(db.list("native_turn_terminals"))
    with pytest.raises(HTTPException):
        record(db, ticket, reply(action="review"))
    assert stamp == record(db, ticket)


@pytest.mark.parametrize("kind", ["actor", "task", "approval", "prompt", "foreign-seat", "wrong-provider-seat"])
def test_mismatches_write_nothing(local, kind):
    db, ticket = local
    other = deepcopy(ticket)
    if kind in ("actor", "task", "prompt"):
        other[kind] = "crossed-boundary"
    if kind == "approval":
        other["dispatch"]["approval"] = "different"
    with pytest.raises(HTTPException):
        record(db, other, reply(seat="foreign" if kind == "wrong-provider-seat" else "seat-a"),
               seat="other-seat" if kind == "foreign-seat" else "seat-a")
    assert not db.list("native_turn_terminals")


def test_unknown_meter_is_neither_estimated_nor_a_new_charge(local):
    db, ticket = local
    record(db, ticket, reply(observed=False))
    report = inspect(db)
    assert report["usage"] == {"status":"UNAVAILABLE","input_tokens":None,"output_tokens":None}
    assert report["settlement"] == "RESERVED" and report["reserved"] == 64
    assert "charged" not in db.get("planning_cases", "project-a")["engineering"]["execution"][0]


def test_commit_failure_does_not_become_provider_failure_or_change_ledger(local, monkeypatch):
    db, ticket = local
    before = db.get("planning_cases", "project-a")
    insert = db.insert
    def fail(*args, **kwargs):
        value = insert(*args, **kwargs)
        if args[0] == "native_turn_terminals":
            raise sqlite3.OperationalError("injected lock immediately before commit")
        return value
    monkeypatch.setattr(db, "insert", fail)
    with pytest.raises(sqlite3.OperationalError):
        record(db, ticket)
    assert not Store(db.path).list("native_turn_terminals") and inspect(db)["model"] == "UNKNOWN"
    assert db.get("planning_cases", "project-a") == before


def test_partial_delivery_never_proves_publication_from_task_status_alone(local):
    db, ticket = local
    record(db, ticket)
    db.insert("tasks", {"task_id":"task-a", "project_id":"project-a", "status":"DONE"})
    assert inspect(db)["effect"] == "UNVERIFIED"


def test_late_and_duplicate_keys_never_revive_or_reprice_closed_work(local):
    db, ticket = local
    orig = record(db, ticket)
    s = db.get("planning_cases", "project-a")
    finished = dict(ticket, status="APPLIED", charged=18, usage=reply().usage.model_dump(mode="json"))
    s["engineering"]["execution"] = [finished]
    db.put("planning_cases", s, expected_version=s["version"])
    emit(db, "project-a", "WORKBENCH_UPDATED", dict(operation="execution", key=ticket["key"],
         receipt=fingerprint(finished), status="APPLIED", authorization="auth-a"))
    before = db.get("planning_cases", "project-a")
    assert record(Store(db.path), ticket) == orig
    assert inspect(db)["settlement"] == "APPLIED" and inspect(db)["effect"] == "UNVERIFIED"
    with pytest.raises(HTTPException):
        record(db, ticket, reply(turn="different"))
    assert db.get("planning_cases", "project-a") == before


def test_one_outstanding_order_does_not_own_sibling_terminal_or_borrow_its_tokens(local):
    db,ticket = local
    s = db.get("planning_cases", "project-a")
    sibling = deepcopy(ticket)
    sibling.update(key="sibling", task="task-b", attempt="attempt-b")
    sibling["dispatch"]["task"] = "task-b"
    s["engineering"]["execution"].append(sibling)
    db.put("planning_cases", s, expected_version=s["version"])
    emit(db, "project-a", "WORKBENCH_UPDATED", dict(operation="reserve", key=sibling["key"],
         receipt=fingerprint(sibling), authorization="auth-a"))
    record(db, sibling)
    assert inspect(db, sibling["key"])["model"] == "RETURNED" and inspect(db)["model"] == "UNKNOWN"
    with pytest.raises(HTTPException):
        record(db, ticket)
    assert inspect(db)["usage"] is None and len(db.list("native_turn_terminals")) == 1


def test_restored_terminal_with_missing_independent_event_is_not_evidence(local):
    db, ticket = local
    record(db, ticket)
    with db.connect() as conn:
        conn.execute("DELETE FROM events WHERE json_extract(data, '$.event_type')='NATIVE_TURN_RECORDED'")
    with pytest.raises(HTTPException):
        inspect(db)


def test_model_return_commit_gap_real_process_exit(tmp_path):
    # Real child exit with a committed terminal: recovery only inspects the same local store.
    import subprocess
    import sys
    import os
    temp = tmp_path
    child = """import os, sys
from pathlib import Path
from tests.addendum.test_native_turn_faults import local, record
db,ticket = local.__wrapped__(Path(sys.argv[1])); record(db,ticket); os._exit(81)
"""
    completed = subprocess.run([sys.executable, "-c", child, str(temp)],
                               env={**os.environ, "PYTHONDONTWRITEBYTECODE":"1"}, timeout=20)
    assert completed.returncode == 81
    for _ in range(2):
        db = Store(temp/"fault.sqlite")
        assert inspect(db)["model"] == "RETURNED" and inspect(db)["effect"] == "UNVERIFIED"
        assert db.get("planning_cases","project-a")["engineering"]["execution"][0]["status"] == "RESERVED"


def test_real_broker_contract_with_simulated_seats_keeps_original_submission_after_finish_lock(finished, monkeypatch):
    from services.control_plane import native_execution
    from tests.addendum.test_native_dispatch import approved, board, split, state, step
    p = finished
    approved(p, monkeypatch)
    assert step(p, 0, {"action":"claim","start":True})["phase"] == "RUNNING"
    before = state(p)
    task = board(p)["orders"][0]["task_id"]
    original = native_execution._finish
    def fail(db, pid, ticket, details):
        assert details["action"] == "submit"
        raise sqlite3.OperationalError("injected interruption after host submission")
    monkeypatch.setattr(native_execution, "_finish", fail)
    with pytest.raises(sqlite3.OperationalError):
        step(p, 0, dict(action="submit", summary="manager split", split=split()))
    monkeypatch.setattr(native_execution, "_finish", original)
    s = state(p)
    pending = s["engineering"]["execution"][-1]
    assert pending["status"] == "RESERVED" and s["approval"] == before["approval"]
    report = recover.inspect_request(Store(p.db.path), p.pid, s["authorization"], pending["key"])
    assert (report["model"],report["settlement"],report["effect"],report["delivery"]) == (
        "RETURNED","RESERVED","SUBMISSION_RECORDED","ORIGINAL_FILES_PRESENT")
    assert report["task"] == task and report["actor"] == pending["actor"]
    assert not p.db.get("attempts", pending["attempt"])["review_id"]
    calls = len(p.called)
    with pytest.raises(HTTPException):
        step(p, 0, dict(action="submit", summary="do not replay", split=split()))
    assert len(p.called) == calls and len(p.db.list("host_results","dedupe_key",pending["attempt"]+":"+pending["key"])) == 1
    from services.control_plane.native_planning import command
    from services.control_plane import native_receipt
    cmd = {"op":"reconcile_request", "ticket":pending["key"]}
    old_confirmed = p.team.client.confirmed
    monkeypatch.setattr(p.team.client, "confirmed", lambda: False)
    with pytest.raises(HTTPException):
        command(p.team, cmd)
    monkeypatch.setattr(p.team.client, "confirmed", old_confirmed)
    with pytest.raises(HTTPException):
        recover.inspect_request(p.db, p.pid, "different-authorization", pending["key"])
    from pathlib import Path
    artifact = p.db.get("artifacts", p.db.get("attempts", pending["attempt"])["artifact_ids"][0])
    local_file = Path(artifact["storage_path"])
    original_bytes = local_file.read_bytes()
    local_file.write_bytes(original_bytes + b"changed")
    try:
        assert command(p.team, cmd)["reason"] == "UNCERTAIN_DELIVERY"
        assert state(p)["engineering"]["execution"][-1] == pending
    finally:
        local_file.write_bytes(original_bytes)
    assert command(p.team, cmd)["status"] == "RECONCILED"
    assert command(p.team, cmd)["status"] == "ALREADY_RECORDED"
    assert state(p)["engineering"]["execution"][-1]["charged"] == 21
    native_receipt.history(p.db, state(p), checkpoint=True)
    assert not p.db.get("attempts", pending["attempt"])["review_id"] and p.db.get("tasks",task)["status"] == "UNVERIFIED"
    assert len(p.called) == calls

def test_older_snapshot_is_compatible_but_cannot_drop_a_terminal_table_after_use(local):
    from services.control_plane.system_ops import snapshot_records
    db, ticket = local
    with db.connect() as conn:
        conn.execute("DROP TABLE native_turn_terminals")
        assert snapshot_records(conn)["native_turn_terminals"] == {}
    db = Store(db.path)
    record(db,ticket)
    with db.connect() as conn:
        conn.execute("DROP TABLE native_turn_terminals")
        with pytest.raises(HTTPException, match="native turn archive missing"):
            snapshot_records(conn)


def test_actual_sqlite_write_lock_preserves_reserve_and_allows_single_same_reply(local, monkeypatch):
    from contextlib import closing
    db, ticket = local
    connect = sqlite3.connect
    def short_timeout(path, *args, **kwargs):
        kwargs["timeout"] = .03
        return connect(path, *args, **kwargs)
    with closing(connect(db.path)) as busy:
        busy.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(sqlite3, "connect", short_timeout)
        with pytest.raises(sqlite3.OperationalError) as caught:
            record(db,ticket)
        assert caught.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
        assert inspect(db)["model"] == "UNKNOWN"
        busy.rollback()
    assert record(db,ticket) == record(Store(db.path),ticket)
    assert len(db.list("native_turn_terminals")) == 1 and inspect(db)["settlement"] == "RESERVED"

@pytest.mark.parametrize("keep_orphan", [True, False])
def test_predecessor_never_erases_evidence_of_used_archives(local, keep_orphan):
    from services.control_plane.system_ops import snapshot_records
    db,ticket = local
    record(db,ticket)
    with db.connect() as conn:
        conn.execute("DROP TABLE planning_records")
        conn.execute("DROP TABLE planning_cases")
        if keep_orphan:
            # Even if every event were lost, nonempty terminal data rules out the old format.
            conn.execute("DELETE FROM events")
        else:
            # Even an emptied terminal table cannot hide the independent event marker.
            conn.execute("DELETE FROM native_turn_terminals")
            conn.execute("DELETE FROM events WHERE json_extract(data,'$.event_type') != 'NATIVE_TURN_RECORDED'")
        with pytest.raises(HTTPException, match="planning archive missing"):
            snapshot_records(conn)
