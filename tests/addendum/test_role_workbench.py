"""Ordinary HTTP identity fields cannot exercise a live engineering role."""
import json
import pytest
from fastapi import HTTPException

from tests.addendum.test_reviewed_dispatch import approve, pilot, reviewed, verified, view


@pytest.fixture
def team(pilot, monkeypatch):
    p = pilot
    reviewed(p)
    verified(monkeypatch, lambda *args: None)
    approve(p, view(p))
    orders = p.db.get("planning_cases", p.pid)["activation"]["tasks"]
    p.first, p.last = [task["task_id"] for task in orders]
    p.claims = {}
    return p


def run(p, who, action, task=None, **payload):
    from services.control_plane import workbench_roles as roles
    task = task or p.first
    if action in ("start", "heartbeat", "read", "write", "submit", "inspect", "review"):
        payload.setdefault("attempt_id", p.claims[task])
    result = roles.dispatch(p.pid, p.ids.get(who, who), action, {"task_id": task, **payload})
    if action == "claim":
        p.claims[task] = result["attempt_id"]
    return result


def board(p):
    from services.control_plane import workbench_roles as roles
    return roles.board(p.db, p.pid, roles.OWNER)


def send_result(p, key="result", who="developer", task=None):
    return run(p, who, "submit", task, key=key, summary="Ready", artifacts=[
        {"name": "record.md", "content": "offline evidence", "statement": "verified"}])


def review(p, task=None, verdict="PASSED"):
    report = run(p, "judge", "inspect", task)
    assert report["artifacts"][0]["content"] == "offline evidence"
    return run(p, "judge", "review", task, key="review", conclusion=verdict,
               reason="Reviewed original", digest=report["digest"])


def test_public_claim_cannot_pick_an_engineering_actor(team):
    p = team
    p.lab.claim(p.first, p.people["developer"], status=403)
    assert not p.db.list("host_work_orders")


def test_real_host_path_distinguishes_dispatch_claim_start_review_and_delivery(team):
    p = team
    assert [i["phase"] for i in board(p)["orders"]] == ["DISPATCHED", "DEPENDENCY"]
    with pytest.raises(HTTPException):
        run(p, "lead", "claim", key="fake")
    with pytest.raises(HTTPException):
        run(p, "worker", "claim", p.last, key="early")
    order = run(p, "developer", "claim", key="manager")
    assert run(p, "developer", "claim", key="manager") == order
    assert board(p)["orders"][0]["phase"] == "CLAIMED"
    assert "lease_id" not in json.dumps([order, board(p)]) and "fencing_token" not in json.dumps([order, board(p)])
    run(p, "developer", "start")
    assert board(p)["orders"][0]["phase"] == "RUNNING"
    result = send_result(p)
    assert board(p)["orders"][0]["phase"] == "SUBMITTED"
    with pytest.raises(HTTPException):
        run(p, "developer", "inspect")
    p.lab.post("/attempts/" + result["attempt_id"] + "/review", {
        "identity": p.people["judge"]["declaration"]["identity"], "trace_id": "stolen", "conclusion": "PASSED",
        "idempotency_key": "old", "evidence_refs": result["evidence_ids"]}, 403)
    assert review(p)["conclusion"] == "PASSED"
    assert [i["phase"] for i in board(p)["orders"]] == ["DONE", "DISPATCHED"]
    worker = run(p, "worker", "claim", p.last, key="second")
    assert worker["attempt_id"] != order["attempt_id"]
    run(p, "worker", "start", p.last)
    assert run(p, "worker", "write", p.last, path="site/local.txt", content="test")
    with pytest.raises(HTTPException):
        run(p, "worker", "write", p.last, path="outside/local.txt", content="denied")
    send_result(p, who="worker", task=p.last)
    assert review(p, p.last)["conclusion"] == "PASSED"
    assert board(p)["project_status"] == "COMPLETED"


