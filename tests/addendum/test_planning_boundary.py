"""Owner observability, predecessor backup schema and immutable receipts."""
import sqlite3

import pytest
from fastapi import HTTPException

from services.control_plane.system_ops import snapshot_records, verify_references
from tests.addendum.plan_case import Pilot


def test_previous_v2_database_supported_but_partial_loss_is_not(lab):
    with lab.db.connect() as conn:
        # Only modify a synthetic copy held in memory.
        copy = sqlite3.connect(":memory:")
        conn.backup(copy)
    copy.execute("DROP TABLE planning_cases")
    with pytest.raises(HTTPException):
        snapshot_records(copy)
    copy.execute("DROP TABLE planning_records")
    records = snapshot_records(copy)
    assert records["planning_records"] == records["planning_cases"] == {}
    verify_references(records)
    copy.close()


def test_restore_rejects_deleted_planning_original(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab)
    p.baseline()
    with lab.db.connect() as conn:
        records = snapshot_records(conn)
    verify_references(records)
    records["planning_records"].clear()
    with pytest.raises(HTTPException):
        verify_references(records)


def test_owner_can_advance_with_scoped_actor_and_resume_after_restart(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab, target=1)
    p.start()
    first = p.view()["next"]
    assert first["kind"] == "BASELINE" and first["actor"] == p.ids["lead"]
    ticket = p.run("reserve", **first)
    assert p.run("reserve", **p.view()["next"]) == ticket
    p.finish(ticket, p.base)
    p.explore()
    p.do("TRIAGE", p.triage("CONFLICT", ("design", "ops")))
    assert p.view()["next"]["actor"] == p.ids["design"]
    p.do("FIRST", p.note(), "design")
    assert p.view()["next"]["actor"] == p.ids["ops"]
    monkeypatch.setenv("CEO_AGENT_PLANNING", "0")
    assert p.view()["next"] is None


def test_held_peer_is_not_a_direct_message_target(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab, target=1)
    p.skip()
    a, b = [t["task_id"] for t in p.activate(receivers=("developer", "worker"), dependencies=False)["tasks"]]
    other = lab.claim(b, p.people["worker"])
    p.run("feedback", event={"id":"change", "task_id":a, "trigger":"COUNTEREXAMPLE", "condition":"新例",
                             "effect":"待验证", "outcome":"UNMEASURED", "evidence":["brief"]})
    p.run("reopen", event_id="change", actors=[p.ids["developer"]])
    lab.command(other, "send", 403, recipient_task_id=a, client_message_id="hello",
                topic="contract", content="is this task paused?")


def test_planning_does_not_change_postgres_or_offsite_table_contract():
    from services.control_plane.store import TABLES
    from services.control_plane.v2_migration import V2_TABLES
    assert not ({"planning_cases", "planning_records"} & (set(TABLES) | set(V2_TABLES)))


def test_pre_pilot_postgres_projects_never_query_local_planning_tables():
    from types import SimpleNamespace
    from services.control_plane import planning

    db = SimpleNamespace(backend="postgres", get=lambda *args: pytest.fail("pilot table queried"))
    planning.protect(db, "ordinary")
    task = {"project_id": "ordinary", "task_id": "work"}
    assert planning.delivery.authority(db, task, "actor") is None
    with pytest.raises(HTTPException, match="bound plan missing"):
        planning.delivery.authority(db, {**task, "planning": {"decision": "unknown"}}, "actor")
    with pytest.raises(HTTPException, match="SQLite"):
        planning.authorize(db, "ordinary", {})


def test_operator_refuses_nonlocal_planning_before_opening_store(monkeypatch):
    from services.control_plane import organization, planning

    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "postgres")
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    monkeypatch.setattr(organization, "Store", lambda: pytest.fail("opened business database"))
    for action in planning.COMMANDS:
        with pytest.raises(HTTPException, match="SQLite"):
            organization.run(action, {"pid": "ordinary"})
