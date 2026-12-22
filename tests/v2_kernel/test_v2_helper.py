import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def helper():
    path = Path(__file__).resolve().parents[2] / "dsh-plugin/ceo-agent/scripts/ceo_agent.py"
    spec = importlib.util.spec_from_file_location("v2_helper_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("kind,action,payload,method,path", [
    ("coordinator", "session", {"harness": "codex", "provider_session_id": "中文"}, "POST", "/api/v2/coordinator/sessions"),
    ("coordinator", "respond", {"message_id": "m", "content": "中文"}, "POST", "/api/v2/coordinator/messages/m/respond"),
    ("host", "claim", {"task_id": "t"}, "POST", "/api/v2/host/tasks/t/claim"),
    ("host", "submit", {"attempt_id": "a"}, "POST", "/api/v2/host/results"),
    ("host", "review", {"attempt_id": "a"}, "POST", "/api/v2/host/attempts/a/review"),
])
def test_native_helpers_use_only_v2_contracts(helper, monkeypatch, kind, action, payload, method, path):
    calls = []
    monkeypatch.setattr(helper, "request", lambda *args: calls.append(args) or {"ok": True})
    assert helper.v2_request(kind, action, payload) == {"ok": True}
    assert calls[0][:2] == (method, path)


def test_v2_helper_rejects_unbounded_paths_and_unknown_actions(helper):
    with pytest.raises(ValueError):
        helper.v2_request("host", "run-kimi", {})
    with pytest.raises(ValueError):
        helper.v2_request("coordinator", "http://example.com", {})
