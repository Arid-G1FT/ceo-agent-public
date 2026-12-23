"""Private transport and operator boundary tests. No sign-in or provider calls."""
from uuid import uuid4

from fastapi import HTTPException
import pytest

from services.control_plane import local_workbench, planning, windows_consent
from services.control_plane.planning import engineering
from services.control_plane.planning.contracts import Brief
from tests.addendum.test_engineering_intake import registered

BUILD = "b" * 40


def started():
    return {"thread": {"id": str(uuid4()), "ephemeral": True}, "model": "sol", "modelProvider": "openai",
            "approvalPolicy": "never", "sandbox": {"type": "readOnly", "networkAccess": False},
            "isolatedDynamicTools": True, "instructionSources": []}


@pytest.mark.parametrize("change", [
    {"modelProvider": "external"}, {"model": "fallback"}, {"approvalPolicy": "on-request"},
    {"sandbox": {"type": "readOnly", "networkAccess": True}}, {"sandbox": {"type": "dangerFullAccess"}},
    {"instructionSources": ["other"]}, {"isolatedDynamicTools": False}, {"thread": {"id": "missing"}},
])
def test_missing_isolation_refuses_seat(change):
    from services.control_plane.codex_session import verified_thread
    response = started()
    assert verified_thread(response, "sol") == response["thread"]["id"]
    with pytest.raises(HTTPException):
        verified_thread({**response, **change}, "sol")


def test_runtime_env_does_not_inherit_account_or_parent_settings(tmp_path, monkeypatch):
    from services.control_plane.codex_session import child_env, thread_request
    monkeypatch.setenv("CODEX_THREAD_ID", "another")
    monkeypatch.setenv("UNRELATED_VARIABLE", "unrelated")
    env = child_env(tmp_path)
    assert not {"CODEX_THREAD_ID", "OPENAI_API_KEY", "UNRELATED_VARIABLE"} & env.keys()
    assert env["CODEX_HOME"] == str(tmp_path)
    req = thread_request(tmp_path, "sol")
    assert req["dynamicTools"] == req["environments"] == []
    assert req["isolatedDynamicTools"] and req["ephemeral"]
    assert not req["allowProviderModelFallback"] and not req["useSearchMcp"]


def test_status_and_app_server_use_private_temp_without_changing_parent(tmp_path, monkeypatch):
    import hashlib
    import os
    from types import SimpleNamespace
    from services.control_plane import codex_session
    binary = tmp_path / "codex.exe"
    binary.write_bytes(b"test file, never executed")
    desktop = codex_session.Desktop(binary, hashlib.sha256(binary.read_bytes()).hexdigest(), tmp_path)
    keys = ("TMP", "TEMP", "TMPDIR")
    for key in keys:
        monkeypatch.setenv(key, "unusable-parent-temp")
    calls = []
    def capture(args, *, env, cwd, **kwargs):
        calls.append((args[1:], env, cwd))
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(codex_session.subprocess, "run", capture)
    monkeypatch.setattr(codex_session.subprocess, "Popen", capture)
    assert not desktop.signed_in()
    desktop.process("app-server", "--listen", "stdio://", channel=True)
    assert [args for args, _, _ in calls] == [["login", "status"], ["app-server", "--listen", "stdio://"]]
    for _, env, cwd in calls:
        assert {env.get(key) for key in keys} == {str(tmp_path / "temp")}
        assert (tmp_path / "temp").is_dir() and cwd == tmp_path / "empty"
        assert not list(cwd.iterdir()) and env["CODEX_HOME"] == str(tmp_path / "profile")
    assert all(os.environ[key] == "unusable-parent-temp" for key in keys)


def test_non_directory_temporary_path_prevents_launch(tmp_path):
    import hashlib
    from services.control_plane import codex_session
    binary = tmp_path / "codex.exe"
    binary.write_bytes(b"not an executable")
    (tmp_path / "temp").write_bytes(b"existing")
    desktop = codex_session.Desktop(binary, hashlib.sha256(binary.read_bytes()).hexdigest(), tmp_path)
    with pytest.raises(HTTPException) as blocked:
        desktop.check()
    assert blocked.value.status_code == 403 and (tmp_path / "temp").read_bytes() == b"existing"


