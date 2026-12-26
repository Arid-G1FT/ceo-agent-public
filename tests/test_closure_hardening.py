import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from packages.contracts.schemas import Artifact, Evidence
from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")
    monkeypatch.delenv("CEO_AGENT_DB_EXISTING_ONLY", raising=False)
    monkeypatch.delenv("CEO_AGENT_OWNER_RETURN_RECEIPTS", raising=False)
    monkeypatch.setenv("CEO_AGENT_WORKSPACES", str(tmp_path / "workspaces"))
    monkeypatch.setenv("CEO_AGENT_BACKUPS", str(tmp_path / "backups"))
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


def attach_evidence(client, attempt, statement="hash verified; simulated only", *, artifact_id=None):
    response = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": artifact_id or attempt["artifact_ids"][0], "statement": statement,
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


def add_second_artifact(attempt, tmp_path):
    path = tmp_path / "second.txt"
    content = b"second simulated deliverable\n"
    path.write_bytes(content)
    db = Store()
    artifact = db.insert("artifacts", Artifact(
        attempt_id=attempt["attempt_id"], name=path.name, storage_path=str(path),
        sha256=hashlib.sha256(content).hexdigest(),
    ))
    db.update("attempts", attempt["attempt_id"], {
        "artifact_ids": [*attempt["artifact_ids"], artifact["artifact_id"]],
    })
    return artifact["artifact_id"]


def evidence_events(project_id):
    return [event for event in Store().events(project_id, limit=500)["items"] if event["event_type"] == "EVIDENCE_ATTACHED"]


@pytest.mark.parametrize("same_file", [False, True], ids=["different-files", "same-file"])
def test_concurrent_evidence_preserves_one_link_per_file(client, tmp_path, monkeypatch, same_file):
    project, _, attempt = project_with_attempt(client)
    project_id = project["project_id"]
    attempt_id = attempt["attempt_id"]
    first = attempt["artifact_ids"][0]
    second = first if same_file else add_second_artifact(attempt, tmp_path)
    start = Barrier(2)
    unlocked_reads = Barrier(2)
    list_records = Store.list

    def list_after_both_unlocked_reads(db, table, field=None, value=None):
        rows = list_records(db, table, field, value)
        if (table, field, value) == ("evidence", "attempt_id", attempt_id) and not rows:
            connection = getattr(db._local, "db", None)
            # Force the old stale snapshots to overlap. A write lock already serializes these reads.
            if connection is None or not connection.in_transaction:
                unlocked_reads.wait(timeout=10)
        return rows

    def attach(artifact_id):
        start.wait(timeout=10)
        return attach_evidence(client, attempt, artifact_id=artifact_id)

    with monkeypatch.context() as patch:
        patch.setattr(Store, "list", list_after_both_unlocked_reads)
        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(attach, [first, second]))

    assert [row["artifact_id"] for row in responses] == [first, second]
    expected_ids = {row["evidence_id"] for row in responses}
    assert len(expected_ids) == len({first, second})
    detail = client.get(f"/api/v1/attempts/{attempt_id}").json()
    assert sorted(detail["evidence_ids"]) == sorted(expected_ids)
    assert sorted(row["evidence_id"] for row in Store().list("evidence", "attempt_id", attempt_id)) == sorted(expected_ids)
    assert sorted(event["payload"]["evidence_id"] for event in evidence_events(project_id)) == sorted(expected_ids)


def test_existing_unlinked_evidence_is_reattached_without_duplicate_event(client, tmp_path):
    project, _, attempt = project_with_attempt(client)
    project_id = project["project_id"]
    attempt_id = attempt["attempt_id"]
    second = add_second_artifact(attempt, tmp_path)
    # The original event can be past the first page of a busy project.
    db = Store()
    with db.transaction():
        for index in range(101):
            db.event(project_id, "PROGRESS", {"step": index}, f"progress-{index}")
    first_record = attach_evidence(client, attempt)
    second_record = attach_evidence(client, attempt, artifact_id=second)
    retained_id = first_record["evidence_id"]
    missing_id = second_record["evidence_id"]
    db.update("attempts", attempt_id, {"evidence_ids": [retained_id]})
    prior_events = evidence_events(project_id)
    assert len(prior_events) == 2

    assert attach_evidence(client, attempt, artifact_id=second) == second_record
    assert attach_evidence(client, attempt, artifact_id=second) == second_record

    detail = client.get(f"/api/v1/attempts/{attempt_id}").json()
    assert sorted(detail["evidence_ids"]) == sorted([retained_id, missing_id])
    assert sorted(row["evidence_id"] for row in db.list("evidence", "attempt_id", attempt_id)) == sorted([retained_id, missing_id])
    assert evidence_events(project_id) == prior_events


