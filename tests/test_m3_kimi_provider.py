import hashlib
import json
import subprocess

import pytest
from fastapi.testclient import TestClient

from services.control_plane.main import create_app


class ImmediateProcess:
    def __init__(self, completed):
        self.completed = completed
        self.returncode = completed.returncode

    def communicate(self, timeout=None):
        return self.completed.stdout, self.completed.stderr


def immediate_popen(run):
    return lambda command, **kwargs: ImmediateProcess(run(command, **kwargs))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "m3.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "usage-ledger.json"))
    with TestClient(create_app()) as test_client:
        yield test_client


def test_authorized_default_budget_preserves_used_capacity(client, monkeypatch):
    from adapters.executors.kimi_code import provider

    monkeypatch.delenv("CEO_AGENT_MAX_REQUESTS", raising=False)
    monkeypatch.delenv("CEO_AGENT_MAX_TOKENS", raising=False)
    ledger = provider.load_ledger()
    ledger.update({"request_count": 59, "total_tokens": 119900, "reserved_tokens": 0})
    provider.save_ledger(ledger)

    status = client.get("/api/v1/provider/status").json()
    assert status["max_real_requests"] == 60
    assert status["max_total_tokens"] == 120000
    _, reserved = provider.reserve("attempt-authorized-default", "test")
    assert reserved == 100
    assert provider.load_ledger()["request_count"] == 60


def project_with_task(client):
    project = client.post("/api/v1/projects", json={
        "title": "real-demo", "goal": "Write a concise local project brief",
    }).json()
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    return project, plan["tasks"][0]


def receipt(attempt_id, summary="A concise brief.\n"):
    return {
        "schema_version": "execution-result/v1",
        "attempt_id": attempt_id,
        "status": "COMPLETED",
        "summary": summary,
        "artifacts": [{"name": "brief.md", "content": summary}],
        "evidence": [],
        "open_questions": [],
        "decisions_needed": [],
        "collaboration_requests": [],
        "memory_candidates": [],
        "usage": {},
        "cleanup_status": "PROCESS_EXITED",
        "provider_trace_id": "trace-demo",
    }


def fake_completed_process(monkeypatch, payload, session_id="session-real-1"):
    def run(command, **kwargs):
        assert "--skills-dir" in command
        assert "--model" in command
        assert command[command.index("--model") + 1] == "kimi-code/k3"
        text = payload if isinstance(payload, str) else json.dumps(payload)
        lines = [
            json.dumps({"session_id": session_id, "role": "assistant", "content": text}),
            json.dumps({"session_id": session_id, "type": "usage.record", "usage": {
                "inputOther": 10, "output": 5, "inputCacheRead": 0, "inputCacheCreation": 0,
            }}),
        ]
        return subprocess.CompletedProcess(command, 0, "\n".join(lines), "")
    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))


def test_real_attempt_receipt_artifact_usage_and_audit(client, monkeypatch):
    project, task = project_with_task(client)

    def run(command, **kwargs):
        prompt = command[command.index("--prompt") + 1]
        attempt_id = json.loads(prompt.split("CONTRACT:\n", 1)[1])["attempt_id"]
        return subprocess.CompletedProcess(command, 0, "\n".join([
            json.dumps({"session_id": "real-session-A", "role": "assistant", "content": json.dumps(receipt(attempt_id))}),
            json.dumps({"session_id": "real-session-A", "type": "usage.record", "usage": {"inputOther": 10, "output": 5, "inputCacheRead": 0, "inputCacheCreation": 0}}),
        ]), "")

    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    response = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"})
    assert response.status_code == 201, response.text
    attempt = response.json()
    assert attempt["provider"] == "kimi"
    assert attempt["receipt"]["simulated_only"] is False
    assert attempt["receipt"]["session_id"] == "real-session-A"
    assert attempt["receipt"]["usage"]["total_tokens"] == 15
    assert attempt["receipt_status"] == "VALID"
    artifact = client.get(f"/api/v1/artifacts/{attempt['artifact_ids'][0]}").json()
    content = client.get(f"/api/v1/artifacts/{artifact['artifact_id']}/download").content
    assert hashlib.sha256(content).hexdigest() == artifact["sha256"]
    audit = client.get(f"/api/v1/projects/{project['project_id']}/audit/export").json()
    assert audit["provider_mode"] == "REAL_KIMI"
    assert audit["real_provider_requests"] == 1
    assert audit["real_provider_tokens"] == 15
    assert audit["usage_ledger"]["records"][0]["status"] == "SETTLED"