@pytest.fixture
def registration(tmp_path, lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    source, pid, spec, adopt = registered(tmp_path, lab)
    from services.control_plane.store import Store
    db = Store(tmp_path / "destination.db")
    adopt(db, source.path, pid)
    instance = local_workbench.identify(db)
    engineering.revise(db, pid, 1, "Only the original local scope")
    actors = []
    for role in ("coordinator", "supervisor", "implementer", "independent"):
        cap = lab.cap(role)
        db.insert("host_capabilities", cap)
        actors.append(cap["capability_id"])
    return db, pid, instance, spec, actors


def test_owner_only_succession_is_not_an_implementation_approval(registration, monkeypatch):
    from services.control_plane import native_team
    db, pid, instance, spec, actors = registration
    original = db.get("projects", pid)
    altered = {**spec, "lead": actors[0], "executors": actors[1:3], "reviewer": actors[-1]}
    with pytest.raises(HTTPException):
        engineering.begin(db, pid, actors[0], 2, altered)
    shown = native_team.handover(db, pid, BUILD, instance, actors)
    assert shown["previous_root"] and shown["version"] == 2
    assert shown["new_root"] == actors[0]
    assert not db.list("tasks") and not db.get("planning_cases", pid)["authorization"]
    prompts = []
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: prompts.append(args))
    with pytest.raises(HTTPException):
        native_team.accept(db, pid, BUILD, instance, actors, "c" * 64, None, connected=lambda: True)
    assert not prompts
    receipt = native_team.accept(db, pid, BUILD, instance, actors, shown["digest"], None, connected=lambda: True)
    assert receipt["digest"] == shown["digest"] and len(prompts) == 1
    assert native_team.accept(db, pid, BUILD, instance, actors, shown["digest"], None, connected=lambda: True) == receipt
    assert len(prompts) == 1 and db.get("projects", pid) == original
    state = db.get("planning_cases", pid)
    expected = Brief.model_validate(altered).model_dump(mode="json", exclude_none=True)
    assert state["stage"] == "BASELINE" and state["spec"] == expected
    assert "dot" not in state["engineering"] and state["engineering"]["succession"] == receipt
    assert planning.root_request(state, {"kind": "TRIAGE"}) is None
    assert not db.list("tasks") and not db.list("grants") and not db.list("planning_records")
    assert len(db.list("host_capabilities")) == 8


def test_canceled_stale_or_reused_identity_cannot_succeed(registration, monkeypatch):
    from services.control_plane import native_team
    db, pid, instance, spec, actors = registration
    for team in (actors[:-1], actors[:3] + [actors[0]], [spec["lead"], *actors[1:]]):
        with pytest.raises(HTTPException):
            native_team.handover(db, pid, BUILD, instance, team)
    shown = native_team.handover(db, pid, BUILD, instance, actors)
    def canceled(*args):
        raise HTTPException(403, "not verified")
    monkeypatch.setattr(windows_consent, "_confirm", canceled)
    with pytest.raises(HTTPException):
        native_team.accept(db, pid, BUILD, instance, actors, shown["digest"], None, connected=lambda: True)
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: engineering.revise(db, pid, 2, "New scope"))
    with pytest.raises(HTTPException):
        native_team.accept(db, pid, BUILD, instance, actors, shown["digest"], None, connected=lambda: True)
    assert not db.get("planning_cases", pid)["authorization"] and not db.list("tasks")


def test_no_action_or_host_assertion_from_client():
    from services.control_plane.native_team import Command
    with pytest.raises(ValueError):
        Command(action="native", digest="1" * 64, actor="OWNER", verified=True)
    with pytest.raises(ValueError):
        Command(action="connect", digest="1" * 64, executable="untrusted")


