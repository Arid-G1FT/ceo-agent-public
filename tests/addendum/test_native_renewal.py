"""In-memory transport fixtures only. Never send a prompt or contact a provider."""
from copy import copy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest

from services.control_plane import local_workbench, native_team, windows_consent
from services.control_plane.codex_session import Reply
from services.control_plane.native_planning import command
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.test_native_planning import bound


def complete(team, answer):
    request = command(team, {"op": "next"})
    result = command(team, {"op": "reply", "ticket": request["ticket"], "answer": answer})
    assert result["accepted"]
    return request


def plan(people, unlimited=False):
    nodes = []
    for name, profile, parent in [("root", "router", None), ("m", "project_manager", "root"),
                                  ("w", "workflow_worker", "m")]:
        nodes.append(dict(key=name, profile=profile, parent=parent, title=name, mission="local", reason="scope",
                          budget={"requests": None, "tokens": None} if unlimited else {"requests": 2, "tokens": 1000},
                          permissions=["text", "files"]))
    tasks = [dict(key="m", node="m", title="plan", description="instructions", charter={"tools": ["text"]}),
             dict(key="w", node="w", title="site", description="implement", dependencies=["m"],
                  charter=dict(harness="codex", tools=["text", "files"], write=["site"],
                      require=["native_files", "native_tools", "native_network"]))]
    assignments = {k: dict(receiver=v, directions=[], handoff="instructions", continuing=False)
                   for k, v in zip(("m", "w"), people[1:3])}
    return dict(plan={"nodes": nodes, "tasks": tasks}, assignments=assignments, decisions={},
                expected_gain="ok", experiment="test", risks=["scope"], ask="verify", evidence=["brief"])


@pytest.fixture
def checkpoint(bound, lab, monkeypatch):
    db, old = bound
    complete(old, dict(summary="scope", mechanisms=["read"], rationale="goal", evidence=["brief"], risks=["test"]))
    complete(old, dict(reason="SKIP", question="none", rationale="enough", evidence=["brief"], invites=[]))
    complete(old, plan(old.actors))
    team = copy(old)
    team.build = "c" * 40
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", team.build)
    team.launch_ref = "different-launch"
    team.desktop = SimpleNamespace(sha="d" * 64, account_status=lambda: "CACHED_CHATGPT")
    team.actors = [old.actors[0]]
    team.client = SimpleNamespace(confirmed=lambda: True, live=lambda: True, threads={}, preflight_turn=lambda _: None)
    for name in ("new-m", "new-w", "new-r"):
        sid = str(uuid4()) if name == "new-w" else "session-" + name
        person = lab.cap(name, identity=dict(harness="codex", agent_id=name, provider_session_id=sid))
        team.actors.append(person["capability_id"])
        team.client.threads[sid] = person["declaration"]["model"]
    from services.control_plane.native_renewal import checkpoint as verify_checkpoint
    verify_checkpoint(db, team, db.get("planning_cases", team.pid))
    return db, old, team


def renew(db, team):
    view = team.view(db)
    assert view["status"] == "RESUME_READY" and view["previous_limit"]["max_call_tokens"] == 500
    action = native_team.Command(action="resume_unlimited", digest=view["digest"])
    return team.act(db, action, None)


def test_reconnect_still_requires_an_explicit_budget_decision(checkpoint, monkeypatch):
    db, old, team = checkpoint
    team.client = None
    team.actors = []
    view = team.view(db)
    assert view["status"] == "SIGN_IN" and view["resuming"] and view["launch_ref"] == team.launch_ref
    calls = []
    monkeypatch.setattr(native_team, "Thread", lambda **kw: SimpleNamespace(start=lambda: calls.append(kw)))
    team.act(db, native_team.Command(action="connect", digest=view["digest"]), None,
             window=("127.0.0.1:7100", team.pid, str(uuid4())))
    assert calls and db.get("planning_cases", team.pid)["stage"] == "REVIEW_PLAN"
    with pytest.raises(HTTPException):
        command(team, {"op": "next"})