@pytest.mark.parametrize("profile,instruction", [
    ("workflow_worker", "Follow the fixed workflow"),
    ("explore_worker", "Explore alternatives and assumptions"),
    ("project_manager", "Coordinate scope, dependencies, and acceptance"),
    ("independent_reviewer", "Independently assess evidence and acceptance criteria"),
])
def test_runtime_profile_reaches_real_prompt(client, monkeypatch, profile, instruction):
    project = client.post("/api/v1/projects", json={"title": "profile-test", "goal": "test profile"}).json()
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "complex": True,
        "tasks": [{"title": "profile task", "description": "return a concise result", "runtime_profile": profile}],
    }).json()
    captured = {}

    def run(command, **kwargs):
        prompt = command[command.index("--prompt") + 1]
        captured["prompt"] = prompt
        attempt_id = json.loads(prompt.split("CONTRACT:\n", 1)[1])["attempt_id"]
        return subprocess.CompletedProcess(command, 0, json.dumps({
            "session_id": f"session-{profile}", "role": "assistant", "content": json.dumps(receipt(attempt_id)),
        }), "")

    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    response = client.post(f"/api/v1/tasks/{plan['tasks'][0]['task_id']}/attempts", json={"provider": "kimi"})
    assert response.status_code == 201, response.text
    assert f'"runtime_profile": "{profile}"' in captured["prompt"]
    assert instruction in captured["prompt"]


def test_real_budget_reservation_and_limit(client, monkeypatch):
    _, task = project_with_task(client)
    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "1")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps({
            "session_id": "budget-session", "role": "assistant", "content": "not-json",
        }), "")
    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    assert client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"}).status_code == 201
    second = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"})
    assert second.status_code == 429
    assert len(calls) == 1


def test_bad_receipt_two_readonly_repairs_then_quarantine(client, monkeypatch):
    _, task = project_with_task(client)
    responses = iter(["broken-original", "broken-repair-1", "broken-repair-2"])

    def run(command, **kwargs):
        content = next(responses)
        return subprocess.CompletedProcess(command, 0, '\n'.join([
            json.dumps({"session_id": "repair-session", "role": "assistant", "content": content}),
            json.dumps({"type": "usage.record", "usage": {"inputOther": 1, "output": 1, "inputCacheRead": 0, "inputCacheCreation": 0}}),
        ]), "")
    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"}).json()
    assert attempt["receipt_status"] == "INVALID"
    original_id = attempt["artifact_ids"][0]
    original = client.get(f"/api/v1/artifacts/{original_id}").json()
    for expected_round in (1, 2):
        repaired = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/repair")
        assert repaired.status_code == 200, repaired.text
        assert repaired.json()["receipt_repair_round"] == expected_round
        assert repaired.json()["receipt_status"] == "INVALID"
    exhausted = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/repair")
    assert exhausted.status_code == 409
    unchanged = client.get(f"/api/v1/artifacts/{original_id}").json()
    assert unchanged["sha256"] == original["sha256"]
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "UNVERIFIED"


def test_review_severity_and_artifact_trace_contract(client):
    project, task = project_with_task(client)
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
    evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": attempt["artifact_ids"][0], "statement": "hash checked; 未经人工抽验",
    }).json()
    response = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
        "reviewer_type": "KIMI_AI", "reviewer_id": "independent", "status": "AI_REVIEWED",
        "evidence_refs": [evidence["evidence_id"]],
        "findings": [{"severity": "critical", "message": "wrong result"}],
    })
    assert response.status_code == 201
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "UNVERIFIED"
    artifacts = client.get(f"/api/v1/projects/{project['project_id']}/artifacts").json()
    assert artifacts[0]["evidence_ids"] == [evidence["evidence_id"]]
    assert artifacts[0]["review_status"] == "AI_REVIEWED"