@pytest.mark.parametrize("status, reason", [("OTHER_AUTH", "OTHER_AUTH"), ("UNAVAILABLE", "STATUS_UNAVAILABLE")])
def test_account_status_errors_never_open_a_login_window(registration, monkeypatch, status, reason):
    from types import SimpleNamespace
    from services.control_plane import native_team

    db, pid, instance, _, _ = registration
    desktop = SimpleNamespace(sha="f" * 64, account_status=lambda: status)
    team = native_team.Controller(desktop, pid, BUILD, instance, str(uuid4()))
    prompted = []
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: prompted.append(True))
    shown = team.view(db)
    assert shown["account"] == {"source": "INDEPENDENT_PROFILE", "host_reuse": "HOST_LOGIN_UNSUPPORTED",
                                "status": "UNCHECKED", "failure": None}
    result = team.act(db, native_team.Command(action="connect", digest=shown["digest"]), None,
                      window=("127.0.0.1:7100", pid, str(uuid4())))
    assert result["status"] == "SIGN_IN_FAILED" and result["account"] == team.view(db)["account"]
    assert result["account"]["status"] == status and result["account"]["failure"] == reason
    assert not prompted and not team.login and not team.client


def test_managed_connect_waits_for_a_read_but_never_queues_two_commands(registration, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    from types import SimpleNamespace
    from services.control_plane import native_team

    db, pid, instance, _, _ = registration
    checked = []
    desktop = SimpleNamespace(sha="f" * 64, account_status=lambda: checked.append(1) or "UNAVAILABLE")
    team = native_team.Controller(desktop, pid, BUILD, instance, str(uuid4()))
    team.broker = object()
    original = team.view
    command = native_team.Command(action="connect", digest=original(db)["digest"])
    window = ("127.0.0.1:7100", pid, str(uuid4()))
    reading, release, requested = Event(), Event(), Event()

    def view(store):
        if store is None:
            reading.set()
            assert release.wait(5)
            return {"status": "SIGN_IN"}
        return original(store)

    def connect():
        requested.set()
        return team.act(db, command, None, window=window)

    monkeypatch.setattr(team, "view", view)
    with ThreadPoolExecutor(2) as pool:
        poll = pool.submit(native_team.display, team, None)
        try:
            assert reading.wait(2)
            pending = pool.submit(connect)
            assert requested.wait(2)
            with pytest.raises(TimeoutError):
                pending.result(timeout=0.15)
            assert not checked
            with pytest.raises(HTTPException) as duplicate:
                team.act(db, command, None, window=window)
            assert duplicate.value.status_code == 409
            assert native_team.display(team, None)["status"] == "BUSY"
        finally:
            release.set()
        assert poll.result(timeout=2)["status"] == "SIGN_IN"
        assert pending.result(timeout=3)["account"]["failure"] == "STATUS_UNAVAILABLE"
    assert checked == [1] and not team.login and not team.client and not team.guard.locked()


def test_account_switch_stops_before_creating_native_seats(registration, monkeypatch):
    from types import SimpleNamespace
    from services.control_plane import native_team
    from services.control_plane.codex_account import AccountCheckFailure

    db, pid, instance, _, _ = registration
    desktop = SimpleNamespace(sha="f" * 64, account_status=lambda: "CACHED_CHATGPT")
    team = native_team.Controller(desktop, pid, BUILD, instance, str(uuid4()))
    calls = []

    def changed(binding):
        assert binding is team.account_binding
        calls.append("account")
        raise AccountCheckFailure("ACCOUNT_CHANGED")

    private_client = SimpleNamespace(bind_account=changed, close=lambda: calls.append("close"))
    monkeypatch.setattr(native_team, "Client", lambda desktop: private_client)
    team._wait(db, None)
    assert calls == ["account", "close"]
    shown = team.view(db)
    assert shown["status"] == "SIGN_IN_FAILED" and shown["account"]["failure"] == "ACCOUNT_CHANGED"
    assert not team.actors and not team.client and not db.list("tasks")


def test_sign_in_requires_its_local_window_without_invoking_hello(registration, monkeypatch):
    from services.control_plane import native_team
    db, pid, instance, spec, actors = registration
    calls = []
    class Unconnected:
        sha = "f" * 64
        def account_status(self):
            return "NOT_SIGNED_IN"
        def process(self, *args, **kwargs):
            calls.append((args, kwargs))
            raise OSError("No browser")
    team = native_team.Controller(Unconnected(), pid, BUILD, instance, str(uuid4()))
    shown = team.view(db)
    assert shown["status"] == "SIGN_IN" and shown["can_connect"] is True and not calls
    cmd = native_team.Command(action="connect", digest=shown["digest"])
    with pytest.raises(HTTPException):
        team.act(db, cmd, None)
    assert not calls and not db.list("tasks")
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: pytest.fail("login requested Windows Hello"))
    with pytest.raises(HTTPException):
        team.act(db, cmd, None, window=("127.0.0.1:7100", pid, str(uuid4())))
    assert calls == [(("app-server", "--listen", "stdio://"), {"channel": True})] and not db.list("tasks")
    with pytest.raises(HTTPException):
        team.act(db, native_team.Command(action="succeed", digest=shown["digest"]), None)