def test_owner_renewal_preserves_originals_and_usage_requires_fresh_review(checkpoint, monkeypatch):
    from services.control_plane import workbench_roles as roles
    db, old, team = checkpoint
    ask = roles.Message(action="ask", key="before", target=old.actors[1], text="question for previous manager")
    prior = roles.message(db, old.pid, roles.OWNER, ask)
    before = db.get("planning_cases", team.pid)
    originals = db.list("planning_records")
    prompts = []
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: prompts.append(args[-1]))
    receipt = renew(db, team)
    assert "不设上限" in prompts[0] and "不批准实施" in prompts[0]
    assert "1 条" in prompts[0] and "不会转交" in prompts[0]
    action = native_team.Command(action="resume_unlimited", digest=receipt["digest"])
    assert team.act(db, action, None) == receipt and len(prompts) == 1
    current = db.get("planning_cases", team.pid)
    assert current["budget"] == before["budget"] and current["calls"] == before["calls"]
    assert current["stage"] == "PROPOSE" and "proposal" not in current
    assert current["engineering"]["previous_planning"][-1]["succession"] == before["engineering"]["succession"]
    assert current["spec"]["lead"] == before["spec"]["lead"] and current["authorization"] != before["authorization"]
    assert db.list("planning_records") == originals and not db.list("tasks")
    assert prior == roles.message(db, old.pid, roles.OWNER, ask)
    owner = roles.board(db, team.pid, roles.OWNER)
    assert not owner["messages"] and owner["archived_messages"][0]["id"] == prior["id"]
    assert owner["archived_messages"][0]["status"] == "RECORDED"
    assert not roles.board(db, team.pid, team.actors[1])["archived_messages"]
    with pytest.raises(HTTPException):
        roles.message(db, team.pid, team.actors[1], roles.Message(action="ack", message_id=prior["id"]))
    with pytest.raises(HTTPException):
        command(old, {"op": "next"})
    request = complete(team, plan(team.actors, unlimited=True))
    assert request["context"]["execution_budget"] == {"requests": None, "tokens": None}
    def review(thread, packet):
        assert thread == "session-new-r" and packet["context"]["proposal"] != before["proposal"]
        assert packet["context"]["budget"]["tokens"] is None
        reply = dict(proposal=packet["context"]["proposal"], verdict="ACCEPT", originals_verified=True,
                     boundary_verified=True, budget_verified=True, evidence=["brief"], reason="ok")
        return Reply("review", reply, ImportedUsage(ref="codex:review", status="OBSERVED", input_tokens=25000,
                     output_tokens=30, source_ref=f"codex:{thread}:review"))
    team.client.turn = review
    assert command(team, {"op": "next"})["stage"] == "AWAITING_APPROVAL"
    result = db.get("planning_cases", team.pid)
    assert not result["revoked"] and result["budget"]["tokens"] == 25030 and not db.list("tasks")
    assert "receipt" not in result["engineering"]
    from services.control_plane import workbench_owner, planning
    from services.control_plane.codex_session import isolation_report, thread_request
    from tests.addendum.test_desktop_controls import observed
    from tests.addendum.test_native_execution import take
    from tests.addendum.test_reviewed_dispatch import verified
    worker = planning.participant(db, team.actors[2])
    sid = worker["identity"]["provider_session_id"]
    start = dict(observed(sid), model=worker["model"])
    team.client.controls = {sid: isolation_report(start, thread_request("empty", worker["model"]), team.desktop.sha)}
    shown = workbench_owner.preview(db, team.pid, team.build, team.instance, native=team)
    assert not shown["blocked"] and shown["budget"] == {"requests": None, "tokens": None}
    verified(monkeypatch, lambda *a: prompts.append(a))
    approval = workbench_owner.Action(action="approve", digest=shown["digest"])
    workbench_owner.decide(db, team.pid, team.build, team.instance, approval, native=team)
    assert len(prompts) == 2 and len(db.list("tasks")) == 2
    p = SimpleNamespace(db=db, pid=team.pid, team=team, called=[], ids={"pm": team.actors[1]})
    turn = take(p, "pm", {"action": "claim"}, used=8500)
    assert turn["status"] == "APPLIED" and turn["charged"] == 8501 and p.called[0]["tokens_left"] is None
    assert take(p, "pm", {"action": "start"}, used=9000)["phase"] == "RUNNING"
    assert command(team, {"op": "board"})["execution"]["charged"] == 17502


def test_finite_grant_cannot_be_changed_from_a_model_reply_or_unbound_flag(checkpoint):
    from services.control_plane import planning
    db, old, team = checkpoint
    current = db.get("planning_cases", team.pid)
    assert not planning.uncapped(current)
    with pytest.raises(ValueError):
        native_team.Command(action="succeed", digest="0" * 64, metering="UNCAPPED")
    current["engineering"]["succession"]["metering"] = "UNCAPPED"
    with pytest.raises(HTTPException):
        planning.uncapped(current)


