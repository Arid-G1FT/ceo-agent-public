import hashlib
import json

import pytest
from fastapi.testclient import TestClient

from services.control_plane.main import create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "m1.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    with TestClient(create_app()) as test_client:
        yield test_client


def create_project(client, title="demo", goal="Write a short report"):
    response = client.post("/api/v1/projects", json={
        "title": title,
        "goal": goal,
        "constraints": ["local only"],
        "expected_deliverables": ["report.md"],
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_simple_request_single_agent(client):
    project = create_project(client)
    response = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={})
    assert response.status_code == 201, response.text
    plan = response.json()
    assert plan["mode"] == "SINGLE_AGENT"
    assert len(plan["nodes"]) == 1
    assert len(plan["tasks"]) == 1
    assert plan["nodes"][0]["accountable_owner"] == "single-agent"


def test_complex_project_dag(client):
    project = create_project(client, goal="Research and implement then review a small application")
    response = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "complex": True,
        "tasks": [
            {"title": "Research", "description": "Collect evidence"},
            {"title": "Implement", "description": "Build result", "dependencies": [0]},
            {"title": "Review", "description": "Independently inspect", "dependencies": [1]},
        ],
    })
    assert response.status_code == 201, response.text
    plan = response.json()
    assert plan["mode"] == "COMPLEX_PROJECT"
    assert len(plan["nodes"]) == 3
    assert len(plan["tasks"]) == 3
    assert plan["tasks"][1]["dependencies"] == [plan["tasks"][0]["task_id"]]
    assert len({node["accountable_owner"] for node in plan["nodes"]}) == 3


def test_complex_goal_auto_plan_starts_parallel_fake_dag(client):
    goal = "为新产品评估两类客户并整合上市决策简报"
    project = create_project(client, goal=goal)
    response = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={"complex": True})
    assert response.status_code == 201, response.text
    plan = response.json()
    assert plan["mode"] == "COMPLEX_PROJECT"
    assert plan["planner"] == "LOCAL_RULES"
    assert len(plan["tasks"]) == 3
    roots = plan["tasks"][:2]
    assert all(task["dependencies"] == [] for task in roots)
    assert all(goal in task["description"] for task in roots)
    assert set(plan["tasks"][2]["dependencies"]) == {task["task_id"] for task in roots}

    parallel = client.post(f"/api/v1/projects/{project['project_id']}/attempts:run-ready", json={"provider": "fake"})
    assert parallel.status_code == 201, parallel.text
    assert len(parallel.json()["attempts"]) == 2
    assert parallel.json()["errors"] == []


def test_fake_provider_receipt_and_artifact_traceability(client):
    project = create_project(client)
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    task_id = plan["tasks"][0]["task_id"]
    response = client.post(f"/api/v1/tasks/{task_id}/attempts", json={"provider": "fake"})
    assert response.status_code == 201, response.text
    attempt = response.json()
    assert attempt["status"] == "COMPLETED"
    assert attempt["provider"] == "fake"
    assert attempt["receipt"]["simulated_only"] is True
    assert attempt["receipt"]["provider"] == "fake"
    assert attempt["receipt"]["session_id"].startswith("fake-")
    assert len(attempt["artifact_ids"]) == 1

    artifact = client.get(f"/api/v1/artifacts/{attempt['artifact_ids'][0]}").json()
    assert artifact["attempt_id"] == attempt["attempt_id"]
    content = client.get(f"/api/v1/artifacts/{artifact['artifact_id']}/download").content
    assert hashlib.sha256(content).hexdigest() == artifact["sha256"]
    assert artifact["access_scope"] == "PROJECT"
    assert artifact["version"] == "1"


def test_done_requires_evidence_and_independent_review(client):
    project = create_project(client)
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    task_id = plan["tasks"][0]["task_id"]
    attempt = client.post(f"/api/v1/tasks/{task_id}/attempts", json={"provider": "fake"}).json()
    assert client.get(f"/api/v1/tasks/{task_id}").json()["status"] == "UNVERIFIED"

    forbidden = client.patch(f"/api/v1/tasks/{task_id}", json={"status": "DONE"})
    assert forbidden.status_code == 409

    evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": attempt["artifact_ids"][0],
        "statement": "Fake output hash verified; simulated only",
    })
    assert evidence.status_code == 201, evidence.text
    review = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
        "reviewer_type": "KIMI_AI",
        "reviewer_id": "independent-fake-reviewer",
        "status": "AI_REVIEWED",
        "evidence_refs": [evidence.json()["evidence_id"]],
        "findings": [{"severity": "info", "message": "未经人工抽验"}],
    })
    assert review.status_code == 201, review.text
    task = client.get(f"/api/v1/tasks/{task_id}").json()
    assert task["status"] == "DONE"
    assert client.get(f"/api/v1/reviews/{review.json()['review_id']}").json()["attempt_id"] == attempt["attempt_id"]


