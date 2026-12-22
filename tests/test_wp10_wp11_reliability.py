import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from adapters.executors.kimi_code import provider
from services.control_plane.main import create_app
from services.control_plane.routines import run_due_schedules
from services.control_plane.store import Store


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "reliability.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_BACKUPS", str(tmp_path / "backups"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "usage-ledger.json"))
    monkeypatch.setenv("CEO_AGENT_SCHEDULER_INTERVAL", "0.01")
    monkeypatch.delenv("CEO_AGENT_NTFY_TOPIC", raising=False)
    with TestClient(create_app()) as value:
        yield value


def project_with_task(client):
    project = client.post("/api/v1/projects", json={"title": "reliability", "goal": "verify controls"}).json()
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()
    return project, plan["nodes"][0], plan["tasks"][0]


def test_global_pause_blocks_new_attempts_and_due_schedules(client):
    project, node, task = project_with_task(client)
    routine = client.post("/api/v1/routines", json={
        "project_id": project["project_id"], "owner_node_id": node["node_id"], "name": "paused report",
    }).json()
    schedule = client.post(f"/api/v1/routines/{routine['routine_id']}/schedules", json={"enabled": True}).json()
    assert client.post("/api/v1/system/pause", json={"enabled": False}).status_code == 200
    # Make it due only after pause: the live tick may legally execute before pause returns.
    Store().update("schedules", schedule["schedule_id"], {"next_run_at": "2026-01-01T00:00:00+00:00"})
    response = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"})
    assert response.status_code == 409
    assert run_due_schedules() == []
    assert Store().list("schedule_runs") == []
    assert client.post("/api/v1/system/pause", json={"enabled": True}).status_code == 200


def test_global_pause_blocks_approval_resume(client):
    project, _, task = project_with_task(client)
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
    decision = client.post("/api/v1/decisions", json={
        "project_id": project["project_id"], "attempt_id": attempt["attempt_id"],
        "requested_action": {"capability": "provider.resume", "params": {"answer": "continue"}},
    }).json()
    assert client.post("/api/v1/system/pause", json={"enabled": False}).status_code == 200
    response = client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={})
    assert response.status_code == 409
    assert client.get(f"/api/v1/attempts/{attempt['attempt_id']}").json()["status"] == "SUSPENDED"
    assert client.get(f"/api/v1/decisions/{decision['decision_id']}").json()["status"] == "PENDING"
    assert Store().list("grants") == []


def test_lifespan_scheduler_executes_due_routine_and_stops_cleanly(client):
    project, node, _ = project_with_task(client)
    routine = client.post("/api/v1/routines", json={
        "project_id": project["project_id"], "owner_node_id": node["node_id"], "name": "background report",
    }).json()
    schedule = client.post(f"/api/v1/routines/{routine['routine_id']}/schedules", json={"enabled": True}).json()
    Store().update("schedules", schedule["schedule_id"], {"next_run_at": "2026-01-01T00:00:00+00:00"})
    deadline = time.monotonic() + 2
    while not Store().list("schedule_runs") and time.monotonic() < deadline:
        time.sleep(0.02)
    runs = Store().list("schedule_runs")
    assert len(runs) == 1
    assert runs[0]["status"] == "SUCCEEDED"


class BlockingProcess:
    started = threading.Event()

    def __init__(self, command, **kwargs):
        prompt = command[command.index("--prompt") + 1]
        self.attempt_id = json.loads(prompt.split("CONTRACT:\n", 1)[1])["attempt_id"]
        self.returncode = None
        self.terminated = threading.Event()
        BlockingProcess.started.set()

    def communicate(self, timeout=None):
        self.terminated.wait(2)
        receipt = {
            "schema_version": "execution-result/v1", "attempt_id": self.attempt_id, "status": "COMPLETED",
            "summary": "late output must not become an artifact", "artifacts": [], "evidence": [],
            "open_questions": [], "decisions_needed": [], "collaboration_requests": [], "memory_candidates": [],
            "usage": {}, "cleanup_status": "PROCESS_EXITED", "provider_trace_id": "controlled-test",
        }
        output = "\n".join([
            json.dumps({"session_id": "cancel-session", "role": "assistant", "content": json.dumps(receipt)}),
            json.dumps({"session_id": "cancel-session", "type": "usage.record", "usage": {"inputOther": 0, "output": 1, "inputCacheRead": 0, "inputCacheCreation": 0}}),
        ])
        return output, ""

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = -15
        self.terminated.set()

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        self.terminated.wait(timeout)
        if not self.terminated.is_set():
            raise provider.subprocess.TimeoutExpired("controlled", timeout)
        return self.returncode


def test_cancel_terminates_process_and_rejects_late_artifact(client, monkeypatch):
    _, _, task = project_with_task(client)
    BlockingProcess.started.clear()
    monkeypatch.setattr(provider.subprocess, "Popen", BlockingProcess)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(client.post, f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"})
        assert BlockingProcess.started.wait(1)
        current = client.get(f"/api/v1/tasks/{task['task_id']}").json()
        attempt_id = current["attempt_ids"][0]
        cancelled = client.post(f"/api/v1/tasks/{task['task_id']}/cancel")
        assert cancelled.status_code == 200
        assert running.result(timeout=2).status_code == 409
    attempt = client.get(f"/api/v1/attempts/{attempt_id}").json()
    assert attempt["status"] == "CANCELLED"
    assert attempt["cleanup_status"] == "CLEANED"
    assert client.get(f"/api/v1/projects/{task['project_id']}/artifacts").json() == []
    events = client.get(f"/api/v1/projects/{task['project_id']}/events").json()["items"]
    completion = next(item for item in events if item["event_type"] == "CANCEL_COMPLETED")
    assert completion["payload"]["managed_processes_terminated"] == 1
    ledger = provider.load_ledger()
    assert ledger["reserved_tokens"] == 0
    assert ledger["records"][0]["status"] == "CANCELLED"


def test_terminate_terminates_process_and_rejects_late_artifact(client, monkeypatch):
    project, _, task = project_with_task(client)
    BlockingProcess.started.clear()
    monkeypatch.setattr(provider.subprocess, "Popen", BlockingProcess)
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(client.post, f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "kimi"})
        assert BlockingProcess.started.wait(1)
        decision = client.post("/api/v1/decisions", json={
            "project_id": project["project_id"], "decision_type": "TERMINATE",
            "requested_action": {"type": "TERMINATE"},
        }).json()
        approved = client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={})
        assert approved.status_code == 200, approved.text
        assert approved.json()["outcome"]["status"] == "TERMINATED"
        assert running.result(timeout=3).status_code == 409
    current = client.get(f"/api/v1/tasks/{task['task_id']}").json()
    attempt = client.get(f"/api/v1/attempts/{current['attempt_ids'][0]}").json()
    assert attempt["status"] == "CANCELLED"
    assert attempt["cleanup_status"] == "CLEANED"
    assert client.get(f"/api/v1/projects/{project['project_id']}").json()["status"] == "CANCELLED"
    assert client.get(f"/api/v1/projects/{project['project_id']}/artifacts").json() == []
    events = client.get(f"/api/v1/projects/{project['project_id']}/events").json()["items"]
    completion = next(item for item in events if item["event_type"] == "CANCEL_COMPLETED")
    assert completion["payload"]["managed_processes_terminated"] == 1
    assert provider.load_ledger()["records"][0]["status"] == "CANCELLED"
