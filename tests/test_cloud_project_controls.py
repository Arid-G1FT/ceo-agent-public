from fastapi.testclient import TestClient
import pytest

from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture
def control(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "controls.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "ledger.json"))
    with TestClient(create_app()) as client:
        yield client


def test_project_pause_resume_is_scoped_and_idempotent(control):
    db = Store()
    for key in ("p", "another"):
        db.insert("projects", {"project_id":key, "status":"ACTIVE","goal":"test"})
    db.insert("tasks", {"task_id":"t","project_id":"p","attempt_ids":[],"status":"READY"})
    for _ in range(2):
        assert control.post("/api/v1/projects/p/pause").json()["status"] == "PAUSED"
    assert control.post("/api/v1/tasks/t/attempts", json={"provider":"fake"}).status_code == 409
    assert control.post("/api/v1/projects/p/plan", json={}).status_code == 409
    assert db.get("projects","another")["status"] == "ACTIVE"
    for _ in range(2):
        assert control.post("/api/v1/projects/p/resume").json()["status"] == "ACTIVE"
    assert [r["event_type"] for r in db.events("p")["items"]] == ["PROJECT_PAUSED","PROJECT_RESUMED"]
    assert db.list("settings") == []


def test_cannot_resume_draft_or_pause_inflight_attempt(control):
    db = Store()
    db.insert("projects", {"project_id":"p","status":"DRAFT"})
    assert control.post("/api/v1/projects/p/resume").status_code == 409
    db.update("projects","p",{"status":"ACTIVE"})
    db.insert("tasks", {"task_id":"t","project_id":"p","attempt_ids":["a"],"status":"IN_PROGRESS"})
    db.insert("attempts", {"attempt_id":"a","task_id":"t","status":"RUNNING"})
    assert control.post("/api/v1/projects/p/pause").status_code == 409
    assert db.get("projects","p")["status"] == "ACTIVE"