def test_identity_binding_rejects_cross_attempt_evidence_and_review(client):
    project = create_project(client)
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    task_id = plan["tasks"][0]["task_id"]
    first = client.post(f"/api/v1/tasks/{task_id}/attempts", json={"provider": "fake"}).json()
    second = client.post(f"/api/v1/tasks/{task_id}/attempts", json={"provider": "fake"}).json()
    mismatch = client.post(f"/api/v1/attempts/{second['attempt_id']}/evidence", json={
        "artifact_id": first["artifact_ids"][0], "statement": "wrong attempt",
    })
    assert mismatch.status_code == 409
    evidence = client.post(f"/api/v1/attempts/{first['attempt_id']}/evidence", json={
        "artifact_id": first["artifact_ids"][0], "statement": "right attempt",
    }).json()
    mismatch = client.post(f"/api/v1/attempts/{second['attempt_id']}/reviews", json={
        "reviewer_type": "KIMI_AI", "reviewer_id": "independent", "status": "AI_REVIEWED",
        "evidence_refs": [evidence["evidence_id"]], "findings": [],
    })
    assert mismatch.status_code == 409


def test_sqlite_restart_and_sse_cursor_recovery(client):
    project = create_project(client)
    events = client.get(f"/api/v1/projects/{project['project_id']}/events").json()
    assert events["next_cursor"] == 2
    assert [item["event_type"] for item in events["items"]] == ["PROJECT_CREATED", "GOAL_CREATED"]

    with TestClient(create_app()) as restarted:
        persisted = restarted.get(f"/api/v1/projects/{project['project_id']}")
        assert persisted.status_code == 200
        plan = restarted.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
        after = restarted.get(
            f"/api/v1/projects/{project['project_id']}/events",
            params={"after": events["next_cursor"]},
        ).json()
        assert after["items"]
        assert all(item["cursor"] > events["next_cursor"] for item in after["items"])
        assert after["next_cursor"] > events["next_cursor"]

        with restarted.stream(
            "GET", f"/api/v1/projects/{project['project_id']}/events/stream",
            headers={"Last-Event-ID": str(events["next_cursor"])},
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = []
            for line in response.iter_lines():
                lines.append(line)
                if line.startswith("data: ") and "event: snapshot" in lines:
                    break
            assert any(line.startswith("id: ") for line in lines)
            assert any(line == "event: snapshot" for line in lines)
            data_line = next(line for line in lines if line.startswith("data: "))
            snapshot = json.loads(data_line[6:])
            assert snapshot["project_id"] == project["project_id"]
            assert snapshot["latest_cursor"] >= after["next_cursor"]


def test_demo_simple_e2e(client):
    project = create_project(client, title="simple fake demo")
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    attempt = client.post(f"/api/v1/tasks/{plan['tasks'][0]['task_id']}/attempts", json={"provider": "fake"}).json()
    evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": attempt["artifact_ids"][0], "statement": "simulated only",
    }).json()
    client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
        "reviewer_type": "KIMI_AI", "reviewer_id": "independent", "status": "AI_REVIEWED",
        "evidence_refs": [evidence["evidence_id"]], "findings": [],
    })
    audit = client.get(f"/api/v1/projects/{project['project_id']}/audit/export").json()
    assert audit["tasks"][0]["status"] == "DONE"
    assert audit["provider_mode"] == "FAKE_SIMULATED_ONLY"
    assert audit["real_provider_requests"] == 0


def test_demo_complex_e2e(client):
    project = create_project(client, title="complex fake demo", goal="Research implement review")
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "complex": True,
        "tasks": [
            {"title": "Research", "description": "sources"},
            {"title": "Build", "description": "artifact", "dependencies": [0]},
        ],
    }).json()
    for task in plan["tasks"]:
        attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
        evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
            "artifact_id": attempt["artifact_ids"][0], "statement": "simulated only",
        }).json()
        client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
            "reviewer_type": "KIMI_AI", "reviewer_id": "independent", "status": "AI_REVIEWED",
            "evidence_refs": [evidence["evidence_id"]], "findings": [],
        })
    audit = client.get(f"/api/v1/projects/{project['project_id']}/audit/export").json()
    assert len(audit["responsibility_nodes"]) == 2
    assert all(task["status"] == "DONE" for task in audit["tasks"])
    assert audit["real_provider_requests"] == 0
