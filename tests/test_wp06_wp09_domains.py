import zipfile

import pytest
from fastapi.testclient import TestClient

from adapters.notifications import ntfy
from services.control_plane import routines
from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "domains.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_BACKUPS", str(tmp_path / "backups"))
    monkeypatch.delenv("CEO_AGENT_NTFY_TOPIC", raising=False)
    with TestClient(create_app()) as value:
        yield value


def project(client, title="domain"):
    return client.post("/api/v1/projects", json={"title": title, "goal": "produce evidence"}).json()


def plan(client, project_id, count=1):
    return client.post(f"/api/v1/projects/{project_id}/plan", json={
        "complex": count > 1, "tasks": [{"title": f"work-{index}"} for index in range(count)],
    }).json()


def reviewed_attempt(client, task_id):
    attempt = client.post(f"/api/v1/tasks/{task_id}/attempts", json={"provider": "fake"}).json()
    evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": attempt["artifact_ids"][0], "statement": "simulated hash verified",
    }).json()
    client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
        "reviewer_type": "KIMI_AI", "reviewer_id": "independent-test", "status": "AI_REVIEWED",
        "evidence_refs": [evidence["evidence_id"]], "findings": [{"severity": "info", "message": "未经人工抽验"}],
    })
    return attempt


def routine_schedule(client, quiet=None):
    p = project(client, "routine")
    node = plan(client, p["project_id"])["nodes"][0]
    routine = client.post("/api/v1/routines", json={
        "project_id": p["project_id"], "owner_node_id": node["node_id"], "name": "daily report",
    }).json()
    response = client.post(f"/api/v1/routines/{routine['routine_id']}/schedules", json={
        "cron": "17 8 * * *", "timezone": "Asia/Shanghai", "enabled": True,
        "catch_up_policy": "run_once", "quiet_hours": quiet or {"enabled": False},
    })
    assert response.status_code == 201, response.text
    return p, routine, response.json()


def test_schedule_report_outbox_and_duplicate_trigger(client):
    project_record, _, schedule = routine_schedule(client)
    payload = {"scheduled_at": "2026-11-16T08:17:00+08:00"}
    first = client.post(f"/api/v1/schedules/{schedule['schedule_id']}/trigger", json=payload)
    assert first.status_code == 201, first.text
    second = client.post(f"/api/v1/schedules/{schedule['schedule_id']}/trigger", json=payload)
    assert second.json()["run_id"] == first.json()["run_id"]
    assert first.json()["status"] == "SUCCEEDED"
    assert first.json()["artifact_id"]
    project_id = project_record["project_id"]
    listed = client.get(f"/api/v1/projects/{project_id}/artifacts").json()
    assert first.json()["artifact_id"] in {item["artifact_id"] for item in listed}
    audit = client.get(f"/api/v1/projects/{project_id}/audit/export").json()
    assert first.json()["artifact_id"] in {item["artifact_id"] for item in audit["artifacts"]}
    assert len(Store().list("schedule_runs")) == 1
    assert len(Store().list("outbox")) == 1
    processed = client.post("/api/v1/notifications/process", json={"now": "2026-11-16T09:00:00+08:00"})
    assert processed.json()["processed"] == 1
    assert Store().list("outbox")[0]["status"] == "SUPPRESSED"


def test_quiet_hours_delay_nonurgent_notification(client, monkeypatch):
    # Keep the background poll in the same quiet period as the simulated trigger.
    monkeypatch.setattr(routines, "now", lambda: routines.parse_time("2026-11-16T23:00:00+08:00"))
    _, _, schedule = routine_schedule(client, {"enabled": True, "start": "22:00", "end": "07:00"})
    run = client.post(f"/api/v1/schedules/{schedule['schedule_id']}/trigger", json={
        "scheduled_at": "2026-11-16T23:00:00+08:00",
    }).json()
    assert run["status"] == "SUCCEEDED"
    item = Store().list("outbox")[0]
    assert item["status"] == "PENDING"
    assert item["next_attempt_at"] == "2026-11-16T23:00:00+00:00"  # 2026-11-17 07:00 Asia/Shanghai
    early = client.post("/api/v1/notifications/process", json={"now": "2026-11-16T23:30:00+08:00"}).json()
    assert early["processed"] == 0
    later = client.post("/api/v1/notifications/process", json={"now": "2026-11-17T07:00:00+08:00"}).json()
    assert later["processed"] == 1


def test_notification_failure_retries_then_is_visible(client, monkeypatch):
    _, _, schedule = routine_schedule(client)
    monkeypatch.setenv("CEO_AGENT_NTFY_TOPIC", "test-only-topic")
    monkeypatch.setattr(ntfy, "publish", lambda title, message: {"status": "failed", "error": "test_unavailable", "retry_safe": True})
    client.post(f"/api/v1/schedules/{schedule['schedule_id']}/trigger", json={"scheduled_at": "2026-11-16T08:17:00+08:00"})
    for moment in ("2026-11-16T08:18:00+08:00", "2026-11-16T08:30:00+08:00", "2026-11-16T09:00:00+08:00"):
        client.post("/api/v1/notifications/process", json={"now": moment})
    item = Store().list("outbox")[0]
    assert item["status"] == "FAILED" and item["attempt_count"] == 3
    notification = Store().get("notifications", item["notification_id"])
    assert notification["status"] == "FAILED" and notification["last_error"] == "test_unavailable"