def test_approved_iteration_without_hello_stamp_cannot_reconnect_its_original_launch(registration):
    from services.control_plane import native_team

    db, pid, instance, _, actors = registration
    team = native_team.Controller(None, pid, BUILD, instance, str(uuid4()))
    state = db.get("planning_cases", pid)
    state["engineering"]["succession"] = {"build": BUILD, "launch_ref": team.launch_ref, "actors": actors,
                                         "roles": [], "method": "PRIVATE_ROOT_PLANNING_ONLY", "digest": "d" * 64}
    state["engineering"]["receipt"] = {"digest": "a" * 64, "verified_at": "2026-12-21T00:00:00Z"}
    state["stage"] = "ACTIVE"
    db.put("planning_cases", state, expected_version=state["version"])
    shown = team.view(db)
    assert shown["status"] == "DISCONNECTED" and shown["verified_at"] is None
    assert not shown.get("planning_only") and shown["can_connect"] is False
    with pytest.raises(HTTPException, match="refresh the native connection"):
        team.act(db, native_team.Command(action="connect", digest=shown["digest"]), None,
                 window=("127.0.0.1:7100", pid, str(uuid4())))


def test_no_implicit_browser_or_login_link_in_project_status(registration, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from services.control_plane import native_team, codex_session
    from services.control_plane.main import create_app
    db, pid, instance, _, _ = registration
    monkeypatch.setenv("CEO_AGENT_DB", str(db.path))
    monkeypatch.setattr(windows_consent, "_confirm", lambda *a: pytest.fail("login requested Windows Hello"))
    desktop = SimpleNamespace(sha="f" * 64, account_status=lambda: "NOT_SIGNED_IN", process=lambda *args: object())
    team = native_team.Controller(desktop, pid, BUILD, instance, str(uuid4()))
    monkeypatch.setattr(native_team, "Thread", lambda **kw: SimpleNamespace(start=lambda: None))
    target = "https://auth.openai.com/oauth/authorize?redirect_uri=http%3A%2F%2F127.0.0.1%3A1455%2Fauth%2Fcallback"
    calls = []
    def rpc(self, method, params):
        calls.append((method, params))
        return {"type": "chatgpt", "loginId": "unit-login", "authUrl": target}
    monkeypatch.setattr(codex_session.Client, "__init__", lambda *a: None)
    monkeypatch.setattr(codex_session.Client, "rpc", rpc)
    monkeypatch.setattr(codex_session.Client, "live", lambda _: True)
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, BUILD, instance, native=team)
    origin = "http://127.0.0.1:7100"
    client = TestClient(app, base_url=origin, follow_redirects=False)
    path = "/api/v1/workbench/projects/" + pid
    link = path + "/native/login"
    headers = {"Origin": origin, "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-origin",
               "Sec-Fetch-User": "?1"}
    assert client.get("/chat").headers["referrer-policy"] == "same-origin"
    assert client.get(path).headers["referrer-policy"] == "no-referrer"
    before = client.get(path).json()["native"]
    assert before["status"] == "SIGN_IN" and not calls
    request = {"action": "connect", "digest": before["digest"]}
    assert client.post(path + "/native", headers={"Origin": origin}, json=request).status_code == 403
    tab = str(uuid4())
    initiating = {"Origin": origin, "X-Workbench-Window": tab, "Sec-Fetch-Site": "same-origin",
                  "Sec-Fetch-Mode": "cors"}
    assert client.post(path + "/native", headers={**initiating, "Sec-Fetch-Site": "same-site"}, json=request).status_code == 403
    assert client.post(path + "/native", headers=initiating, json={**request, "digest": "0" * 64}).status_code == 409
    assert not calls
    response = client.post(path + "/native", headers=initiating, json=request)
    assert response.status_code == 200 and response.json()["status"] == "SIGN_IN_BROWSER"
    assert calls == [("account/login/start", {"type": "chatgpt"})]
    key = response.json()["open"]
    shown = client.get(path)
    assert shown.json()["native"]["status"] == "SIGN_IN_BROWSER" and key not in shown.text
    assert shown.json()["native"]["attempt"] == response.json()["attempt"] != key
    for text in (shown.text, response.text):
        assert "auth.openai.com" not in text and "unit-login" not in text
    import asyncio
    redirect = team.login_target

    def outside_event_loop(*args):
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return redirect(*args)

    monkeypatch.setattr(team, "login_target", outside_event_loop)
    body = {"open": key, "window": tab}
    assert client.get(link).status_code in (404, 405)
    assert client.post(link, data=body).status_code == 403
    assert client.post(link, data=body, headers={**headers, "Origin": "null"}).status_code == 403
    assert client.post(link, data=body, headers={**headers, "Origin": "https://elsewhere.invalid"}).status_code == 403
    assert client.post(link, data=body, headers={**headers, "Sec-Fetch-Mode": "cors"}).status_code == 403
    assert client.post(link, data=body, headers={k: v for k, v in headers.items() if k != "Sec-Fetch-User"}).status_code == 403
    assert client.post(link, data={**body, "open": str(uuid4())}, headers=headers).status_code == 403
    assert client.post(link, data={**body, "window": str(uuid4())}, headers=headers).status_code == 403
    assert client.post(link, data={**body, "target": "elsewhere"}, headers=headers).status_code == 403
    assert client.post(link.replace(pid, str(uuid4())), data=body, headers=headers).status_code == 403
    alias = TestClient(app, base_url="http://localhost:7100", follow_redirects=False)
    assert alias.post(link, data=body, headers={**headers, "Origin": "http://localhost:7100"}).status_code == 403
    deadline = team.login.deadline
    team.login.deadline = 0
    assert client.post(link, data=body, headers=headers).status_code == 403
    team.login.deadline = deadline
    opened = client.post(link, data=body, headers=headers)
    assert opened.status_code == 303 and opened.headers["location"] == target
    assert opened.headers["referrer-policy"] == "no-referrer" and opened.headers["cache-control"] == "no-store"
    assert not opened.content and not db.list("tasks") and not db.get("planning_cases", pid)["authorization"]
    assert client.post(link, data=body, headers=headers).status_code == 403
    assert len(calls) == 1


