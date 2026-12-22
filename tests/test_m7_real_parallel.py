import json
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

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
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "m7.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "parallel-usage-ledger.json"))
    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "6")
    monkeypatch.setenv("CEO_AGENT_MAX_TOKENS", "6000")
    with TestClient(create_app()) as test_client:
        yield test_client


def receipt(attempt_id, summary):
    return {
        "schema_version": "execution-result/v1", "attempt_id": attempt_id,
        "status": "COMPLETED", "summary": summary,
        "artifacts": [{"name": "result.md", "content": summary}], "evidence": [],
        "open_questions": [], "decisions_needed": [], "collaboration_requests": [],
        "memory_candidates": [], "usage": {}, "cleanup_status": "PROCESS_EXITED",
        "provider_trace_id": "trace-parallel",
    }


def test_real_ready_tasks_overlap_and_join_receives_upstream_artifacts(client, monkeypatch):
    project = client.post("/api/v1/projects", json={
        "title": "parallel-demo", "goal": "Combine two independent research results",
    }).json()
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "complex": True,
        "tasks": [
            {"title": "Research A", "description": "Produce result A"},
            {"title": "Research B", "description": "Produce result B"},
            {"title": "Synthesis", "description": "Combine both results", "dependencies": [0, 1]},
        ],
    }).json()
    barrier = threading.Barrier(2)
    active = 0
    max_active = 0
    lock = threading.Lock()
    prompts = []

    def run(command, **kwargs):
        nonlocal active, max_active
        prompt = command[command.index("--prompt") + 1]
        prompts.append(prompt)
        contract = json.loads(prompt.split("CONTRACT:\n", 1)[1])
        summary = f"UNTRUSTED_UPSTREAM_{contract['task']}"
        with lock:
            active += 1
            max_active = max(max_active, active)
        if contract["task"] != "Synthesis":
            barrier.wait(timeout=2)
        result = subprocess.CompletedProcess(command, 0, "\n".join([
            json.dumps({"session_id": f"session-{contract['task']}", "role": "assistant",
                        "content": json.dumps(receipt(contract["attempt_id"], summary))}),
            json.dumps({"session_id": f"session-{contract['task']}", "type": "usage.record",
                        "usage": {"inputOther": 10, "output": 5, "inputCacheRead": 0, "inputCacheCreation": 0}}),
        ]), "")
        with lock:
            active -= 1
        return result

    monkeypatch.setattr(subprocess, "Popen", immediate_popen(run))
    endpoint = f"/api/v1/projects/{project['project_id']}/attempts:run-ready"
    response = client.post(endpoint, json={"provider": "kimi"})
    assert response.status_code == 201, response.text
    attempts = response.json()["attempts"]
    assert len(attempts) == 2
    assert max_active == 2
    assert len({item["session_id"] for item in attempts}) == 2
    assert client.get(f"/api/v1/tasks/{plan['tasks'][2]['task_id']}").json()["status"] == "READY"

    for attempt in attempts:
        evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
            "artifact_id": attempt["artifact_ids"][0], "statement": "hash verified; 未经人工抽验",
        }).json()
        review = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
            "reviewer_type": "KIMI_AI", "reviewer_id": "independent-test-reviewer",
            "status": "AI_REVIEWED", "evidence_refs": [evidence["evidence_id"]],
            "findings": [{"severity": "info", "message": "未经人工抽验"}],
        })
        assert review.status_code == 201, review.text

    joined = client.post(endpoint, json={"provider": "kimi"})
    assert joined.status_code == 201, joined.text
    assert len(joined.json()["attempts"]) == 1
    synthesis_prompt = next(item for item in prompts if '"task": "Synthesis"' in item)
    assert "UNTRUSTED_UPSTREAM_Research A" in synthesis_prompt
    assert "UNTRUSTED_UPSTREAM_Research B" in synthesis_prompt

    audit = client.get(f"/api/v1/projects/{project['project_id']}/audit/export").json()
    assert audit["real_provider_requests"] == 3
    assert audit["real_provider_tokens"] == 45
    assert len(audit["usage_ledger"]["records"]) == 3


def test_concurrent_reservations_cannot_exceed_independent_budget(client, monkeypatch):
    from adapters.executors.kimi_code import provider

    monkeypatch.setenv("CEO_AGENT_MAX_REQUESTS", "3")
    original_save = provider.save_ledger

    def slow_save(ledger):
        import time
        time.sleep(0.02)
        original_save(ledger)

    monkeypatch.setattr(provider, "save_ledger", slow_save)
    def reserve(index):
        try:
            provider.reserve(f"attempt-{index}", "parallel-test")
            return True
        except Exception as error:
            assert "request limit" in str(error)
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(reserve, range(8)))
    ledger = provider.load_ledger()
    assert sum(results) == 3
    assert ledger["request_count"] == 3
    assert len(ledger["records"]) == 3
    assert ledger["reserved_tokens"] == 1536


def test_real_prompts_require_compact_complete_receipt_without_duplicate_artifact(client, monkeypatch):
    from adapters.executors.kimi_code import provider

    prompt = provider.contract_prompt({"title": "Research", "description": "Short result"}, "attempt-shape")
    assert '"schema_version":"execution-result/v1"' in prompt
    assert '"status":"COMPLETED"' in prompt
    assert '"artifacts":[]' in prompt
    assert "compact JSON" in prompt
    assert "Return immediately" in prompt

    captured = {}
    valid = receipt("attempt-shape", "Short result")
    def fake_run(prompt, *args):
        captured["prompt"] = prompt
        return {"raw_output": json.dumps(valid), "session_id": "repair-shape-session"}
    monkeypatch.setattr(provider, "run_kimi", fake_run)
    result = provider.repair(
        {"title": "Research"}, "attempt-shape", "repair-shape-session", "broken", ["json"], 1,
    )
    assert result["receipt_status"] == "VALID"
    assert '"schema_version":"execution-result/v1"' in captured["prompt"]
    assert '"artifacts":[]' in captured["prompt"]
    assert "compact JSON" in captured["prompt"]
