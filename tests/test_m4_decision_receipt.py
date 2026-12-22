from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from packages.contracts.schemas import now
from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "m4.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "usage-ledger.json"))
    with TestClient(create_app()) as test_client:
        yield test_client


def ready_attempt(client, provider="fake"):
    project = client.post("/api/v1/projects", json={"title": "approval", "goal": "resume safely"}).json()
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    task = plan["tasks"][0]
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": provider}).json()
    return project, task, attempt


def request_resume(client, project, attempt):
    response = client.post("/api/v1/decisions", json={
        "project_id": project["project_id"], "attempt_id": attempt["attempt_id"],
        "requested_action": {
            "capability": "provider.resume", "resource_path": f"project/{project['project_id']}",
            "contract_version": "1.0", "params": {"answer": "continue"},
        },
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_approval_creates_bound_grant_and_resumes_same_attempt(client):
    project, task, attempt = ready_attempt(client)
    decision = request_resume(client, project, attempt)
    suspended = client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()
    assert suspended["status"] == "SUSPENDED"
    assert suspended["session_id"] == attempt["session_id"]
    approved = client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()["grant_id"]
    resumed = client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()
    assert resumed["status"] == "COMPLETED"
    assert resumed["attempt_id"] == attempt["attempt_id"]
    assert resumed["session_id"] == attempt["session_id"]
    assert resumed["execution_round_seq"] == 2
    assert resumed["fencing_token"] != attempt["fencing_token"]
    audit = client.get(f"/api/v1/projects/{project['project_id']}/audit/export").json()
    assert audit["grants"][0]["grant_id"] == approved.json()["grant_id"]
    assert audit["suspensions"][0]["resume_status"] == "RESUMED"
    assert client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={}).status_code == 409


def test_changed_approval_parameters_do_not_resume(client):
    project, task, attempt = ready_attempt(client)
    decision = request_resume(client, project, attempt)
    response = client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={
        "approved_action": {**decision["requested_action"], "params": {"answer": "different"}},
    })
    assert response.status_code == 409
    assert client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()["status"] == "SUSPENDED"
    assert Store().list("grants") == []


def test_expired_suspension_cannot_resume(client):
    project, task, attempt = ready_attempt(client)
    decision = request_resume(client, project, attempt)
    suspension = Store().get("suspensions", client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()["suspension_id"])
    suspension["expires_at"] = (now() - timedelta(seconds=1)).isoformat()
    Store().put("suspensions", suspension)
    response = client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={})
    assert response.status_code == 409
    assert client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()["status"] == "SUSPENDED"


def test_decisions_are_scoped_to_project(client):
    project, task, attempt = ready_attempt(client)
    other = client.post("/api/v1/projects", json={"title": "other", "goal": "other"}).json()
    request_resume(client, project, attempt)
    assert len(client.get("/api/v1/decisions", params={"project_id": project["project_id"]}).json()) == 1
    assert client.get("/api/v1/decisions", params={"project_id": other["project_id"]}).json() == []


def test_stale_fencing_and_duplicate_resume_are_rejected(client):
    project, task, attempt = ready_attempt(client)
    decision = request_resume(client, project, attempt)
    suspension_id = client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()["suspension_id"]
    suspension = Store().get("suspensions", suspension_id)
    suspension["fencing_token"] = "stale-token"
    Store().put("suspensions", suspension)
    response = client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={})
    assert response.status_code == 409
    assert response.json()["detail"] == "stale fencing token"
    assert Store().list("grants") == []
    assert client.get(f"/api/v1/decisions/{decision['decision_id']}").json()["status"] == "PENDING"
    assert client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()["status"] == "SUSPENDED"


def test_reject_is_final_and_leaves_attempt_suspended(client):
    project, task, attempt = ready_attempt(client)
    decision = request_resume(client, project, attempt)
    rejected = client.post(f"/api/v1/decisions/{decision['decision_id']}/reject")
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "REJECTED"
    assert client.post(f"/api/v1/decisions/{decision['decision_id']}/reject").status_code == 409
    assert client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={}).status_code == 409
    assert client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()["status"] == "SUSPENDED"
    assert Store().list("grants") == []


@pytest.mark.parametrize("decision_type", ["TERMINATE", "SCALE_DOWN"])
def test_cancellation_decision_refuses_new_resume_binding(client, decision_type):
    project, task, attempt = ready_attempt(client)
    command = {"project_id": project["project_id"], "decision_type": decision_type,
               "requested_action": {"node_id": task["node_id"]}}
    response = client.post("/api/v1/decisions", json={**command, "attempt_id": attempt["attempt_id"]})
    assert response.status_code == 422
    db = Store()
    assert db.list("decisions", "project_id", project["project_id"]) == []
    assert db.get("attempts", attempt["attempt_id"])["status"] == attempt["status"]
    assert db.get("tasks", task["task_id"])["status"] == "UNVERIFIED"

    cancellation = client.post("/api/v1/decisions", json=command)
    assert cancellation.status_code == 201
    decision_id = cancellation.json()["decision_id"]
    assert client.post(f"/api/v1/decisions/{decision_id}/approve", json={}).status_code == 200
    assert db.get("tasks", task["task_id"])["status"] == "CANCELLED"
    assert db.get("attempts", attempt["attempt_id"])["fencing_token"] == attempt["fencing_token"]


@pytest.mark.parametrize("decision_type", ["TERMINATE", "SCALE_DOWN"])
def test_historical_mixed_cancellation_cannot_be_approved_or_resume(client, decision_type):
    project, task, attempt = ready_attempt(client)
    decision = request_resume(client, project, attempt)
    decision_id, attempt_id = decision["decision_id"], attempt["attempt_id"]
    db = Store()
    db.update("decisions", decision_id, {
        "decision_type": decision_type, "requested_action": {"node_id": task["node_id"]},
    })
    before = db.get("attempts", attempt_id)
    suspension = db.get("suspensions", before["suspension_id"])

    response = client.post(f"/api/v1/decisions/{decision_id}/approve", json={})
    assert response.status_code == 409
    assert db.get("decisions", decision_id)["status"] == "PENDING"
    assert db.get("attempts", attempt_id) == before
    assert db.get("suspensions", before["suspension_id"]) == suspension
    assert db.get("projects", project["project_id"])["status"] == "ACTIVE"
    assert db.get("tasks", task["task_id"])["status"] == "BLOCKED"
    assert db.list("grants", "decision_id", decision_id) == []


def test_valid_receipt_is_not_done_without_independent_review(client):
    project, task, attempt = ready_attempt(client)
    assert attempt["receipt_status"] == "VALID"
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "UNVERIFIED"
    response = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
        "reviewer_type": "KIMI_AI", "reviewer_id": "independent", "status": "AI_REVIEWED",
        "evidence_refs": [], "findings": [],
    })
    assert response.status_code == 409
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "UNVERIFIED"


def test_cancel_cleans_lease_and_rejects_late_resume(client):
    project, task, attempt = ready_attempt(client)
    decision = request_resume(client, project, attempt)
    cancelled = client.post(f"/api/v1/tasks/{task['task_id']}/cancel")
    assert cancelled.status_code == 200
    saved = client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()
    assert saved["status"] == "CANCELLED"
    assert saved["lease_expires_at"] is None
    response = client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={})
    assert response.status_code == 409
    assert Store().list("grants") == []