@pytest.mark.parametrize("bad", [
    None, 10, "", "http://auth.openai.com/oauth/authorize", "https://auth.openai.com.invalid/oauth/authorize",
    "https://auth.openai.com@other.invalid/oauth/authorize", "https://other.invalid@auth.openai.com/oauth/authorize",
    "https://auth.openai.com/elsewhere", "https://auth.openai.com/oauth/authorize\r\nX-Other: 1",
    "https://auth.openai.com/oauth/authorize?redirect_uri=https://elsewhere.invalid/return",
    "https://auth.openai.com/oauth/authorize?redirect_uri=http://localhost:1455/auth/callback#extra",
    "https://auth.openai.com/oauth/authorize?redirect_uri=http://localhost:1455/auth/callback&redirect_uri=foreign",
])
def test_only_pinned_official_login_with_local_callback(bad):
    from services.control_plane.codex_session import BrowserLogin
    suffix = "?redirect_uri=http://localhost:1455/auth/callback"
    value = bad + suffix if isinstance(bad, str) and "?" not in bad else bad
    assert not BrowserLogin.official(value)
    assert BrowserLogin.official("https://auth.openai.com/oauth/authorize" + suffix)


@pytest.mark.parametrize("response", [
    {"loginId": "other", "success": True}, {"loginId": "active", "success": False},
    {"loginId": "active", "success": True, "error": "private diagnostic"},
    {"success": True}, {"loginId": "active", "success": 1}, None,
])
def test_login_matches_only_a_successful_completion_before_starting_seats(response):
    from services.control_plane.codex_session import BrowserLogin
    from services.control_plane import native_team
    from time import monotonic
    from types import SimpleNamespace
    login = BrowserLogin.__new__(BrowserLogin)
    login.login_id, login.deadline = "active", monotonic() + 120
    closed, started = [], []
    login.close = lambda: closed.append(True)
    login.receive = lambda end: {"method": "account/login/completed", "params": response}
    team = native_team.Controller(SimpleNamespace(sha="unavailable"), "p", BUILD, "instance", str(uuid4()))
    team._open = lambda db: started.append(True)
    team.login = login
    team._wait(None, login)
    assert not started and closed == [True] and team.login is None
    assert team.status == "SIGN_IN_FAILED" and "private diagnostic" not in team.reason
    login.receive = lambda end: {"method": "account/login/completed", "params": {"loginId": "active", "success": True}}
    team._wait(None, login)
    assert started == [True] and closed == [True, True] and team.status == "CONNECTING"


