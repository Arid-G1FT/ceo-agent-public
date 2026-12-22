import json
from urllib.error import URLError

import pytest
from fastapi.testclient import TestClient

from adapters.notifications import ntfy
from services.control_plane.main import create_app


class FakeResponse:
    def __init__(self, payload):
        self.status = 200
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "notifications.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.delenv("CEO_AGENT_NTFY_TOPIC", raising=False)
    with TestClient(create_app()) as test_client:
        yield test_client


def create_task(client, title="private task"):
    project = client.post("/api/v1/projects", json={
        "title": "private project", "goal": "CONFIDENTIAL GOAL",
    }).json()
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "tasks": [{"title": title, "description": "private description"}],
    }).json()
    return project, plan["tasks"][0]


def test_publish_is_disabled_without_topic(monkeypatch):
    monkeypatch.delenv("CEO_AGENT_NTFY_TOPIC", raising=False)
    assert ntfy.publish("title", "message") == {"status": "disabled"}


def test_publish_sends_utf8_and_checks_message_receipt(monkeypatch):
    monkeypatch.setenv("CEO_AGENT_NTFY_TOPIC", "topic-test")
    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return FakeResponse({
            "id": "receipt-1", "event": "message",
            "message": request.data.decode("utf-8"),
        })

    monkeypatch.setattr(ntfy, "urlopen", fake_urlopen)
    result = ntfy.publish("title", "中文通知")
    assert result == {"status": "sent", "id": "receipt-1"}
    request, timeout = requests[0]
    assert request.full_url == "https://ntfy.sh/topic-test"
    assert request.data.decode("utf-8") == "中文通知"
    assert request.get_header("Content-type") == "text/plain; charset=utf-8"
    assert timeout == 5


def test_publish_rejects_attachment_and_network_failure(monkeypatch):
    monkeypatch.setenv("CEO_AGENT_NTFY_TOPIC", "topic-test")
    monkeypatch.setattr(ntfy, "urlopen", lambda *_, **__: FakeResponse({
        "event": "message", "message": "You received a file: attachment.txt",
    }))
    assert ntfy.publish("title", "plain text")["status"] == "failed"

    def offline(*_, **__):
        raise URLError("offline")

    monkeypatch.setattr(ntfy, "urlopen", offline)
    assert ntfy.publish("title", "plain text") == {
        "status": "failed", "error": "URLError",
    }


def test_done_and_morning_notifications_hide_business_content(client, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_NTFY_TOPIC", "topic-test")
    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        return FakeResponse({
            "id": f"receipt-{len(requests)}", "event": "message",
            "message": request.data.decode("utf-8"),
        })

    monkeypatch.setattr(ntfy, "urlopen", fake_urlopen)
    project, task = create_task(client)
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
    assert requests == [], "unverified output must not trigger a completion notification"
    evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": attempt["artifact_ids"][0], "statement": "simulated only",
    }).json()
    review = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
        "reviewer_type": "KIMI_AI", "reviewer_id": "independent", "status": "AI_REVIEWED",
        "evidence_refs": [evidence["evidence_id"]], "findings": [],
    })
    assert review.status_code == 201, review.text
    assert len(requests) == 1
    done_message = requests[0].data.decode("utf-8")
    assert "CONFIDENTIAL" not in done_message and "private task" not in done_message

    morning = client.post(f"/api/v1/projects/{project['project_id']}/notifications/morning-briefing")
    assert morning.status_code == 200, morning.text
    assert morning.json()["status"] == "sent"
    morning_message = requests[1].data.decode("utf-8")
    assert "1 done" in morning_message
    assert "CONFIDENTIAL" not in morning_message
    events = client.get(f"/api/v1/projects/{project['project_id']}/events").json()["items"]
    assert [item["event_type"] for item in events].count("NOTIFICATION_SENT") == 2


def test_failed_attempt_sends_notification_without_error_details(client, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_NTFY_TOPIC", "topic-test")
    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        return FakeResponse({
            "id": "failure-receipt", "event": "message",
            "message": request.data.decode("utf-8"),
        })

    monkeypatch.setattr(ntfy, "urlopen", fake_urlopen)

    def fail(_):
        from adapters.executors.kimi_code.provider import ProviderError
        raise ProviderError("sensitive provider detail", 502)

    monkeypatch.setattr("services.control_plane.main.execute_fake", fail)
    _, task = create_task(client)
    response = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"})
    assert response.status_code == 502
    message = requests[0].data.decode("utf-8")
    assert "sensitive provider detail" not in message
    assert task["task_id"][:8] in message


def test_delivery_failure_does_not_change_task_completion(client, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_NTFY_TOPIC", "topic-test")

    def offline(*_, **__):
        raise URLError("offline")

    monkeypatch.setattr(ntfy, "urlopen", offline)
    project, task = create_task(client)
    attempt = client.post(f"/api/v1/tasks/{task['task_id']}/attempts", json={"provider": "fake"}).json()
    evidence = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/evidence", json={
        "artifact_id": attempt["artifact_ids"][0], "statement": "simulated only",
    }).json()
    review = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/reviews", json={
        "reviewer_type": "KIMI_AI", "reviewer_id": "independent", "status": "AI_REVIEWED",
        "evidence_refs": [evidence["evidence_id"]], "findings": [],
    })
    assert review.status_code == 201, review.text
    assert client.get(f"/api/v1/tasks/{task['task_id']}").json()["status"] == "DONE"
    events = client.get(f"/api/v1/projects/{project['project_id']}/events").json()["items"]
    notification = next(event for event in events if event["event_type"] == "NOTIFICATION_FAILED")
    assert notification["payload"]["delivery"] == {"status": "failed", "error": "URLError"}
    assert events[-1]["event_type"] == "PROJECT_COMPLETED"