@pytest.mark.parametrize("change", ["wrong_root", "pending", "revoked", "changed_scope", "expired",
                                     "record", "stale", "lost", "cancel", "subject", "reused", "old_budget",
                                     "cash", "duplicate", "empty", "previous_digest"])
def test_renewal_cannot_skip_a_guard(checkpoint, monkeypatch, change):
    db, old, team = checkpoint
    before = db.get("planning_cases", team.pid)
    view = team.view(db)
    assert view["status"] == "RESUME_READY"
    if change == "wrong_root":
        team.root = "different"
    elif change == "subject":
        team.pid = "different"
    elif change == "reused":
        team.actors[1] = old.actors[1]
    elif change == "record":
        item = db.get("planning_records", before["baseline"])
        item["answer"]["summary"] = "altered"
        read = db.get
        monkeypatch.setattr(db, "get", lambda table, key: item if table == "planning_records"
                            and key == before["baseline"] else read(table, key))
    elif change == "lost":
        team.client.confirmed = lambda: False
    elif change == "cancel":
        def cancel(*args):
            raise HTTPException(403, "cancelled")
        monkeypatch.setattr(windows_consent, "_confirm", cancel)
    elif change == "stale":
        def alter(*args):
            db.put("planning_cases", before, expected_version=before["version"])
        monkeypatch.setattr(windows_consent, "_confirm", alter)
    else:
        if change == "pending":
            before["pending"] = "unsettled"
        if change == "revoked":
            before["revoked"] = True
        if change == "changed_scope":
            before["engineering"]["scope"] += " extra"
        if change == "expired":
            before["spec"]["expires_at"] = "2000-01-01T00:00:00Z"
        if change == "old_budget":
            before["spec"]["budget"]["tokens"] += 1
        if change == "cash":
            before["calls"][0]["usage"]["cash_micros"] = 1
        if change == "duplicate":
            before["calls"][1]["usage"]["ref"] = before["calls"][0]["usage"]["ref"]
        if change == "empty":
            before["calls"] = []
        if change == "previous_digest":
            before["engineering"]["succession"]["digest"] = "0" * 64
        db.put("planning_cases", before, expected_version=before["version"])
        assert team.view(db)["status"] == "BLOCKED"
    with pytest.raises(HTTPException):
        team.act(db, native_team.Command(action="resume_unlimited", digest=view["digest"]), None)
    assert db.get("planning_cases", old.pid)["authorization"] == before["authorization"]
    assert not db.list("tasks")


def test_renewal_does_not_retire_messages_between_unchanged_people(checkpoint):
    from services.control_plane import workbench_roles as roles
    db, old, team = checkpoint
    question = roles.Message(action="ask", key="coordinator", target=old.actors[0], text="for the same lead")
    before = roles.message(db, old.pid, roles.OWNER, question)
    renew(db, team)
    board = command(team, {"op": "board"})
    assert not board["archived_messages"] and board["messages"] == [before]
    ack = {"action": "ack", "message_id": before["id"]}
    assert command(team, {"op": "message", "answer": ack})["status"] == "DELIVERED"


def test_archived_question_is_visible_only_in_unlocked_owner_window(checkpoint, tmp_path):
    from fastapi.testclient import TestClient
    from services.control_plane import workbench_roles as roles
    from services.control_plane.main import create_app
    db, old, team = checkpoint
    question = roles.Message(action="ask", key="expert", target=old.actors[1], text="previous recipient")
    roles.message(db, old.pid, roles.OWNER, question)
    renew(db, team)
    dist = tmp_path / "release"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, team.build, team.instance, native=team)
    origin = "http://127.0.0.1:7100"
    project = "/api/v1/workbench/projects/" + team.pid
    client = TestClient(app, base_url=origin)
    headers = {"Origin": origin, "X-Workbench-Window": str(uuid4())}
    assert "previous recipient" not in client.get(project, headers=headers).text
    assert client.post(project + "/unlock", headers=headers).status_code == 200
    archive = client.get(project, headers=headers).json()["board"]["archived_messages"]
    assert archive[0]["text"] == question.text and archive[0]["to_role"] == "负责人"
    assert "previous recipient" not in client.get(project, headers={"X-Workbench-Window": str(uuid4())}).text