def test_legacy_duplicate_keeps_the_linked_record(client):
    project, task, attempt = project_with_attempt(client)
    first = attach_evidence(client, attempt)
    db = Store()
    second = db.insert("evidence", Evidence(
        task_id=task["task_id"], attempt_id=attempt["attempt_id"],
        artifact_id=first["artifact_id"], statement="parallel request",
    ))
    db.update("attempts", attempt["attempt_id"], {"evidence_ids": [second["evidence_id"]]})
    db.event(project["project_id"], "EVIDENCE_ATTACHED", {
        "evidence_id": second["evidence_id"], "attempt_id": attempt["attempt_id"],
    }, "old-duplicate")
    events = evidence_events(project["project_id"])
    assert attach_evidence(client, attempt) == second
    assert db.get("attempts", attempt["attempt_id"])["evidence_ids"] == [second["evidence_id"]]
    assert evidence_events(project["project_id"]) == events
    assert len(db.list("evidence", "attempt_id", attempt["attempt_id"])) == 2


@pytest.mark.parametrize("published", [0, 1])
def test_duplicate_detached_evidence_prefers_the_record_with_an_event(client, published):
    project, task, attempt = project_with_attempt(client)
    db = Store()
    records = [
        db.insert("evidence", Evidence(
            task_id=task["task_id"], attempt_id=attempt["attempt_id"],
            artifact_id=attempt["artifact_ids"][0], statement=statement,
        )) for statement in ("before crash", "parallel request")
    ]
    selected = records[published]
    db.event(project["project_id"], "EVIDENCE_ATTACHED", {
        "evidence_id": selected["evidence_id"], "attempt_id": attempt["attempt_id"],
    }, "published-once")
    before = evidence_events(project["project_id"])
    assert attach_evidence(client, attempt) == selected
    assert attach_evidence(client, attempt) == selected
    assert db.get("attempts", attempt["attempt_id"])["evidence_ids"] == [selected["evidence_id"]]
    assert evidence_events(project["project_id"]) == before
    assert len(db.list("evidence", "attempt_id", attempt["attempt_id"])) == 2


def test_interrupted_attachment_restores_missing_event_once(client):
    project, task, attempt = project_with_attempt(client)
    db = Store()
    saved = db.insert("evidence", Evidence(
        task_id=task["task_id"], attempt_id=attempt["attempt_id"],
        artifact_id=attempt["artifact_ids"][0], statement="interrupted attachment",
    ))
    assert not evidence_events(project["project_id"])
    assert attach_evidence(client, attempt) == saved
    assert attach_evidence(client, attempt) == saved
    assert db.get("attempts", attempt["attempt_id"])["evidence_ids"] == [saved["evidence_id"]]
    events = evidence_events(project["project_id"])
    assert [event["payload"]["evidence_id"] for event in events] == [saved["evidence_id"]]


def test_evidence_and_link_roll_back_when_event_fails(client, monkeypatch):
    project, _, attempt = project_with_attempt(client)
    attempt_id = attempt["attempt_id"]
    event = Store.event

    def fail_attachment(db, project_id, event_type, *args, **kwargs):
        if event_type == "EVIDENCE_ATTACHED":
            raise RuntimeError("attachment event unavailable")
        return event(db, project_id, event_type, *args, **kwargs)

    with monkeypatch.context() as failed:
        failed.setattr(Store, "event", fail_attachment)
        with pytest.raises(RuntimeError, match="attachment event unavailable"):
            attach_evidence(client, attempt)
    assert not Store().list("evidence", "attempt_id", attempt_id)
    assert not Store().get("attempts", attempt_id)["evidence_ids"]
    assert not evidence_events(project["project_id"])
    restored = attach_evidence(client, attempt)
    assert Store().get("attempts", attempt_id)["evidence_ids"] == [restored["evidence_id"]]
    assert len(evidence_events(project["project_id"])) == 1


def test_unlinked_record_cannot_restore_a_changed_file(client):
    project, _, attempt = project_with_attempt(client)
    attempt_id = attempt["attempt_id"]
    saved = attach_evidence(client, attempt)
    db = Store()
    db.update("attempts", attempt_id, {"evidence_ids": []})
    artifact = db.get("artifacts", saved["artifact_id"])
    Path(artifact["storage_path"]).write_text("changed after the check", encoding="utf-8")
    response = client.post(f"/api/v1/attempts/{attempt_id}/evidence", json={
        "artifact_id": saved["artifact_id"], "statement": "offline integrity check",
    })
    assert response.status_code == 409
    assert db.get("attempts", attempt_id)["evidence_ids"] == []
    assert len(evidence_events(project["project_id"])) == 1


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