def test_inbox_recipient_ack_answer_and_sender_closure(team):
    p = team
    run(p, "developer", "claim", key="a")
    run(p, "developer", "start")
    args = dict(target=p.ids["lead"], text="Which version?", key="question1")
    msg = run(p, "developer", "ask", **args)
    assert msg == run(p, "developer", "ask", **args)
    assert msg["status"] == "RECORDED"
    reference = {"message_id": msg["id"]}
    with pytest.raises(HTTPException):
        run(p, "worker", "ack", **reference)
    with pytest.raises(HTTPException):
        run(p, "lead", "answer", text="No receipt", **reference)
    assert run(p, "lead", "ack", **reference)["status"] == "DELIVERED"
    assert run(p, "lead", "answer", text="First", **reference)["status"] == "ANSWERED"
    with pytest.raises(HTTPException):
        run(p, "lead", "close", **reference)
    with pytest.raises(HTTPException):
        send_result(p)
    assert run(p, "developer", "close", **reference)["status"] == "CLOSED"
    assert send_result(p)
    assert len(board(p)["messages"]) == 1
    with pytest.raises(HTTPException):
        run(p, "developer", "ask", **dict(args, text="reused"))
    with pytest.raises(HTTPException):
        run(p, "design", "ask", target="OWNER", text="not assigned", key="attempt")


def test_return_order_keeps_original_and_requires_rework(team):
    p = team
    run(p, "developer", "claim", key="a")
    run(p, "developer", "start")
    first = send_result(p)
    with pytest.raises(HTTPException):
        run(p, "worker", "return_order", text="revise", key="bad", attempt_id=first["attempt_id"])
    receipt = run(p, "OWNER", "return_order", text="revise", key="owner", attempt_id=first["attempt_id"])
    assert receipt["status"] == "REWORK_REQUESTED"
    with pytest.raises(HTTPException):
        review(p)
    assert review(p, verdict="CHANGES_REQUESTED")["conclusion"] == "UNVERIFIED"
    assert board(p)["orders"][0]["phase"] == "RETURNED"
    second = run(p, "developer", "claim", key="second")
    assert second["attempt_id"] != first["attempt_id"]
    assert p.db.get("attempts", first["attempt_id"])["review_id"]
    assert board(p)["orders"][1]["phase"] == "DEPENDENCY"

def test_owner_window_is_scoped_and_cannot_claim_or_replay_to_unlock(team, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from services.control_plane import local_workbench, windows_consent
    from services.control_plane.main import create_app
    from tests.addendum.test_reviewed_dispatch import BUILD
    p = team
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, BUILD, p.instance)
    client = TestClient(app, base_url="http://127.0.0.1:7100")
    path = "/api/v1/workbench/projects/" + p.pid
    headers = {"Origin": "http://127.0.0.1:7100", "X-Workbench-Window": "c64be94a-355b-49c1-9ea4-79f214df6b1d"}
    tick = [10.0]
    monkeypatch.setattr(local_workbench, "monotonic", lambda: tick[0])
    queued = {"action": "request_claim", "task_id": p.first, "key": "invite"}
    response = client.get(path, headers=headers).json()
    assert response["board"]["orders"][0]["phase"] == "DISPATCHED" and not response["unlocked"]
    replay = client.post(path + "/owner", json={"action": "approve", "digest": response["receipt"]["digest"]},
                         headers=headers)
    assert replay.status_code == 200
    assert client.post(path + "/messages", json=queued, headers=headers).status_code == 403
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: None)
    assert client.post(path + "/unlock", json={}, headers=headers).status_code == 200
    expires = client.get(path, headers=headers).json()["unlocked_until"]
    assert client.post(path + "/messages", json=queued, headers=headers).json()["status"] == "CLAIM_REQUESTED"
    assert not p.db.list("host_work_orders")
    assert client.post(path + "/messages", json=dict(queued, action="claim"), headers=headers).status_code == 422
    assert client.post(path + "/messages", json=dict(queued, actor=p.ids["developer"]), headers=headers).status_code == 422
    run(p, "developer", "ask", key="ask", text="private question", target="OWNER")
    assert "private question" in client.get(path, headers=headers).text
    assert "private question" not in client.get(path).text
    other = dict(headers, **{"X-Workbench-Window": "fed6bd14-f1d3-42f6-b0db-b0b09bc09d18"})
    assert client.post(path + "/messages", json=queued, headers=other).status_code == 403
    alias = TestClient(app, base_url="http://localhost:7100")
    assert not alias.get(path, headers={**headers, "Origin": "http://localhost:7100"}).json()["unlocked"]
    tick[0] += 1799
    assert client.get(path, headers=headers).json()["unlocked_until"] == expires
    assert client.post(path + "/messages", json=queued, headers=headers).status_code == 200
    assert client.post(path + "/owner", json={"action": "approve", "digest": response["receipt"]["digest"]},
                       headers=headers).status_code == 200
    from services.control_plane import workbench_owner
    connected = workbench_owner.require_connected

    def expire_during_check(*args):
        connected(*args)
        tick[0] += 1

    before = p.db.get("planning_cases", p.pid)
    monkeypatch.setattr(workbench_owner, "require_connected", expire_during_check)
    assert client.post(path + "/messages", json=queued, headers=headers).status_code == 403
    assert p.db.get("planning_cases", p.pid) == before
    assert not client.get(path, headers=headers).json()["unlocked"]
    assert client.post(path + "/messages", json=queued, headers=headers).status_code == 403