def test_independent_kimi_review_uses_new_session_and_records_ai_limit(client, monkeypatch):
    project, task = project_with_task(client)

    def run(command, **kwargs):
        prompt = command[command.index("--prompt") + 1]
        reviewing = prompt.startswith("Independently review")
        session_id = "review-session" if reviewing else "execution-session"
        if reviewing:
            assert "delegated automated acceptance" in prompt
            assert '{"status":"AI_REVIEWED","findings":[]}' in prompt
            assert "Return immediately" in prompt
            content = "```json\n" + json.dumps({"status": "AI_REVIEWED", "findings": []}) + "\n```"
        else:
            attempt_id = json.loads(prompt.split("CONTRACT:\n", 1)[1])["attempt_id"]
            content = json.dumps(receipt(attempt_id))
        return subprocess.CompletedProcess(command, 0, "\n".join([
            json.dumps({"session_id": session_id, "role": "assistant", "content": content}),
            json.dumps({"session_id": session_id, "type": "usage.record", "usage": {"inputOther": 0, "output": 7, "inputCacheRead": 0, "inputCacheCreation": 0}}),
        ]), "")

    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"}).json()
    evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": attempt["artifact_ids"][0], "statement": "SHA-256 verified by local writer",
    }).json()
    review = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews/auto")
    assert review.status_code == 201, review.text
    assert review.json()["review_session_id"] == "review-session"
    assert review.json()["review_session_id"] != attempt["session_id"]
    assert review.json()["findings"][-1]["message"] == "未经人工抽验"
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "DONE"
    audit = client.get(f"/api/v1/projects/{project['project_id']}/audit/export").json()
    assert audit["real_provider_requests"] == 2
    assert audit["real_provider_tokens"] == 14
    repeated = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews/auto")
    assert repeated.status_code == 409
    audit = client.get(f"/api/v1/projects/{project['project_id']}/audit/export").json()
    assert audit["real_provider_requests"] == 2


def test_failed_cli_preserves_redacted_diagnostics_and_releases_task(client, monkeypatch, tmp_path):
    _, task = project_with_task(client)
    output_root = tmp_path / "provider-output"
    monkeypatch.setenv("CEO_AGENT_PROVIDER_OUTPUT", str(output_root))

    def run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 1, "", "fatal: Authorization: Bearer secret-value\ninvalid option",
        )

    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    response = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"})
    assert response.status_code == 502
    assert "invalid option" in response.json()["detail"]
    assert "secret-value" not in response.json()["detail"]
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "UNVERIFIED"
    logs = list(output_root.glob("*.json"))
    assert len(logs) == 1
    diagnostic = json.loads(logs[0].read_text(encoding="utf-8"))
    assert "invalid option" in diagnostic["stderr"]
    assert "secret-value" not in diagnostic["stderr"]
    raw = "\nfatal: Authorization: Bearer secret-value\ninvalid option"
    assert diagnostic["raw_sha256"] == hashlib.sha256(raw.encode("utf-8")).hexdigest()
    events = client.get(f"/api/v1/projects/{task['project_id']}/events").json()["items"]
    assert [event["event_type"] for event in events][-2:] == ["ATTEMPT_FAILED", "TASK_UNVERIFIED"]


def test_repair_emits_one_completion_event(client, monkeypatch):
    _, task = project_with_task(client)
    responses = iter(["broken-original", "broken-repair"])

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, '\n'.join([
            json.dumps({"session_id": "repair-session", "role": "assistant", "content": next(responses)}),
            json.dumps({"type": "usage.record", "usage": {"inputOther": 1, "output": 1, "inputCacheRead": 0, "inputCacheCreation": 0}}),
        ]), "")

    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"}).json()
    assert client.post(f"/api/v1/attempts/{attempt['attempt_id']}/repair").status_code == 200
    events = client.get(f"/api/v1/projects/{task['project_id']}/events").json()["items"]
    completions = [event for event in events if event["event_type"] == "ATTEMPT_COMPLETED"]
    assert len(completions) == 2


