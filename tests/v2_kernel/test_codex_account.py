"""Account checks use synthetic protocol replies, without a model or login."""
from hashlib import sha256
import json
from queue import Queue
from threading import Event, Lock
from types import SimpleNamespace

import pytest

from services.control_plane import codex_session


@pytest.mark.parametrize("code, output, expected", [
    (0, b"Logged in using ChatGPT\n", "CACHED_CHATGPT"),
    (1, b"Not logged in\n", "NOT_SIGNED_IN"),
    (0, b"Logged in using an API key - synthetic\n", "OTHER_AUTH"),
    (1, b"Error checking login status: private diagnostic\n", "UNAVAILABLE"),
    (0, b"Expected: Logged in using ChatGPT\n", "UNAVAILABLE"),
    (1, b"Logged in using ChatGPT\n", "UNAVAILABLE"),
    (0, b"Logged in using ChatGPT\nNot logged in\n", "UNAVAILABLE"),
    (1, b"", "UNAVAILABLE"),
])
def test_desktop_checks_only_the_independent_cache(tmp_path, monkeypatch, code, output, expected):
    binary = tmp_path / "codex.exe"
    binary.write_bytes(b"synthetic binary")
    desktop = codex_session.Desktop(binary, sha256(b"synthetic binary").hexdigest(), tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "personal-home"))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic environment key")

    def status(args, *, cwd, env, **options):
        assert args == [str(binary), "login", "status"]
        assert env["CODEX_HOME"] == str(tmp_path / "profile")
        assert "OPENAI_API_KEY" not in env
        assert cwd == tmp_path / "empty" and not list(cwd.iterdir())
        return SimpleNamespace(returncode=code, stdout=output)

    monkeypatch.setattr(codex_session.subprocess, "run", status)
    assert desktop.account_status() == expected


def test_status_probe_timeout_does_not_look_like_signed_out(tmp_path, monkeypatch):
    binary = tmp_path / "codex.exe"
    binary.write_bytes(b"synthetic binary")
    desktop = codex_session.Desktop(binary, sha256(b"synthetic binary").hexdigest(), tmp_path)

    def timeout(*args, **kwargs):
        raise codex_session.subprocess.TimeoutExpired("private diagnostics", timeout=15)

    monkeypatch.setattr(codex_session.subprocess, "run", timeout)
    assert desktop.account_status() == "UNAVAILABLE"


def account_reply(email="owner@example.invalid", plan="plus"):
    return {"account": {"type": "chatgpt", "email": email, "planType": plan},
            "requiresOpenaiAuth": True}


def test_account_binding_rejects_switch_across_private_channels(monkeypatch):
    from services.control_plane.codex_account import AccountBinding, AccountCheckFailure

    binding = AccountBinding()
    first = codex_session.Client.__new__(codex_session.Client)
    first.lost = Event()
    first._write_lock = Lock()
    second = codex_session.Client.__new__(codex_session.Client)
    second.lost = Event()
    second._write_lock = Lock()
    replies = iter([account_reply(), account_reply(plan="pro"), account_reply("different@example.invalid")])

    def read(method, params):
        assert method == "account/read"
        assert params == {"refreshToken": False}
        return next(replies)

    monkeypatch.setattr(first, "rpc", read)
    monkeypatch.setattr(second, "rpc", read)
    first.bind_account(binding)
    first.confirm_account()
    with pytest.raises(AccountCheckFailure) as blocked:
        second.bind_account(binding)
    assert blocked.value.reason == second.account_failure == "ACCOUNT_CHANGED"
    assert "example.invalid" not in str(blocked.value)
    assert second.lost.is_set()


@pytest.mark.parametrize("reply, reason", [
    ({"account": None, "requiresOpenaiAuth": True}, "SIGN_IN_REQUIRED"),
    ({"account": {"type": "apiKey"}, "requiresOpenaiAuth": True}, "OTHER_AUTH"),
    (account_reply(email=None), "ACCOUNT_UNVERIFIABLE"),
    ({**account_reply(), "requiresOpenaiAuth": False}, "ACCOUNT_UNVERIFIABLE"),
    ({}, "ACCOUNT_UNVERIFIABLE"),
])
def test_unverified_auth_does_not_bind(reply, reason):
    from services.control_plane.codex_account import AccountBinding, AccountCheckFailure

    with pytest.raises(AccountCheckFailure) as blocked:
        AccountBinding().confirm(reply)
    assert blocked.value.reason == reason


def test_account_binding_detects_workspace_switch_without_reading_email():
    from services.control_plane.codex_account import AccountBinding, AccountCheckFailure

    binding = AccountBinding()
    account = {**account_reply(email=None), "userId": "fixture-user", "workspaceRouting": {
        "chatgptAccountId": "fixture-workspace-a",
    }}
    binding.confirm(account)
    binding.confirm({**account, "account": account_reply()["account"]})
    with pytest.raises(AccountCheckFailure) as blocked:
        binding.confirm({**account, "workspaceRouting": {"chatgptAccountId": "fixture-workspace-b"}})
    assert blocked.value.reason == "ACCOUNT_CHANGED" and "fixture-workspace" not in str(blocked.value)


