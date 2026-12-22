import pytest
from fastapi.testclient import TestClient

from packages.contracts.schemas import Attempt, Project, Task
from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "foundation.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.delenv("CEO_AGENT_NTFY_TOPIC", raising=False)
    with TestClient(create_app()) as value:
        yield value


def make_project(client, title="foundation"):
    return client.post("/api/v1/projects", json={"title": title, "goal": "deliver a trustworthy result"}).json()


def test_device_session_refresh_and_revocation(client):
    device = client.post("/api/v1/identity/devices", json={"name": "phone", "platform": "ios"}).json()
    assert device["session_token"]
    assert "token_hash" not in device["device"] and "session_token" not in device["device"]
    headers = {"X-Device-Token": device["session_token"]}
    refreshed = client.post(f"/api/v1/identity/devices/{device['device']['device_id']}/session", headers=headers).json()
    assert refreshed["session_token"] != device["session_token"]
    response = client.post(
        f"/api/v1/identity/devices/{device['device']['device_id']}/revoke",
        headers={"X-Device-Token": refreshed["session_token"], "If-Match": "1"},
    )
    assert response.status_code == 200
    assert client.get("/api/v1/identity/devices", headers={"X-Device-Token": refreshed["session_token"]}).status_code == 401


def test_authentication_mode_and_revoked_device_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "1")
    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/v1/projects").status_code == 401
        device = client.post("/api/v1/identity/devices", json={"name": "laptop"}).json()
        headers = {"X-Device-Token": device["session_token"]}
        assert client.get("/api/v1/projects", headers=headers).status_code == 200
        client.post(f"/api/v1/identity/devices/{device['device']['device_id']}/revoke", headers={**headers, "If-Match": "1"})
        assert client.get("/api/v1/projects", headers=headers).status_code == 401


def test_optimistic_lock_rejects_old_page(client):
    project = make_project(client)
    first = client.patch(f"/api/v1/projects/{project['project_id']}", json={"title": "new"}, headers={"If-Match": "1"})
    assert first.status_code == 200
    stale = client.patch(f"/api/v1/projects/{project['project_id']}", json={"title": "stale"}, headers={"If-Match": "1"})
    assert stale.status_code == 409
    assert client.get(f"/api/v1/projects/{project['project_id']}").json()["title"] == "new"


def test_router_does_not_create_project_for_simple_conversation(client):
    response = client.post("/api/v1/coordinator/route", json={"message": "你好，解释一下什么是证据链"})
    assert response.status_code == 200
    assert response.json()["route"] == "CONVERSATION"
    assert response.json()["project_required"] is False
    assert client.get("/api/v1/projects").json() == []
    workflow = client.post("/api/v1/coordinator/route", json={"message": "按固定工作流清洗并去重这份名单"}).json()
    assert workflow["runtime_profile"] == "workflow_worker"
    assert workflow["model_required"] is False


def test_multilevel_contract_permissions_only_narrow(client):
    project = make_project(client)
    response = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "complex": True,
        "tasks": [
            {"title": "parent", "permissions": ["artifact.read"], "runtime_profile": "project_manager"},
            {"title": "child", "parent_index": 0, "permissions": ["artifact.read"], "runtime_profile": "explore_worker"},
        ],
    })
    assert response.status_code == 201, response.text
    assert response.json()["nodes"][1]["parent_node_id"] == response.json()["nodes"][0]["node_id"]
    assert response.json()["nodes"][1]["runtime_profile"] == "explore_worker"
    other = make_project(client, "escalation")
    denied = client.post(f"/api/v1/projects/{other['project_id']}/plan", json={
        "complex": True,
        "tasks": [
            {"title": "parent", "permissions": ["artifact.read"]},
            {"title": "child", "parent_index": 0, "permissions": ["artifact.read", "network.send"]},
        ],
    })
    assert denied.status_code == 422


