"""Two generations in one synthetic project, entirely isolated from the production database."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest
from pydantic import ValidationError

from services.control_plane import planning, system_ops
from services.control_plane.codex_session import isolation_report, thread_request
from services.control_plane.native_planning import command
from tests.addendum.test_desktop_controls import observed
from tests.addendum.test_native_execution import board, finish_manager, ready, state, submit, take
from tests.addendum.test_reviewed_dispatch import pilot


def request():
    return {"op": "iteration", "answer": {
        "id": "second", "scope": "Develop a teaching feature without modifying the accepted site",
        "sources": ["site/index.html"],
        "branches": [dict(key=k, title=k.title(), brief="Design and deliver " + k, minimum=2, maximum=3)
                     for k in ("cards", "web", "storage")]}}


def change_team(p):
    def connect(db, count, workers):
        assert db.path == p.db.path
        actors = [p.ids["lead"]]
        controls, threads = {}, {}
        for i in range(count + workers + 1):
            name = f"seat-{i}"
            sid = str(uuid4())
            identity = dict(harness="codex", agent_id=name, provider_session_id=sid)
            p.ids[name] = p.lab.cap(name, identity=identity)["capability_id"]
            actors.append(p.ids[name])
            model = planning.participant(p.db, actors[-1])["model"]
            report = observed(sid)
            report["model"] = model
            controls[sid] = isolation_report(report, thread_request("empty", model), p.team.desktop.sha)
            threads[sid] = model
        p.team.actors = actors
        p.team.client = SimpleNamespace(threads=threads, controls=controls, confirmed=lambda: True,
                                        preflight_turn=lambda sid: None)
    p.team.connect_iteration = connect
    p.team.launch_ref = "new-launch"


@pytest.fixture
def finished(ready):
    p = ready
    finish_manager(p)
    take(p, "worker", {"action": "claim", "start": True})
    take(p, "worker", {"action": "files", "write": [{"path": "site/index.html", "content": "<p>First</p>"}]})
    take(p, "worker", submit("first"))
    take(p, "judge", {"action": "review", "conclusion": "PASSED", "reason": "verified"})
    assert board(p)["project_status"] == "COMPLETED"
    change_team(p)
    return p


def test_same_number_preserves_original_and_replays_without_new_grant(finished, monkeypatch):
    p = finished
    previous = state(p)
    tasks = p.db.list("tasks")
    from services.control_plane import windows_consent
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: pytest.fail("not an approval"))
    created = command(p.team, request())
    assert command(p.team, request()) == created
    case = state(p)
    assert case["prior_rounds"][-1]["original"] == previous
    assert case["project_id"] == p.pid and case["stage"] == "BASELINE"
    assert p.db.list("tasks") == tasks and not case["bindings"] and not case.get("activation")
    assert "receipt" not in case["engineering"] and "approval" not in case and not case["calls"]
    assert len(case["spec"]["experts"]) == 3 and len(case["spec"]["executors"]) == 12
    assert len(board(p)["roles"]) == 15
    assert command(p.team, {"op":"next"})["kind"] == "BASELINE"
    with p.db.connect() as conn:
        rows = system_ops.snapshot_records(conn)
        system_ops.verify_references(rows)
        rows["planning_cases"][p.pid]["prior_rounds"][0]["original"]["calls"].clear()
        with pytest.raises(HTTPException):
            system_ops.verify_references(rows)
    changed = request()
    changed["answer"]["scope"] = "overwrite"
    with pytest.raises(HTTPException):
        command(p.team, changed)


@pytest.mark.parametrize("problem", ["wrong_root", "source", "path", "duplicate", "capacity", "revoked"])
def test_new_round_does_not_reset_boundaries(finished, problem):
    p, req = finished, request()
    if problem == "wrong_root":
        p.team.root = "not-current"
    if problem == "source":
        req["answer"]["sources"] = ["site/other.txt"]
    if problem == "path":
        req["answer"]["id"] = "../escape"
    if problem == "duplicate":
        req["answer"]["branches"][1]["key"] = "cards"
    if problem == "capacity":
        req["answer"]["branches"][0]["minimum"] = 4
    if problem == "revoked":
        p.db.update("planning_cases", p.pid, {"revoked": True})
    before = deepcopy(state(p))
    with pytest.raises((HTTPException, ValidationError)):
        command(p.team, req)
    assert state(p) == before and p.db.get("projects", p.pid)["status"] == "COMPLETED"


def test_project_old_directory_refused_before_seating_anyone(finished, tmp_path):
    p = finished
    target = tmp_path / "workspaces" / p.pid / "rounds/second"
    target.mkdir(parents=True)
    (target / "old.txt").write_text("do not inherit")
    before = state(p)
    p.team.connect_iteration = lambda *a: pytest.fail("must stop before opening seats")
    with pytest.raises(HTTPException):
        command(p.team, request())
    assert state(p) == before


@pytest.mark.parametrize("title", ["...", "Ｃards", "C. a.r d_s"])
def test_duplicate_design_roles_stop_before_archiving(finished, title):
    p = finished
    req = request()
    req["answer"]["branches"][1]["title"] = title
    p.team.connect_iteration = lambda *a: pytest.fail("cannot archive a round with indistinguishable roles")
    with pytest.raises((HTTPException, ValidationError)):
        command(p.team, req)
    assert p.db.get("projects", p.pid)["status"] == "COMPLETED" and not state(p).get("prior_rounds")


def test_completed_round_can_only_sign_in_after_the_original_coordinator_requests_an_iteration(finished, monkeypatch):
    from services.control_plane import native_team, windows_consent

    p = finished
    before = state(p)
    profile = ["NOT_SIGNED_IN"]
    team = native_team.Controller(SimpleNamespace(sha="e"*64, account_status=lambda: profile[0]),
                                  p.pid, p.team.build, p.instance, p.team.root)
    assert not team.view(p.db)["can_connect"]
    with pytest.raises(HTTPException):
        command(team, request())
    view = team.view(p.db)
    assert view["can_connect"] and view["iteration_login"] and not team.client
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: pytest.fail("login requested Windows Hello"))
    login = SimpleNamespace(window="one-time", attempt="attempt", complete=lambda: None, close=lambda: None,
                            target=lambda handle: "official-test-target")
    monkeypatch.setattr(native_team, "BrowserLogin", lambda d: login)
    monkeypatch.setattr(native_team, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    win = ("127.0.0.1:7100", p.pid, str(uuid4()))
    result = team.act(p.db, native_team.Command(action="connect", digest=view["digest"]), None, window=win)
    assert result["status"] == "SIGN_IN_BROWSER" and result["open"] == "one-time"
    with pytest.raises(HTTPException):
        team.login_target(p.db, "one-time", ("other", p.pid, str(uuid4())))
    assert team.login_target(p.db, "one-time", win) == "official-test-target"
    profile[0] = "CACHED_CHATGPT"
    # The CLI has updated the profile, but closing its temporary callback can take seconds.
    from threading import Event, Thread
    closing, release = Event(), Event()
    seen = []
    monkeypatch.setattr(team, "_open", lambda *a: seen.append("old roster"))
    monkeypatch.setattr(team, "_create_seats", lambda *a: seen.append("new roster"))
    login.close = lambda: (closing.set(), release.wait(10))
    waiter = Thread(target=team._wait, args=(p.db, login), daemon=True)
    waiter.start()
    try:
        assert closing.wait(5)
        with pytest.raises(HTTPException) as blocked:
            team.connect_iteration(p.db, 3, 9)
        assert blocked.value.status_code == 403
    finally:
        release.set()
        waiter.join(5)
    assert not waiter.is_alive() and not seen
    assert team.view(p.db)["status"] == "PROFILE_READY"
    assert not team.client and not team.actors and state(p) == before
    assert p.db.get("projects", p.pid)["status"] == "COMPLETED"
    team.connect_iteration(p.db, 3, 9)
    assert seen == ["new roster"]
    p.db.update("planning_cases", p.pid, {"revoked": True})
    assert not team.view(p.db)["can_connect"]


@pytest.mark.parametrize("failure", ["SIGN_IN_REQUIRED", "ACCOUNT_CHANGED", "CONNECTION_UNAVAILABLE"])
def test_iteration_checks_account_even_when_cached_cli_status_disagrees(finished, monkeypatch, failure):
    from services.control_plane import native_team
    from services.control_plane.codex_account import AccountCheckFailure
    p = finished
    before = state(p)
    team = native_team.Controller(SimpleNamespace(sha="e"*64, account_status=lambda: "CACHED_CHATGPT"),
                                  p.pid, p.team.build, p.instance, p.team.root)

    def denied():
        raise AccountCheckFailure(failure)

    team.broker = SimpleNamespace(open=denied)
    with pytest.raises(AccountCheckFailure) as failed:
        command(team, request())
    assert failed.value.reason == failure
    view = team.view(p.db)
    assert state(p) == before and not team.actors and not team.client
    assert view["account"]["failure"] == failure
    if failure != "SIGN_IN_REQUIRED":
        assert not view["can_connect"] and not view.get("iteration_login")
        return
    assert view["iteration_login"] and view["can_connect"]
    monkeypatch.setattr(native_team, "BrowserLogin", lambda _: SimpleNamespace(window="one-time", attempt="attempt"))
    monkeypatch.setattr(native_team, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    win = ("127.0.0.1:7100", p.pid, str(uuid4()))
    result = team.act(p.db, native_team.Command(action="connect", digest=view["digest"]), None, window=win)
    assert result["status"] == "SIGN_IN_BROWSER" and result["open"] == "one-time"
    assert state(p) == before and not team.actors and not team.client