@pytest.mark.parametrize("mode, reason", [(None, "SIGN_IN_REQUIRED"), ("chatgpt", "ACCOUNT_CHANGED")])
def test_account_change_notification_stops_channel_before_next_receipt(mode, reason):
    from services.control_plane.codex_account import AccountBinding

    client = codex_session.Client.__new__(codex_session.Client)
    client._account_binding = AccountBinding()
    client._write_lock = Lock()
    client.lost = Event()
    client.q = Queue()
    client.proc = SimpleNamespace(stdout=[
        json.dumps({"method": "account/updated", "params": {"authMode": mode}}).encode(),
        b'{"id":1,"result":{"untrusted":true}}',
    ])
    client._read()

    assert client.lost.is_set() and client.account_failure == reason
    assert client.q.get_nowait() is None and client.q.empty()


def test_workspace_routing_ready_does_not_interrupt_account_read():
    from services.control_plane.codex_account import AccountBinding

    client = codex_session.Client.__new__(codex_session.Client)
    client._account_binding = AccountBinding()
    client._write_lock = Lock()
    client.lost = Event()
    client.q = Queue()
    client.proc = SimpleNamespace(stdout=[
        b'{"method":"account/updated","params":{"authMode":"chatgpt","reason":"workspaceRoutingReady"}}',
        b'{"id":1,"result":{}}',
    ])
    with client.inbox.listen() as key:
        client._read()
        assert client.inbox.current.get_nowait() == {"id": key, "result": {}}
    assert client.account_failure is None


def test_same_owner_can_initialize_workspace_only_before_seat_creation():
    from services.control_plane.codex_account import AccountBinding, AccountCheckFailure

    binding = AccountBinding()
    local = {**account_reply(email=None), "userId": "fixture-owner", "workspaceRouting": None}
    ready = {**local, "workspaceRouting": {"chatgptAccountId": "fixture-workspace"}}
    binding.confirm(local)
    binding.confirm(ready)
    binding.seal()
    binding.confirm(ready)
    with pytest.raises(AccountCheckFailure):
        binding.confirm(local)
    weak = AccountBinding()
    weak.confirm(local)
    weak.seal()
    with pytest.raises(AccountCheckFailure):
        weak.confirm(ready)


@pytest.mark.parametrize("value", [" ", "user id", "@", "name@example.invalid"])
def test_reported_user_identifier_requires_an_actual_identifier(value):
    from services.control_plane.codex_account import AccountBinding, AccountCheckFailure

    with pytest.raises(AccountCheckFailure):
        AccountBinding().confirm({**account_reply(), "userId": value})


def test_invalidated_pipe_refuses_turn_before_writing_any_bytes():
    from io import BytesIO
    from services.control_plane.codex_session import TurnNotStarted

    client = codex_session.Client.__new__(codex_session.Client)
    client._write_lock = Lock()
    client.lost = Event()
    client.proc = SimpleNamespace(stdin=BytesIO(), poll=lambda: None)
    client._invalidate("ACCOUNT_CHANGED")
    with pytest.raises(TurnNotStarted) as blocked:
        client.send({"method": "turn/start", "id": 1, "params": {}})
    assert blocked.value.reason == "ACCOUNT_CHANGED" and not client.proc.stdin.getvalue()


def test_turn_send_lock_is_released_before_waiting_for_response():
    from io import BytesIO

    client = codex_session.Client.__new__(codex_session.Client)
    client._write_lock = Lock()
    client.lost = Event()
    client.sequence = 0

    class Wire(BytesIO):
        def write(self, data):
            assert client._write_lock.locked()
            return super().write(data)

    def receive(_deadline):
        assert not client._write_lock.locked()
        return {"id": 1, "result": {"turn": {"id": "fixture"}}}

    client.proc = SimpleNamespace(stdin=Wire(), poll=lambda: None)
    client.receive = receive
    assert client.rpc("turn/start", {}) == {"turn": {"id": "fixture"}}


@pytest.mark.parametrize("info, reason", [
    ("unauthorized", "AUTH_REJECTED"),
    ({"httpConnectionFailed": {"httpStatusCode": 503}}, "UPSTREAM_UNAVAILABLE"),
    ({"httpConnectionFailed": {"httpStatusCode": 401}}, "AUTH_REJECTED"),
    ("usageLimitExceeded", "TURN_FAILED"),
    (None, "TURN_FAILED"),
])
def test_failed_turn_exposes_only_structured_status(info, reason):
    client = codex_session.Client.__new__(codex_session.Client)
    client.lost = Event()
    client._write_lock = Lock()
    client.threads = {"seat": "fixed-model"}
    client.rpc = lambda method, params: {"turn": {"id": "t"}}
    client.receive = lambda deadline: {"method": "turn/completed", "params": {
        "threadId": "seat", "turn": {"id": "t", "status": "failed", "error": {
            "codexErrorInfo": info, "message": "private upstream string"}},
    }}
    with pytest.raises(codex_session.TurnFailure) as failed:
        client.turn("seat", {})
    assert failed.value.reason == reason and "private upstream string" not in str(failed.value)
    assert failed.value.usage.ref == "codex:t"
    assert client.lost.is_set() == (reason == "AUTH_REJECTED")