def test_client_cannot_directly_call_a_native_seat(tmp_path, lab):
    from fastapi.testclient import TestClient
    from services.control_plane.main import create_app
    pid = engineering.register(lab.db, key="intent", goal="offline learning")["project_id"]
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<head></head>")
    app = create_app()
    local_workbench.install(app, dist, BUILD, local_workbench.identify(lab.db))
    client = TestClient(app, base_url="http://127.0.0.1:7100")
    path = "/api/v1/workbench/projects/" + pid + "/native"
    h = {"Origin": "http://127.0.0.1:7100"}
    body = {"action": "connect", "digest": "b" * 64}
    assert client.post(path, json=body).status_code == 403
    assert client.post(path, headers=h, json=body).status_code == 403
    assert client.post(path, headers=h, json={**body, "actor": "worker", "action": "claim"}).status_code == 422
    assert not lab.db.list("host_capabilities") and not lab.db.list("tasks")


def _connect_fixture_roster(db, team):
    # Establish a matching synthetic roster first so the test reaches the loss *during* consent.
    from services.control_plane.planning import participant
    people = [participant(db, key) for key in team.actors]
    team.root = people[0]["identity"]["provider_session_id"]
    team.client.threads = {row["identity"]["provider_session_id"]: row["model"] for row in people[1:]}


def test_native_channel_loss_during_prompt_does_not_consume_roster(registration, monkeypatch):
    from services.control_plane import native_team
    from types import SimpleNamespace
    db, pid, instance, spec, actors = registration
    team = native_team.Controller(None, pid, BUILD, instance, str(uuid4()))
    team.actors = actors
    team.client = SimpleNamespace(live=lambda: True, confirmed=lambda: True)
    _connect_fixture_roster(db, team)
    view = team.view(db)
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: setattr(team, "closed", True))
    with pytest.raises(HTTPException):
        team.act(db, native_team.Command(action="succeed", digest=view["digest"]), None)
    assert not db.get("planning_cases", pid)["authorization"]


