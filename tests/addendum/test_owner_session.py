"""No live credentials or host state. Test the workbench's own communication boundary."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from services.control_plane import local_workbench, windows_consent
from services.control_plane.main import create_app
from services.control_plane.windows_consent import _confirm as confirm_adapter
from tests.addendum.test_native_renewal import bound, checkpoint
from tests.addendum.test_reviewed_dispatch import BUILD
from tests.addendum.test_role_workbench import pilot, run, team

ORIGIN = "http://127.0.0.1:7100"


def tab():
    return {"Origin": ORIGIN, "X-Workbench-Window": str(uuid4()),
            "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}


def install(root, instance, native=None):
    dist = root / "console"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, native.build if native else BUILD, instance, native=native)
    return TestClient(app, base_url=ORIGIN)


def test_new_native_confirmation_serves_only_this_window_and_never_renews_on_replay(
        checkpoint, tmp_path, monkeypatch):
    db, _, channel = checkpoint
    client = install(tmp_path, channel.instance, channel)
    project = "/api/v1/workbench/projects/" + channel.pid
    current, other = tab(), tab()
    body = dict(action="resume_unlimited", digest=channel.view(db)["digest"])
    prompts = []
    monkeypatch.setattr(windows_consent, "_confirm", confirm_adapter)
    monkeypatch.setattr(windows_consent, "available", lambda *a, **k: True)
    monkeypatch.setattr(windows_consent, "pinned", lambda *a: True)
    monkeypatch.setattr(windows_consent, "windows_interactive_file_owner", lambda *a: True)
    monkeypatch.setattr(windows_consent, "request", lambda sha, title, details: prompts.append(details))
    assert client.post(project + "/native", json=body, headers=current).status_code == 200
    view = client.get(project, headers=current).json()
    assert view["unlocked"] and view["unlocked_until"]
    assert len(prompts) == 1 and "沟通" in prompts[0] and "不批准实施" in prompts[0]
    assert not client.get(project, headers=other).json()["unlocked"]
    assert client.post(project + "/native", json=body, headers=other).status_code == 200
    assert not client.get(project, headers=other).json()["unlocked"] and len(prompts) == 1
    assert client.get(project, headers=current).json()["unlocked_until"] == view["unlocked_until"]
    assert not db.get("planning_cases", channel.pid)["engineering"].get("receipt")
    channel.client.account_failure = "ACCOUNT_CHANGED"
    assert not client.get(project, headers=current).json()["unlocked"]
    channel.client.account_failure = None
    assert not client.get(project, headers=current).json()["unlocked"]


def test_open_messages_do_not_cross_rounds_or_authorize_a_vote(team, monkeypatch, tmp_path):
    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    current = tab()
    client = install(tmp_path, p.instance)
    run(p, "developer", "ask", key="question", target="OWNER", text="private decision")
    prompts = []
    monkeypatch.setattr(windows_consent, "unlock", lambda *a: prompts.append(True))
    assert client.post(project + "/unlock", headers=current).status_code == 200
    assert "private decision" in client.get(project, headers=current).text
    assert client.post(project + "/unlock", headers=current).status_code == 200
    assert len(prompts) == 1
    before = p.db.get("planning_cases", p.pid)
    assert client.post(project + "/messages", headers=current, json={"action": "approve"}).status_code == 422
    assert p.db.get("planning_cases", p.pid) == before
    with p.db.transaction():
        p.db.update("planning_cases", p.pid, {"authorization": "new-round"})
    response = client.get(project, headers=current)
    assert response.status_code == 200 and not response.json()["unlocked"]
    assert "private decision" not in response.text
    body = dict(action="ask", target=p.ids["developer"], text="stale", key="stale")
    assert client.post(project + "/messages", headers=current, json=body).status_code == 403
    assert len(prompts) == 1


def test_cancel_or_changed_round_during_identity_recovery_never_opens_messages(team, monkeypatch, tmp_path):
    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    current = tab()
    client = install(tmp_path, p.instance)
    before = p.db.get("planning_cases", p.pid)

    def cancel(*args):
        raise HTTPException(422, "declined")

    monkeypatch.setattr(windows_consent, "unlock", cancel)
    assert client.post(project + "/unlock", headers=current).status_code == 422
    assert not client.get(project, headers=current).json()["unlocked"]
    assert p.db.get("planning_cases", p.pid) == before

    def change(*args):
        p.db.update("planning_cases", p.pid, {"authorization": "changed"})

    monkeypatch.setattr(windows_consent, "unlock", change)
    assert client.post(project + "/unlock", headers=current).status_code == 403
    assert not client.get(project, headers=current).json()["unlocked"]


def test_owner_direct_reply_is_atomic_idempotent_and_does_not_close_for_sender(team, monkeypatch, tmp_path):
    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    current, other = tab(), tab()
    client = install(tmp_path, p.instance)
    q = run(p, "developer", "ask", key="alpha", target="OWNER", text="private decision")
    ref = dict(message_id=q["id"], task_id=p.first)
    monkeypatch.setattr(windows_consent, "unlock", lambda *a: None)
    assert client.post(project + "/unlock", headers=current).status_code == 200

    def send(headers=current, text="use the original", action="answer"):
        return client.post(project + "/messages", json=dict(action=action, text=text, **ref), headers=headers)

    before = p.db.get("planning_cases", p.pid)
    assert send(other).status_code == 403
    assert send(text="   ").status_code == 422
    assert p.db.get("planning_cases", p.pid) == before
    sent = send()
    assert sent.status_code == 200
    saved = sent.json()
    assert saved["status"] == "ANSWERED" and saved["ack_at"] <= saved["answer_at"]
    after = p.db.get("planning_cases", p.pid)
    assert after["version"] == before["version"] + 2
    assert after["authorization"] == before["authorization"]
    assert after["engineering"]["receipt"] == before["engineering"]["receipt"]
    assert send().json() == saved
    assert send(text="replace").status_code == 409
    assert send(action="close", text="").status_code == 403
    assert p.db.get("planning_cases", p.pid) == after
    assert run(p, "developer", "close", message_id=q["id"])["status"] == "CLOSED"


def test_foreign_metadata_and_window_end_cannot_recover_or_reopen(team, monkeypatch, tmp_path):
    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    current, other = tab(), tab()
    client = install(tmp_path, p.instance)
    prompts = []
    monkeypatch.setattr(windows_consent, "unlock", lambda *a: prompts.append(True))
    for patch in ({"Origin": "http://localhost:7100"}, {"Sec-Fetch-Site": "same-site"},
                  {"Sec-Fetch-Mode": "no-cors"}, {"X-Workbench-Window": "forged"}):
        assert client.post(project + "/unlock", headers=current | patch).status_code == 403
    assert not prompts
    for headers in (current, other):
        assert client.post(project + "/unlock", headers=headers).status_code == 200
    assert client.post(project + "/lock", headers=current).status_code == 200
    assert not client.get(project, headers=current).json()["unlocked"]
    assert client.get(project, headers=other).json()["unlocked"]
    assert len(prompts) == 2


def test_verified_decision_binds_to_one_project_and_replay_cannot_restore(pilot, monkeypatch, tmp_path):
    from services.control_plane.planning import engineering
    from tests.addendum.test_reviewed_dispatch import reviewed, verified

    p = pilot
    reviewed(p)
    project = "/api/v1/workbench/projects/" + p.pid
    current = tab()
    client = install(tmp_path, p.instance)
    shown = client.get(project, headers=current).json()["approval"]
    body = {"action": "approve", "digest": shown["digest"]}
    prompts = []
    verified(monkeypatch, lambda *args: prompts.append(True))
    assert client.post(project + "/owner", headers=current, json=body).status_code == 200
    assert client.get(project, headers=current).json()["communication"] == "VERIFIED"
    other = engineering.register(p.db, key="other", goal="Unrelated project")["project_id"]
    assert not client.get(project.replace(p.pid, other), headers=current).json()["unlocked"]
    assert client.post(project + "/lock", headers=current).status_code == 200
    assert client.post(project + "/owner", headers=current, json=body).status_code == 200
    response = client.get(project, headers=current).json()
    assert response["communication"] == "RECOVERY_REQUIRED" and not response["unlocked"]
    assert len(prompts) == 1


def test_new_window_or_rejected_role_change_never_inherits_a_confirmation(checkpoint, tmp_path, monkeypatch):
    db, _, channel = checkpoint
    client = install(tmp_path, channel.instance, channel)
    project = "/api/v1/workbench/projects/" + channel.pid
    current = tab()
    command = dict(action="resume_unlimited", digest=channel.view(db)["digest"])
    before = db.get("planning_cases", channel.pid)
    monkeypatch.setattr(windows_consent, "_confirm", confirm_adapter)
    monkeypatch.setattr(windows_consent, "available", lambda *a, **k: True)
    monkeypatch.setattr(windows_consent, "pinned", lambda *a: True)
    monkeypatch.setattr(windows_consent, "windows_interactive_file_owner", lambda *a: True)
    prompts = []

    def interrupt(*args):
        prompts.append(True)
        monkeypatch.setattr(channel.client, "confirmed", lambda: False)

    monkeypatch.setattr(windows_consent, "request", interrupt)
    invalid = current | {"Sec-Fetch-Site": "same-site"}
    assert client.post(project + "/native", headers=invalid, json=command).status_code == 403
    assert not prompts
    assert client.post(project + "/native", headers=current, json=command).status_code == 403
    assert len(prompts) == 1
    assert not client.get(project, headers=current).json()["unlocked"]
    assert db.get("planning_cases", channel.pid) == before


def test_claimed_identity_or_action_in_recovery_body_is_rejected_before_prompt(team, monkeypatch, tmp_path):
    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    current = tab()
    client = install(tmp_path, p.instance)
    prompts = []
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: prompts.append(True))
    for forged in ({"verified": True}, {"actor": "OWNER"}, {"action": "approve"}, {"access": "all"}):
        assert client.post(project + "/unlock", headers=current, json=forged).status_code == 422
    assert not prompts and not client.get(project, headers=current).json()["unlocked"]


def test_ending_window_during_a_pending_prompt_prevents_late_grant(team, monkeypatch, tmp_path):
    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    current = tab()
    client = install(tmp_path, p.instance)

    def finish(*args):
        assert client.post(project + "/lock", headers=current).status_code == 200

    monkeypatch.setattr(windows_consent, "unlock", finish)
    assert client.post(project + "/unlock", headers=current).status_code == 403
    assert not client.get(project, headers=current).json()["unlocked"]


def test_failed_answer_persistence_rolls_back_ack_and_its_event(team, monkeypatch, tmp_path):
    from services.control_plane import workbench_roles

    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    current = tab()
    client = install(tmp_path, p.instance)
    q = run(p, "developer", "ask", key="pending", target="OWNER", text="Unresolved")
    monkeypatch.setattr(windows_consent, "unlock", lambda *a: None)
    assert client.post(project + "/unlock", headers=current).status_code == 200
    before = p.db.get("planning_cases", p.pid)
    cursor = p.db.events(p.pid)["latest_cursor"]
    persist = workbench_roles.persist
    operations = []

    def interrupt(*args, **kwargs):
        operations.append(kwargs["operation"])
        if kwargs["operation"] == "answer":
            raise HTTPException(409, "interrupted answer")
        return persist(*args, **kwargs)

    monkeypatch.setattr(workbench_roles, "persist", interrupt)
    body = dict(message_id=q["id"], task_id=p.first, action="answer", text="Draft")
    assert client.post(project + "/messages", headers=current, json=body).status_code == 409
    assert operations == ["ack", "answer"]
    assert p.db.get("planning_cases", p.pid) == before
    assert p.db.events(p.pid)["latest_cursor"] == cursor


def test_applied_increment_invalidates_prior_window_and_only_the_verifying_window_reopens(team, monkeypatch, tmp_path):
    from tests.addendum.test_reviewed_dispatch import revision, view

    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    old, new = tab(), tab()
    client = install(tmp_path, p.instance)
    assert revision(p, "narrow", write=["site/home"])[1] == "ACTIVE"
    assert revision(p, "wide", write=["site/home", "feedback"])[1] == "CHANGE_APPROVAL"
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: None)
    assert client.post(project + "/unlock", headers=old).status_code == 200
    assert client.get(project, headers=old).json()["unlocked"]
    body = {"action": "approve", "digest": view(p)["digest"]}
    assert client.post(project + "/owner", headers=new, json=body).status_code == 200
    assert client.get(project, headers=new).json()["unlocked"]
    assert not client.get(project, headers=old).json()["unlocked"]
    msg = dict(action="ask", target=p.ids["developer"], key="changed", text="wrong authority")
    assert client.post(project + "/messages", headers=old, json=msg).status_code == 403
    assert client.post(project + "/owner", headers=old, json=body).status_code == 200
    assert not client.get(project, headers=old).json()["unlocked"]
    assert revision(p, "again", write=["site/home"])[1] == "ACTIVE"
    assert not client.get(project, headers=new).json()["unlocked"]


@pytest.mark.parametrize("event", ["changed", "ended", "revoked"])
def test_owner_board_authority_is_checked_after_assembly(team, monkeypatch, tmp_path, event):
    from services.control_plane import workbench_roles

    p = team
    project = "/api/v1/workbench/projects/" + p.pid
    current = tab()
    client = install(tmp_path, p.instance)
    run(p, "developer", "ask", key="race", target="OWNER", text="secret question body")
    monkeypatch.setattr(windows_consent, "unlock", lambda *a: None)
    assert client.post(project + "/unlock", headers=current).status_code == 200
    assert "secret question body" in client.get(project, headers=current).text
    original = workbench_roles.board
    changes = []

    def change_during_read(*args, **kwargs):
        board = original(*args, **kwargs)
        if not changes:
            changes.append(True)
            if event == "ended":
                assert client.post(project + "/lock", headers=current).status_code == 200
            else:
                value = {"authorization": "new round"} if event == "changed" else {"revoked": True}
                p.db.update("planning_cases", p.pid, value)
        return board

    monkeypatch.setattr(workbench_roles, "board", change_during_read)
    response = client.get(project, headers=current)
    assert changes and "secret question body" not in response.text
    assert not response.json()["unlocked"] and not response.json()["unlocked_until"]
    assert response.json()["communication"] != "VERIFIED"


@pytest.mark.parametrize("action", ["unlock", "messages"])
def test_offline_planning_connection_invalidates_session_before_refresh(checkpoint, tmp_path, monkeypatch, action):
    db, _, channel = checkpoint
    client = install(tmp_path, channel.instance, channel)
    project = "/api/v1/workbench/projects/" + channel.pid
    current = tab()
    prompts = []
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: prompts.append(True))
    request = dict(action="resume_unlimited", digest=channel.view(db)["digest"])
    assert client.post(project + "/native", headers=current, json=request).status_code == 200
    assert client.get(project, headers=current).json()["unlocked"]
    before = db.get("planning_cases", channel.pid)
    with monkeypatch.context() as pause:
        pause.setattr(channel.client, "live", lambda: False)
        body = {} if action == "unlock" else dict(action="ask", key="paused", target=channel.actors[1], text="Pause")
        assert client.post(project + "/" + action, headers=current, json=body).status_code == 403
    assert not prompts and not client.get(project, headers=current).json()["unlocked"]
    assert db.get("planning_cases", channel.pid) == before


def test_offline_planning_team_allows_view_but_no_new_question(bound, tmp_path, monkeypatch):
    db, channel = bound
    client = install(tmp_path, channel.instance)
    project = "/api/v1/workbench/projects/" + channel.pid
    current = tab()
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: None)
    assert client.post(project + "/unlock", headers=current).status_code == 200
    view = client.get(project, headers=current).json()
    assert view["native"]["status"] == "DISCONNECTED" and view["unlocked"] and view["stage"] != "ACTIVE"
    before = db.get("planning_cases", channel.pid)
    cursor = db.events(channel.pid)["latest_cursor"]
    body = dict(action="ask", target=channel.actors[1], key="offline", text="Planning question")
    assert client.post(project + "/messages", headers=current, json=body).status_code == 403
    assert db.get("planning_cases", channel.pid) == before
    assert db.events(channel.pid)["latest_cursor"] == cursor


def test_original_non_iteration_team_cannot_receive_an_owner_response_while_offline(pilot, tmp_path, monkeypatch):
    from threading import Lock
    from tests.addendum.test_native_execution import active, take

    p = active(pilot, monkeypatch)
    assert take(p, "developer", dict(action="claim", start=True))["phase"] == "RUNNING"
    asked = take(p, "developer", dict(action="ask", target="机主", text="Please confirm the sample"))
    msg = asked["result"]["question"]
    before = p.db.get("planning_cases", p.pid)
    cursor = p.db.events(p.pid)["latest_cursor"]
    assert "iteration" not in before["engineering"] and before["stage"] == "ACTIVE"
    client = install(tmp_path, p.instance)
    current = tab()
    project = "/api/v1/workbench/projects/" + p.pid
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: None)
    assert client.post(project + "/unlock", headers=current).status_code == 200
    view = client.get(project, headers=current).json()
    assert view["native"]["status"] == "DISCONNECTED" and view["board"]["messages"][0]["id"] == msg
    body = dict(action="answer", message_id=msg, task_id=p.first, text="Use the approved sample")
    assert client.post(project + "/messages", headers=current, json=body).status_code == 403
    assert p.db.get("planning_cases", p.pid) == before
    assert p.db.events(p.pid)["latest_cursor"] == cursor
    p.team.guard = Lock()
    online = install(tmp_path / "connected", p.instance, p.team)
    assert online.post(project + "/unlock", headers=current).status_code == 200
    assert online.post(project + "/messages", headers=current, json=body).status_code == 200
    assert p.db.get("planning_cases", p.pid)["engineering"]["messages"][msg]["status"] == "ANSWERED"


def test_new_roster_cannot_receive_owner_questions_before_succession(checkpoint, tmp_path, monkeypatch):
    db, old, pending = checkpoint
    client = install(tmp_path, pending.instance, pending)
    project = "/api/v1/workbench/projects/" + pending.pid
    current = tab()
    monkeypatch.setattr(windows_consent, "unlock", lambda *args: None)
    assert client.post(project + "/unlock", headers=current).status_code == 200
    assert client.get(project, headers=current).json()["native"]["status"] == "RESUME_READY"
    before = db.get("planning_cases", pending.pid)
    cursor = db.events(pending.pid)["latest_cursor"]
    for channel in (old, pending):
        body = dict(action="ask", target=channel.actors[1], key="pending", text="Continue?")
        assert client.post(project + "/messages", headers=current, json=body).status_code == 403
    assert db.get("planning_cases", pending.pid) == before and db.events(pending.pid)["latest_cursor"] == cursor