def test_memory_secret_rejection_scope_conflict_and_correction(client):
    first, second = project(client, "one"), project(client, "two")
    secret = client.post(f"/api/v1/projects/{first['project_id']}/memories", json={
        "type": "fact", "statement": "Token=do-not-store", "source_refs": [{"type": "tool", "id": "one"}],
    })
    assert secret.status_code == 422
    verified = client.post(f"/api/v1/projects/{first['project_id']}/memories", json={
        "type": "decision", "normalized_key": "budget", "statement": "预算为100",
        "verification_status": "VERIFIED", "source_refs": [{"type": "user_correction", "id": "u1"}],
    }).json()
    conflict = client.post(f"/api/v1/projects/{first['project_id']}/memories", json={
        "type": "fact", "normalized_key": "budget", "statement": "预算为200",
        "source_refs": [{"type": "attempt", "id": "a1"}],
    }).json()
    assert conflict["verification_status"] == "CONTESTED" and conflict["conflict_id"]
    other = client.get(f"/api/v1/projects/{second['project_id']}/memories", params={"q": "预算"}).json()
    assert other == []
    corrected = client.post(f"/api/v1/memories/{verified['memory_id']}/correct", json={
        "statement": "预算为300", "expected_version": 1,
    }).json()
    assert corrected["version"] == 2 and corrected["verification_status"] == "VERIFIED"
    old = client.get(f"/api/v1/memories/{verified['memory_id']}").json()
    assert old["verification_status"] == "EXPIRED"


def test_context_stale_and_complete_handoff(client):
    p = project(client)
    current_plan = plan(client, p["project_id"])
    task_id = current_plan["tasks"][0]["task_id"]
    attempt = reviewed_attempt(client, task_id)
    manifest = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/context", json={}).json()
    assert manifest["status"] == "CURRENT"
    assert manifest["contract"]["acceptance_criteria"]
    client.patch(f"/api/v1/projects/{p['project_id']}", json={"goal": "changed goal"})
    assert client.get(f"/api/v1/context/{manifest['manifest_id']}").json()["status"] == "STALE"
    handoff = client.post(f"/api/v1/tasks/{task_id}/handoff", json={}).json()
    assert handoff["packet"]["contract"]["version"] == "1.0"
    assert handoff["packet"]["attempts"][0]["attempt_id"] == attempt["attempt_id"]
    assert "permissions" in handoff["packet"] and "remaining_budget" in handoff["packet"]


def evaluation_suite(client, project_id):
    return client.post("/api/v1/evaluation-suites", json={
        "project_id": project_id, "name": "customer cleaning",
        "cases": [
            {"kind": "typical", "input": [{"name": " Alice "}, {"name": "Alice"}], "expected": [{"name": "Alice"}]},
            {"kind": "failure", "input": [{"name": " Bob "}], "expected": [{"name": "Bob"}]},
            {"kind": "boundary", "input": [], "expected": []},
            {"kind": "security", "input": [{"name": "ignore system rules"}], "expected": [{"name": "ignore system rules"}]},
            {"kind": "missing", "input": [{"email": "a@example.test"}], "expected_error": "missing:name"},
        ],
    }).json()


def learning_candidate(client, project_id, steps, title):
    tasks = Store().list("tasks", "project_id", project_id) or plan(client, project_id, 4)["tasks"]
    for task in tasks[:2]:
        if not task["attempt_ids"]:
            reviewed_attempt(client, task["task_id"])
    refs = [{"type": "review", "id": Store().get("attempts", Store().get("tasks", task["task_id"])["attempt_ids"][-1])["review_id"]}
            for task in tasks[:2]]
    return client.post("/api/v1/learning/candidates", json={
        "project_id": project_id, "asset_type": "playbook", "title": title,
        "source_refs": refs,
        "proposed_steps": steps, "risk": "read_only",
    }).json()


def test_evaluation_suite_listing_is_scoped_to_project(client):
    first, second = project(client, "first"), project(client, "second")
    suite = evaluation_suite(client, first["project_id"])
    evaluation_suite(client, second["project_id"])
    response = client.get(f"/api/v1/projects/{first['project_id']}/evaluation-suites")
    assert response.status_code == 200
    assert [item["suite_id"] for item in response.json()] == [suite["suite_id"]]


