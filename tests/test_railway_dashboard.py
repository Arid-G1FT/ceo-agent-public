"""Production dashboard boundary exercised with a disposable owner and SQLite."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import secrets
from threading import Barrier
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from packages.contracts.schemas import Attempt, Task
from services.control_plane import cloud_dashboard
from services.control_plane.railway import create_cloud_app
from services.control_plane.domain import DomainError
from services.control_plane.store import Store

ORIGIN = "https://ceo-dashboard.example.invalid"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    key = secrets.token_urlsafe(32)
    monkeypatch.setenv("CEO_AGENT_ADMIN_KEY_SHA256", hashlib.sha256(key.encode()).hexdigest())
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "absent.json"))
    p, q = str(uuid4()), str(uuid4())
    db = Store()
    for project in (p, q):
        db.insert("projects", {"project_id": project, "title": project, "status": "ACTIVE"})
    with TestClient(create_cloud_app(), base_url=ORIGIN) as client:
        yield client, {"Authorization": "Bearer " + key, "Origin": ORIGIN}, p, q


def test_project_launch_requires_human_and_refuses_replay(setup):
    c, auth, p, q = setup
    assert c.get("/dashboard/api/state").status_code == 401
    launch = c.post("/dashboard/api/launch", json={"project_id": p})
    assert launch.status_code == 200
    uri = urlsplit(launch.json()["url"])
    assert uri.scheme + "://" + uri.netloc == ORIGIN and uri.path == "/dashboard/"
    assert not uri.query and uri.fragment.startswith("ticket=")
    body = {"ticket": uri.fragment.removeprefix("ticket=")}
    exchange = "/dashboard/api/exchange"
    assert c.post(exchange, json=body, headers={"Origin": ORIGIN}).status_code == 401
    assert c.post(exchange, json=body, headers={**auth, "Origin": "https://other.invalid"}).status_code == 403
    ok = c.post(exchange, json=body, headers=auth)
    assert ok.status_code == 200
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
    assert c.post(exchange, json=body, headers=auth).status_code in (401, 409)
    state = c.get("/dashboard/api/state").json()
    assert state["project"]["project_id"] == p and state["kickoff"] is None
    assert state["usage"] == {"status":"UNAVAILABLE", "input_tokens":None, "output_tokens":None}
    assert state["tasks"] == [] and state["progress"] == {"accepted": 0, "total": 0, "percent": None}
    assert "usage_ledger" not in state and q not in str(state)
    assert c.get("/api/v1/projects").status_code == 401
    assert c.get("/dashboard/api/report").status_code == 404
    d = c.post("/api/v1/decisions", headers=auth, json={"project_id":p,"decision_type":"APPROVAL","requested_action":{"capability":"read"}})
    foreign = c.post("/api/v1/decisions", headers=auth, json={"project_id":q,"decision_type":"APPROVAL","requested_action":{"capability":"read"}})
    assert d.status_code == foreign.status_code == 201
    foreign_route = "/dashboard/api/decisions/"+foreign.json()["decision_id"]+"/reject"
    assert c.post(foreign_route, json={}, headers=auth).status_code == 404
    route = "/dashboard/api/decisions/"+d.json()["decision_id"]+"/reject"
    assert c.post(route, json={}, headers={"Origin":ORIGIN}).status_code == 401
    assert c.post(route, json={}, headers={**auth,"Origin":"https://other.invalid"}).status_code == 403
    assert c.post(route, json={}, headers=auth).json()["status"] == "REJECTED"
    assert c.post(route, json={}, headers=auth).status_code == 409


def test_launch_does_not_disclose_project_existence(setup):
    c, auth, p, _ = setup
    for project_id in (p, str(uuid4())):
        response = c.post("/dashboard/api/launch", json={"project_id":project_id})
        assert response.status_code == 200 and set(response.json()) == {"url","expires_in"}
    assert c.post("/dashboard/api/launch", json={"project_id":"../settings"}).status_code == 422
    assert c.post("/dashboard/api/exchange", json={"ticket":"garbage"}, headers=auth).status_code == 401


def test_multiple_tabs_preserve_project_scope(setup):
    c, auth, p, q = setup
    for project in (p, q):
        link = c.post("/dashboard/api/launch", json={"project_id":project}).json()["url"]
        body = {"ticket":urlsplit(link).fragment.removeprefix("ticket=")}
        assert c.post("/dashboard/api/exchange", json=body, headers=auth).status_code == 200
    for project in (p, q):
        result = c.get("/dashboard/api/state", params={"project_id":project})
        assert result.status_code == 200 and result.json()["project"]["project_id"] == project
    assert c.get("/dashboard/api/state", params={"project_id":str(uuid4())}).status_code == 401
    assert c.get("/dashboard/api/state").status_code == 401


def dashboard_decision(setup, action, decision_type="APPROVAL"):
    c, auth, project, _ = setup
    link = c.post("/dashboard/api/launch", json={"project_id": project}).json()["url"]
    ticket = urlsplit(link).fragment.removeprefix("ticket=")
    assert c.post("/dashboard/api/exchange", json={"ticket": ticket}, headers=auth).status_code == 200
    response = c.post("/api/v1/decisions", headers=auth, json={
        "project_id": project, "decision_type": decision_type, "requested_action": action,
    })
    assert response.status_code == 201
    decision = response.json()["decision_id"]
    return f"/dashboard/api/decisions/{decision}/approve", decision


def test_dashboard_approval_requires_the_reviewed_action(setup):
    c, auth, _, _ = setup
    action = {"capability": "read", "params": {"scope": "approved"}}
    route, decision = dashboard_decision(setup, action)
    assert c.post(route, headers=auth, json={}).status_code == 422
    stale = {"capability": "read", "params": {"scope": "old"}}
    assert c.post(route, headers=auth, json={"requested_action": stale}).status_code == 409
    assert Store().list("grants", "decision_id", decision) == []
    assert c.post(route, headers=auth, json={"requested_action": action}).status_code == 200
    assert len(Store().list("grants", "decision_id", decision)) == 1


def test_approval_conflict_rolls_back_grant_and_node_change(setup, monkeypatch):
    c, auth, project, _ = setup
    node = str(uuid4())
    Store().insert("responsibility_nodes", {
        "node_id": node, "project_id": project, "status": "ACTIVE", "accountable_owner": "original",
    })
    action = {"node_id": node, "new_owner": "replacement"}
    route, decision = dashboard_decision(setup, action, "REASSIGN")
    put = Store.put

    def lose_compare_and_set(self, table, record, *args, **kwargs):
        if table == "decisions" and record.get("status") == "APPROVED":
            raise DomainError("forced decision conflict")
        return put(self, table, record, *args, **kwargs)

    monkeypatch.setattr(Store, "put", lose_compare_and_set)
    assert c.post(route, headers=auth, json={"requested_action": action}).status_code == 409
    db = Store()
    assert db.list("grants", "decision_id", decision) == []
    assert db.get("responsibility_nodes", node)["accountable_owner"] == "original"
    assert db.get("decisions", decision)["status"] == "PENDING"


def test_dashboard_scale_down_cannot_cancel_another_project_node(setup):
    c, auth, _, foreign = setup
    node = str(uuid4())
    Store().insert("responsibility_nodes", {"node_id": node, "project_id": foreign, "status": "ACTIVE"})
    action = {"node_id": node}
    route, decision = dashboard_decision(setup, action, "SCALE_DOWN")
    assert c.post(route, headers=auth, json={"requested_action": action}).status_code in (404, 422)
    db = Store()
    assert db.get("responsibility_nodes", node)["status"] == "ACTIVE"
    assert db.list("grants", "decision_id", decision) == []


@pytest.mark.parametrize("other", ["approve", "reject"])
def test_concurrent_dashboard_decisions_commit_once(setup, other):
    c, auth, project, _ = setup
    action = {"capability": "read"}
    route, decision = dashboard_decision(setup, action)
    start = Barrier(2, timeout=10)

    def submit(operation):
        start.wait()
        body = {"requested_action": action} if operation == "approve" else {}
        return c.post(route.removesuffix("approve") + operation, headers=auth, json=body).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, ["approve", other])) == [200, 409]
    db = Store()
    resolved = db.get("decisions", decision)
    approved = resolved["status"] == "APPROVED"
    assert len(db.list("grants", "decision_id", decision)) == int(approved)
    events = [r["event_type"] for r in db.events(project)["items"]
              if r["event_type"] in {"DECISION_APPROVED", "DECISION_REJECTED"}]
    assert events == ["DECISION_APPROVED" if approved else "DECISION_REJECTED"]

def test_dashboard_projects_scoped_task_attempts_and_reviewed_progress(setup):
    c, auth, project, foreign = setup
    db = Store()
    node, first, waiting, blocked, other = (str(uuid4()) for _ in range(5))
    db.insert("responsibility_nodes", {"node_id": node, "project_id": project,
                                      "title": "Verification", "accountable_owner": node})
    db.insert("responsibility_contracts", {"node_id": node, "acceptance_criteria": ["Traceable test result"]})
    for task_id, pid, title, status, dependencies in (
        (first, project, "Prepare evidence", "DONE", []),
        (waiting, project, "Review downstream", "READY", [first, blocked, other]),
        (blocked, project, "Check approval", "BLOCKED", []),
        (other, foreign, "Foreign task", "READY", []),
    ):
        db.insert("tasks", Task(project_id=pid, task_id=task_id, node_id=node,
                                title=title, description="Internal task description",
                                status=status, dependencies=dependencies))

    artifact_id, evidence_id, earlier_id, attempt_id, review_id, paused_id, suspension_id = (
        str(uuid4()) for _ in range(7)
    )
    for task_id, aid, status, review, suspension, artifacts, evidence in (
        (first, earlier_id, "FAILED", None, None, [], []),
        (first, attempt_id, "SUBMITTED", review_id, None, [artifact_id], [evidence_id]),
        (blocked, paused_id, "SUSPENDED", None, suspension_id, [], []),
    ):
        db.insert("attempts", {**Attempt(task_id=task_id, attempt_id=aid, provider="host",
                                         model="fixture", session_id="private-session-record").model_dump(mode="json"),
                               "status": status, "review_id": review, "suspension_id": suspension,
                               "artifact_ids": artifacts, "evidence_ids": evidence})
    db.update("tasks", first, {"attempt_ids": [earlier_id, attempt_id]})
    db.update("tasks", blocked, {"attempt_ids": [paused_id]})
    db.insert("artifacts", {"artifact_id": artifact_id, "attempt_id": attempt_id,
                            "project_id": project, "name": "Review record", "sha256": "0" * 64})
    db.insert("evidence", {"evidence_id": evidence_id, "task_id": first,
                           "attempt_id": attempt_id, "artifact_id": artifact_id})
    db.insert("reviews", {"review_id": review_id, "attempt_id": attempt_id, "status": "AI_REVIEWED",
                          "reviewer_type": "HOST_INDEPENDENT", "conclusion": "PASSED",
                          "reviewer_id": "private-reviewer-record"})
    db.insert("suspensions", {"suspension_id": suspension_id, "attempt_id": paused_id,
                              "resume_status": "PENDING", "reason_type": "PERMISSION_REQUIRED"})

    link = c.post("/dashboard/api/launch", json={"project_id": project}).json()["url"]
    ticket = urlsplit(link).fragment.removeprefix("ticket=")
    assert c.post("/dashboard/api/exchange", json={"ticket": ticket}, headers=auth).status_code == 200
    state_path = "/dashboard/api/state"
    state = c.get(state_path).json()
    assert state["progress"] == {"accepted": 1, "total": 3, "percent": 33}
    assert [task["task_id"] for task in state["tasks"]] == [first, waiting, blocked]
    assert state["tasks"][0] == {
        "task_id": first, "title": "Prepare evidence", "status": "DONE", "owner": "Verification",
        "dependencies": [], "wait_reason": None, "accepted": True,
        "acceptance_criteria": ["Traceable test result"],
        "created_at": db.get("tasks", first)["created_at"],
        "attempts": [
            {"attempt_id": earlier_id, "status": "FAILED", "review_status": "PENDING",
             "review_id": None, "reviewer_type": None, "approved": False,
             "created_at": db.get("attempts", earlier_id)["created_at"],
             "evidence_ids": [], "artifact_ids": []},
            {"attempt_id": attempt_id, "status": "SUBMITTED", "review_status": "AI_REVIEWED",
             "review_id": review_id, "reviewer_type": "HOST_INDEPENDENT", "approved": True,
             "created_at": db.get("attempts", attempt_id)["created_at"],
             "evidence_ids": [evidence_id], "artifact_ids": [artifact_id]},
        ],
    }
    assert state["tasks"][1]["dependencies"] == [first, blocked]
    assert state["tasks"][1]["wait_reason"] == "DEPENDENCY_PENDING"
    assert state["tasks"][2]["wait_reason"] == "PERMISSION_REQUIRED"
    assert other not in str(state) and "private-session-record" not in str(state)
    assert "private-reviewer-record" not in str(state)

    db.update("reviews", review_id, {"conclusion": "UNVERIFIED"})
    rechecked = c.get(state_path).json()
    assert rechecked["progress"] == {"accepted": 0, "total": 3, "percent": 0}
    assert rechecked["tasks"][0]["accepted"] is False
    assert rechecked["tasks"][0]["attempts"][-1]["approved"] is False

    db.update("reviews", review_id, {"conclusion": "PASSED"})
    db.update("tasks", first, {"attempt_ids": [attempt_id, earlier_id]})
    db.update("attempts", earlier_id, {"review_id": review_id})
    reordered = c.get(state_path).json()
    assert reordered["progress"]["accepted"] == 0
    assert reordered["tasks"][0]["attempts"][0]["approved"] is True
    assert reordered["tasks"][0]["attempts"][-1]["review_id"] is None


def test_dashboard_event_links_only_existing_project_entities(setup):
    _, _, project, foreign = setup
    db = Store()
    local_task, remote_task, local_attempt, remote_attempt = (str(uuid4()) for _ in range(4))
    for pid, task_id, attempt_id in (
        (project, local_task, local_attempt), (foreign, remote_task, remote_attempt),
    ):
        db.insert("tasks", {"task_id": task_id, "project_id": pid})
        db.insert("attempts", {"attempt_id": attempt_id, "task_id": task_id})
    for payload in (
        {"attempt_id": local_attempt, "raw_details": "private event note"},
        {"task_id": local_task},
        {"task_id": remote_task, "attempt_id": remote_attempt},
        {"task_id": local_task, "attempt_id": remote_attempt},
        {"task_id": "invalid identifier"},
    ):
        db.event(project, "ATTEMPT_COMPLETED", payload, str(uuid4()))
    rows = db.events(project)["items"]
    assert [cloud_dashboard.dashboard_event_view(db, row) for row in rows] == [
        {**cloud_dashboard.event_view(rows[0]), "task_id": local_task, "attempt_id": local_attempt},
        {**cloud_dashboard.event_view(rows[1]), "task_id": local_task},
        *[cloud_dashboard.event_view(row) for row in rows[2:]],
    ]