def test_current_approval_can_be_revoked_only_after_explicit_owner_verification(team, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from services.control_plane import local_workbench, windows_consent
    from services.control_plane.main import create_app
    from tests.addendum.test_reviewed_dispatch import BUILD

    p = team
    before = p.db.get("planning_cases", p.pid)
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, BUILD, p.instance)
    client = TestClient(app, base_url="http://127.0.0.1:7100")
    path = "/api/v1/workbench/projects/" + p.pid
    headers = {"Origin": "http://127.0.0.1:7100", "X-Workbench-Window": "c64be94a-355b-49c1-9ea4-79f214df6b1d"}
    info = client.get(path).json()["implementation"]
    assert info["scope"] == before["engineering"]["receipt"]["scope"]
    assert info["expires_at"] == before["spec"]["expires_at"] and info["status"] == "ACTIVE"
    request = {"digest": info["revoke_digest"], "reason": "Stop current implementation"}
    prompts = []

    def refused(*args):
        prompts.append(args)
        raise HTTPException(422, "Owner cancelled")

    monkeypatch.setattr(windows_consent, "_confirm", refused)
    assert client.post(path + "/revoke", headers=headers, json={**request, "digest": "0" * 64}).status_code == 409
    assert not prompts
    assert client.post(path + "/revoke", headers=headers, json=request).status_code == 422
    assert not p.db.get("planning_cases", p.pid)["revoked"]
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: prompts.append(args))
    revoked = client.post(path + "/revoke", headers=headers, json=request)
    assert revoked.status_code == 200 and revoked.json()["revoked"]
    saved = p.db.get("planning_cases", p.pid)
    assert saved["bindings"] == before["bindings"] and saved["engineering"]["receipt"] == before["engineering"]["receipt"]
    assert len(prompts) == 2 and client.get(path).json()["implementation"]["status"] == "REVOKED"
    assert client.post(path + "/revoke", headers=headers, json=request).json() == revoked.json()
    assert len(prompts) == 2
    with pytest.raises(HTTPException):
        run(p, "developer", "claim", key="after-revocation")
    assert not p.db.list("attempts")


def test_completed_project_cannot_be_revoked_after_owner_prompt_begins(team, monkeypatch):
    from services.control_plane import windows_consent, workbench_owner
    from tests.addendum.test_reviewed_dispatch import BUILD

    p = team
    state = p.db.get("planning_cases", p.pid)
    shown = workbench_owner.implementation(p.db, state, BUILD, p.instance)
    request = workbench_owner.Revocation(digest=shown["revoke_digest"], reason="Stop local work")

    def completed(*args):
        p.db.update("projects", p.pid, {"status": "COMPLETED"})

    monkeypatch.setattr(windows_consent, "_confirm", completed)
    with pytest.raises(HTTPException, match="authorization changed"):
        workbench_owner.revoke(p.db, p.pid, BUILD, p.instance, request, None)
    assert p.db.get("planning_cases", p.pid) == state
    assert "revoke_digest" not in workbench_owner.implementation(p.db, state, BUILD, p.instance)