def test_controlled_provider_uses_project_storage_without_exposing_env_key(client, monkeypatch, tmp_path):
    _, task = project_with_task(client)
    home = tmp_path / "controlled-kimi-home"
    monkeypatch.setenv("CEO_AGENT_KIMI_HOME", str(home))
    monkeypatch.setenv("KIMI_API_KEY", "not-to-be-printed")
    monkeypatch.setenv("KIMI_BASE_URL", "https://agent-gw.kimi.com/coding/")
    captured = {}

    def run(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        prompt = command[command.index("--prompt") + 1]
        attempt_id = json.loads(prompt.split("CONTRACT:\n", 1)[1])["attempt_id"]
        return subprocess.CompletedProcess(command, 0, json.dumps({
            "session_id": "local-session", "role": "assistant", "content": json.dumps(receipt(attempt_id)),
        }), "")

    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    response = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"})
    assert response.status_code == 201
    assert captured["env"]["KIMI_CODE_HOME"] == str(home)
    assert captured["env"]["KIMI_MODEL_NAME"] == "k3"
    assert captured["env"]["KIMI_MODEL_API_KEY"] == "not-to-be-printed"
    assert captured["env"]["KIMI_MODEL_BASE_URL"] == "https://agent-gw.kimi.com/coding/v1"
    assert "--model" not in captured["command"]
    assert all("not-to-be-printed" not in part for part in captured["command"])


def test_attempt_round_numbers_increase_per_task(client):
    _, task = project_with_task(client)
    first = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
    second = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
    assert (first["execution_round_seq"], second["execution_round_seq"]) == (1, 2)


def test_kimi_contract_limits_and_zero_tool_snapshot(client, monkeypatch):
    _, task = project_with_task(client)
    captured = {}

    def run(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        prompt = command[command.index("--prompt") + 1]
        attempt_id = json.loads(prompt.split("CONTRACT:\n", 1)[1])["attempt_id"]
        return subprocess.CompletedProcess(command, 0, json.dumps({
            "session_id": "limits-session", "role": "assistant", "content": json.dumps(receipt(attempt_id)),
        }), "")

    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    assert client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"}).status_code == 201
    assert captured["env"]["KIMI_MODEL_MAX_COMPLETION_TOKENS"] == "1024"
    assert captured["env"]["KIMI_LOOP_MAX_STEPS_PER_TURN"] == "1"
    assert captured["env"]["KIMI_LOOP_MAX_ATTEMPTS_PER_STEP"] == "1"
    agent_file = captured["command"][captured["command"].index("--agent-file") + 1]
    agent_text = open(agent_file, encoding="utf-8").read()
    assert "tools: []" in agent_text
    assert "subagents: []" in agent_text
    skills_dir = captured["command"][captured["command"].index("--skills-dir") + 1]
    import os
    assert os.listdir(skills_dir) == []


def test_token_budget_reservation_and_reconciliation(client, monkeypatch):
    from adapters.executors.kimi_code import provider
    monkeypatch.setenv("CEO_AGENT_MAX_TOKENS", "600")
    receipt_id, reserved = provider.reserve("attempt-budget", "test")
    assert reserved == 512
    ledger = provider.load_ledger()
    assert ledger["request_count"] == 1
    assert ledger["reserved_tokens"] == 512
    record = provider.settle(receipt_id, reserved, tokens=77, status="SETTLED", usage={"output": 77})
    assert record["tokens"] == 77
    ledger = provider.load_ledger()
    assert ledger["total_tokens"] == 77
    assert ledger["reserved_tokens"] == 0
    monkeypatch.setenv("CEO_AGENT_MAX_TOKENS", "77")
    with pytest.raises(Exception, match="token budget"):
        provider.reserve("attempt-over-budget", "test")
