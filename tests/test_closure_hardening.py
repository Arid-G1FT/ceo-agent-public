import pytest
from fastapi.testclient import TestClient

from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "closure.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "usage-ledger.json"))
    with TestClient(create_app()) as test_client:
        yield test_client


def project_with_attempt(client):
    project = client.post("/api/v1/projects", json={"title": "closure", "goal": "verify closure"}).json()
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    task = plan["tasks"][0]
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
    return project, task, attempt


def attach_evidence(client, attempt, statement="hash verified; simulated only"):
    response = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": attempt["artifact_ids"][0], "statement": statement,
    })
    assert response.status_code == 201, response.text
    return response.json()


def submit_review(client, attempt, evidence, findings=None, reviewer_type="AGENT_SELF_REVIEW"):
    return client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
        "reviewer_type": reviewer_type, "reviewer_id": "independent-dsh", "status": "AI_REVIEWED",
        "evidence_refs": [evidence["evidence_id"]], "findings": findings or [],
    })


def test_blocking_review_cannot_be_overwritten_on_the_same_attempt(client):
    project, task, attempt = project_with_attempt(client)
    evidence = attach_evidence(client, attempt)
    blocked = submit_review(client, attempt, evidence, [{"severity": "high", "message": "wrong result"}])
    assert blocked.status_code == 201, blocked.text
    overwritten = submit_review(client, attempt, evidence)
    assert overwritten.status_code == 409
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "UNVERIFIED"
    assert len(Store().list("reviews")) == 1

    retry = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
    assert retry["attempt_id"] != attempt["attempt_id"]
    retry_evidence = attach_evidence(client, retry)
    accepted = submit_review(client, retry, retry_evidence)
    assert accepted.status_code == 201, accepted.text
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "DONE"
    assert client.get(f"/api/v1/projects/{project['project_id']}").json()["status"] == "COMPLETED"


def test_evidence_is_idempotent_and_attempt_exposes_closure_details(client):
    _, _, attempt = project_with_attempt(client)
    first = attach_evidence(client, attempt)
    repeated = attach_evidence(client, attempt)
    assert repeated["evidence_id"] == first["evidence_id"]
    detail = client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()
    assert detail["evidence_ids"] == [first["evidence_id"]]
    assert detail["evidence"] == [first]
    assert detail["review"] is None
    conflicting = attach_evidence(client, attempt, "different statement")
    assert conflicting["evidence_id"] == first["evidence_id"]

    review = submit_review(client, attempt, first)
    assert review.status_code == 201, review.text
    assert review.json()["reviewer_type"] == "AGENT_SELF_REVIEW"
    detail = client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()
    assert detail["review"]["review_id"] == review.json()["review_id"]


def test_run_ready_returns_an_empty_result_when_no_task_is_ready(client):
    project, task, attempt = project_with_attempt(client)
    evidence = attach_evidence(client, attempt)
    assert submit_review(client, attempt, evidence).status_code == 201
    response = client.post(f"/api/v1/projects/{project['project_id']}/attempts:run-ready", json={"provider": "fake"})
    assert response.status_code == 201, response.text
    assert response.json()["attempts"] == []
    assert response.json()["errors"] == []
    assert response.json()["wall_ms"] == 0


def test_project_completes_once_and_emits_project_completed(client):
    project = client.post("/api/v1/projects", json={"title": "dag", "goal": "complete the full dag"}).json()
    project_id = project["project_id"]
    plan = client.post(f"/api/v1/projects/{project_id}/plan", json={"complex": True}).json()
    for task in plan["tasks"]:
        attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
        evidence = attach_evidence(client, attempt)
        assert submit_review(client, attempt, evidence).status_code == 201
        if task["task_id"] != plan["tasks"][-1]["task_id"]:
            assert client.get(f"/api/v1/projects/{project_id}").json()["status"] == "ACTIVE"
    assert client.get(f"/api/v1/projects/{project_id}").json()["status"] == "COMPLETED"
    client.post(f"/api/v1/projects/{project_id}/attempts:run-ready", json={"provider": "fake"})
    events = client.get(f"/api/v1/projects/{project_id}/events").json()["items"]
    completions = [event for event in events if event["event_type"] == "PROJECT_COMPLETED"]
    assert len(completions) == 1
    assert completions[0]["payload"] == {"project_id": project_id}


def test_project_waits_for_pending_decision_then_completes_on_resolution(client):
    project, _, attempt = project_with_attempt(client)
    decision = client.post("/api/v1/decisions", json={
        "project_id": project["project_id"], "requested_action": {"capability": "none", "params": {}},
    }).json()
    evidence = attach_evidence(client, attempt)
    assert submit_review(client, attempt, evidence).status_code == 201
    assert client.get(f"/api/v1/projects/{project['project_id']}").json()["status"] == "ACTIVE"
    assert client.post(f"/api/v1/decisions/{decision['decision_id']}/reject").status_code == 200
    assert client.get(f"/api/v1/projects/{project['project_id']}").json()["status"] == "COMPLETED"