def test_recipient_can_ack_cross_level_question_without_access_to_the_task(team):
    p = team
    q = run(p, "developer", "ask", key="cross", target=p.ids["worker"], text="Which format?")
    assert run(p, "worker", "ack", message_id=q["id"])["status"] == "DELIVERED"
    assert run(p, "worker", "answer", message_id=q["id"], text="html")["status"] == "ANSWERED"
    assert run(p, "developer", "close", message_id=q["id"])["status"] == "CLOSED"
    with pytest.raises(HTTPException):
        run(p, "worker", "claim", key="other")


def test_delayed_commands_cannot_follow_a_new_lease(team):
    from services.control_plane import workbench_roles as roles
    p = team
    old = run(p, "developer", "claim", key="first")
    run(p, "developer", "start", attempt_id=old["attempt_id"])
    send_result(p)
    review(p, verdict="CHANGES_REQUESTED")
    new = run(p, "developer", "claim", key="second")
    run(p, "developer", "start", attempt_id=new["attempt_id"])
    for values in ({}, {"attempt_id": old["attempt_id"]}):
        for action in ["start", "heartbeat", "read", "write", "submit"]:
            with pytest.raises(HTTPException, match="attempt"):
                roles.dispatch(p.pid, p.ids["developer"], action, {"task_id": p.first, "key":"retry", **values})
    assert p.db.get("attempts", new["attempt_id"])["status"] == "RUNNING"


def test_completed_with_open_project_question_can_finish_the_conversation(team):
    from services.control_plane import workbench_roles as roles
    p = team
    question = roles.dispatch(p.pid, "OWNER", "ask", {"target":p.ids["lead"], "text":"Is every order done?", "key":"q"})
    for actor, task in (("developer", p.first), ("worker", p.last)):
        run(p, actor, "claim", task, key="claim")
        run(p, actor, "start", task)
        send_result(p, who=actor, task=task)
        review(p, task)
    assert board(p)["project_status"] == "COMPLETED"
    ref = {"message_id":question["id"]}
    roles.dispatch(p.pid, p.ids["lead"], "ack", ref)
    roles.dispatch(p.pid, p.ids["lead"], "answer", {**ref, "text":"All done"})
    assert roles.dispatch(p.pid, "OWNER", "close", ref)["status"] == "CLOSED"
    with pytest.raises(HTTPException):
        roles.dispatch(p.pid, "OWNER", "ask", {"target":p.ids["lead"], "text":"New", "key":"q2"})

def test_reminder_privacy_and_unclaimed_cancellation(team):
    from services.control_plane import workbench_roles as roles
    p = team
    run(p, "OWNER", "request_claim", key="remind", text="Only for manager")
    assert roles.board(p.db, p.pid, p.ids["worker"])["requests"] == []
    assert roles.board(p.db, p.pid, p.ids["developer"])["requests"]
    p.db.update("tasks", p.first, {"status": "CANCELLED"})
    assert board(p)["orders"][0]["phase"] == "CANCELLED"
    with pytest.raises(HTTPException):
        run(p, "OWNER", "request_claim", key="later")


def test_artifact_list_keeps_independent_outcome_after_retry(team):
    p = team
    run(p, "developer", "claim", key="original")
    run(p, "developer", "start")
    original = send_result(p)["artifact_ids"][0]
    review(p)

    def revision(key, verdict):
        run(p, "worker", "claim", p.last, key=key)
        run(p, "worker", "start", p.last)
        result = run(p, "worker", "submit", p.last, key=key, summary="Same predecessor",
                     artifacts=[{"name": "record.md", "content": key, "statement": "checked", "supersedes": original}])
        report = run(p, "judge", "inspect", p.last)
        run(p, "judge", "review", p.last, key=key, conclusion=verdict, reason="Compared with original",
            digest=report["digest"])
        return result["artifact_ids"][0]

    failed = revision("missing index", "CHANGES_REQUESTED")
    current = revision("with index", "PASSED")
    response = p.lab.client.get(f"/api/v1/projects/{p.pid}/artifacts")
    assert response.status_code == 200
    files = {item["artifact_id"]: item for item in response.json()}
    assert files[failed]["supersedes"] == files[current]["supersedes"] == original
    assert files[failed]["review_status"] == files[current]["review_status"] == "AI_REVIEWED"
    assert files[failed].get("review_conclusion") == "UNVERIFIED"
    assert files[current].get("review_conclusion") == "PASSED"