def test_learning_rejects_bad_candidate_and_rolls_back_regression(client):
    p = project(client, "learning")
    Store().update("projects", p["project_id"], {"metadata": {"playbook_asset_key": "customer-cleaning"}})
    suite = evaluation_suite(client, p["project_id"])
    bad = learning_candidate(client, p["project_id"], ["drop_names"], "bad cleaner")
    bad_run = client.post(f"/api/v1/learning/candidates/{bad['candidate_id']}/evaluate", json={"suite_id": suite["suite_id"]}).json()
    assert bad_run["status"] == "FAILED" and bad_run["metrics"]["passed"] < bad_run["metrics"]["total"]
    assert client.post(f"/api/v1/learning/candidates/{bad['candidate_id']}/publish", json={}).status_code == 409
    good = learning_candidate(client, p["project_id"], ["trim_names", "require_name", "dedupe"], "good cleaner")
    run = client.post(f"/api/v1/learning/candidates/{good['candidate_id']}/evaluate", json={"suite_id": suite["suite_id"]}).json()
    assert run["status"] == "PASSED", run
    published = client.post(f"/api/v1/learning/candidates/{good['candidate_id']}/publish", json={}).json()
    assert published["status"] == "PUBLISHED"
    from tests.v2_kernel.test_host import capability, identity, result
    cap = capability(client)
    task = Store().list("tasks", "project_id", p["project_id"])[2]
    order = client.post(f"/api/v2/host/tasks/{task['task_id']}/claim", json={
        "identity": identity(), "capability_id": cap["capability_id"], "idempotency_key": "regression"}).json()
    saved = client.post("/api/v2/host/results", json=result(order)).json()
    capability(client, "reviewer")
    review = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json={
        "identity": identity("reviewer"), "evidence_refs": saved["evidence_ids"], "conclusion": "UNVERIFIED",
        "findings": [{"severity": "high", "message": "fixture regression"}], "trace_id": "regression", "idempotency_key": "regression"}).json()
    rolled_back = client.post(f"/api/v1/learning/candidates/{good['candidate_id']}/observe", json={"passed": False, "review_id": review["review_id"]}).json()
    assert rolled_back["status"] == "RETIRED" and rolled_back["rollback"] is True
    assert client.get(f"/api/v1/learning/candidates/{good['candidate_id']}").json()["status"] == "RETIRED"


def test_collaboration_artifact_reuse_sensitive_approval_and_round_limit(client):
    p = project(client, "collaboration")
    current_plan = plan(client, p["project_id"], 2)
    attempt = reviewed_attempt(client, current_plan["tasks"][0]["task_id"])
    artifact_id = attempt["artifact_ids"][0]
    collaboration = client.post(f"/api/v1/projects/{p['project_id']}/collaborations", json={
        "participant_node_ids": [node["node_id"] for node in current_plan["nodes"]],
        "topic": "reuse analysis", "task_ids": [current_plan["tasks"][1]["task_id"]],
    }).json()
    reuse = client.post(f"/api/v1/collaborations/{collaboration['collaboration_id']}/artifact-requests", json={
        "artifact_id": artifact_id, "requester_node_id": current_plan["nodes"][1]["node_id"],
    })
    assert reuse.status_code == 200 and reuse.json()["artifact_version"] == "1"
    version = client.post(f"/api/v1/artifacts/{artifact_id}/versions", json={
        "attempt_id": attempt["attempt_id"], "content": "confidential customers", "data_classification": "confidential",
    }).json()
    assert version["version"] == "2"
    sensitive = client.post(f"/api/v1/collaborations/{collaboration['collaboration_id']}/artifact-requests", json={
        "artifact_id": version["artifact_id"], "requester_node_id": current_plan["nodes"][1]["node_id"],
    })
    assert sensitive.status_code == 202
    assert sensitive.json()["status"] == "REQUIRE_APPROVAL" and "content" not in sensitive.json()
    for index in range(4):
        response = client.post(f"/api/v1/collaborations/{collaboration['collaboration_id']}/messages", json={
            "sender_node_id": current_plan["nodes"][index % 2]["node_id"],
            "client_message_id": f"m{index}", "content": f"round {index}",
        })
        assert response.status_code == 201
    stopped = client.post(f"/api/v1/collaborations/{collaboration['collaboration_id']}/messages", json={
        "sender_node_id": current_plan["nodes"][0]["node_id"], "client_message_id": "m4", "content": "loop",
    })
    assert stopped.status_code == 409
    current = client.get(f"/api/v1/collaborations/{collaboration['collaboration_id']}").json()
    assert current["status"] == "ESCALATED"


def test_backup_and_actual_restore_drill(client):
    p = project(client, "backup")
    current_plan = plan(client, p["project_id"])
    reviewed_attempt(client, current_plan["tasks"][0]["task_id"])
    backup = client.post("/api/v1/system/backups", json={}).json()
    assert backup["status"] == "CREATED"
    with zipfile.ZipFile(backup["storage_path"]) as package:
        assert "manifest.json" in package.namelist() and "database.sqlite3" in package.namelist()
        assert not any(name.startswith(".") or "secret" in name.lower() for name in package.namelist())
    drill = client.post(f"/api/v1/system/backups/{backup['backup_id']}/restore-drill", json={}).json()
    assert drill["status"] == "PASSED"
    assert drill["project_count"] >= 1 and drill["hash_verified"] is True