@pytest.mark.parametrize("wire", [[], [b"broken"], [b'{"method":"item/tool/call","id":4}']])
def test_still_running_process_does_not_prove_private_reader_is_alive(registration, wire, monkeypatch):
    from queue import Queue
    from threading import Event, Lock
    from types import SimpleNamespace
    from services.control_plane import native_team
    from services.control_plane.codex_session import Client
    db, pid, instance, spec, actors = registration
    team = native_team.Controller(None, pid, BUILD, instance, str(uuid4()))
    client = Client.__new__(Client)
    client._write_lock = Lock()
    client.q, client.lost = Queue(), Event()
    client.proc = SimpleNamespace(stdout=iter(wire), poll=lambda: None)
    team.client, team.actors = client, actors
    _connect_fixture_roster(db, team)
    view = team.view(db)
    assert view["status"] == "READY"
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: client._read())
    with pytest.raises(HTTPException):
        team.act(db, native_team.Command(action="succeed", digest=view["digest"]), None)
    assert client.lost.is_set() and not team.live() and not db.get("planning_cases", pid)["authorization"]
    with pytest.raises(HTTPException) as stopped:
        client.receive(0)
    assert stopped.value.status_code == 503
    assert ("工具请求" in stopped.value.detail) == bool(wire and b"tool/call" in wire[0])
    assert ("通信中断" in stopped.value.detail) == (not wire or wire[0] == b"broken")


@pytest.mark.parametrize("running", [False, True])
def test_status_timeout_does_not_stick_in_connecting(running):
    import subprocess
    from types import SimpleNamespace
    from services.control_plane import native_team
    def timed_out(*args, **kwargs):
        raise subprocess.TimeoutExpired("status", 1)
    team = native_team.Controller(SimpleNamespace(account_status=timed_out), "p", BUILD, "instance", str(uuid4()))
    team.status = "CONNECTING"
    closed = []
    login = SimpleNamespace(complete=timed_out, close=lambda: closed.append(True)) if running else None
    team.login = login
    team._wait(None, login)
    assert team.status == "SIGN_IN_FAILED" and not team.login
    assert closed == ([True] if running else [])


def test_prior_operator_cannot_impersonate_a_replacement(registration, monkeypatch):
    from services.control_plane import native_team, organization
    db, pid, instance, spec, actors = registration
    monkeypatch.setenv("CEO_AGENT_DB", str(db.path))
    monkeypatch.setattr(windows_consent, "_confirm", lambda *args: None)
    shown = native_team.handover(db, pid, BUILD, instance, actors)
    native_team.accept(db, pid, BUILD, instance, actors, shown["digest"], None, connected=lambda: True)
    step = planning.view(db, pid)["next"]
    with pytest.raises(HTTPException) as refused:
        organization.run("planning-reserve", {"pid": pid, **step})
    assert refused.value.status_code == 403 and not db.get("planning_cases", pid)["calls"]
    with pytest.raises(HTTPException) as refused:
        planning.settle(db, pid, actors[0], "missing",
                        dict(input_tokens=1, output_tokens=1, cash_micros=0, ref="old"), {})
    assert refused.value.status_code == 403 and not db.list("planning_records")


def test_absent_optional_experts_and_disabled_planning(registration, monkeypatch):
    from services.control_plane import native_team
    db, pid, instance, spec, actors = registration
    del spec["experts"]
    assert native_team.role_names(spec) == ["根协调者", "负责人", "执行者 1", "独立复核"]
    assert native_team.rebound(spec, actors)["experts"] == []
    monkeypatch.delenv("CEO_AGENT_PLANNING")
    with pytest.raises(HTTPException) as disabled:
        native_team.handover(db, pid, BUILD, instance, actors)
    assert disabled.value.status_code == 403 and not db.list("planning_records")