def test_fencing_and_duplicate_callback_are_safe(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "callback.sqlite3"))
    store = Store(tmp_path / "callback.sqlite3")
    with TestClient(create_app()) as client:
        store.insert("projects", Project(project_id="p", title="callback", goal="test"))
        store.insert("tasks", Task(task_id="t", project_id="p", node_id="n", title="callback", description="test"))
        attempt = store.insert("attempts", Attempt(task_id="t", provider="fake", model="fake", status="RUNNING"))
        old_token = attempt["fencing_token"]
        current = store.rotate_lease(attempt["attempt_id"])
        stale = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/callbacks", json={
            "provider_event_id": "one", "fencing_token": old_token, "status": "SUBMITTED",
        })
        assert stale.status_code == 409
        first = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/callbacks", json={
            "provider_event_id": "one", "fencing_token": current["fencing_token"], "status": "SUBMITTED",
        })
        second = client.post(f"/api/v1/attempts/{attempt['attempt_id']}/callbacks", json={
            "provider_event_id": "one", "fencing_token": current["fencing_token"], "status": "SUBMITTED",
        })
        assert first.status_code == second.status_code == 200, (first.text, second.text)
        assert first.json()["event_id"] == second.json()["event_id"]


def test_permission_simulator_default_deny_and_scope(client):
    project = make_project(client)
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "tasks": [{"title": "reader", "permissions": ["artifact.read"]}],
    }).json()
    node_id = plan["nodes"][0]["node_id"]
    denied = client.post("/api/v1/permissions/check", json={
        "node_id": node_id, "capability": "network.send", "action": "write", "resource": "safe/a", "params": {},
    })
    assert denied.status_code == 200
    assert denied.json()["decision"] == "DENY"
    traversal = client.post("/api/v1/permissions/check", json={
        "node_id": node_id, "capability": "artifact.read", "action": "read", "resource": "safe/../secret", "params": {},
    })
    assert traversal.json()["decision"] == "DENY"


def test_parent_revocation_cascades_to_child_grant(client):
    project = make_project(client)
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "complex": True,
        "tasks": [
            {"title": "parent", "permissions": ["artifact.read"]},
            {"title": "child", "parent_index": 0, "permissions": ["artifact.read"]},
        ],
    }).json()
    parent, child = plan["nodes"]
    decision = client.post("/api/v1/decisions", json={
        "project_id": project["project_id"], "requested_action": {
            "capability": "artifact.read", "resource_path": "project/data", "params": {"version": 1},
        },
    }).json()
    client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={})
    grant = client.post("/api/v1/permissions/grants", json={
        "decision_id": decision["decision_id"], "node_id": child["node_id"],
    }).json()
    assert grant["status"] == "ACTIVE"
    revoked = client.post(f"/api/v1/responsibilities/{parent['node_id']}/revoke", json={})
    assert revoked.status_code == 200
    assert client.get(f"/api/v1/permissions/grants/{grant['grant_id']}").json()["status"] == "REVOKED"
    nodes = client.get(f"/api/v1/projects/{project['project_id']}/responsibilities").json()
    assert all(node["status"] == "CANCELLED" for node in nodes)


def test_decision_actions_have_real_domain_outcomes(client):
    project = make_project(client)
    plan = client.post(f"/api/v1/projects/{project['project_id']}/plan", json={
        "tasks": [{"title": "owned work"}],
    }).json()
    node_id = plan["nodes"][0]["node_id"]
    decision = client.post("/api/v1/decisions", json={
        "project_id": project["project_id"], "decision_type": "REASSIGN",
        "requested_action": {"node_id": node_id, "new_owner": "replacement"},
    }).json()
    approved = client.post(f"/api/v1/decisions/{decision['decision_id']}/approve", json={})
    assert approved.status_code == 200
    node = client.get(f"/api/v1/responsibilities/{node_id}").json()
    assert node["accountable_owner"] == "replacement"
    assert approved.json()["outcome"]["status"] == "REASSIGNED"
