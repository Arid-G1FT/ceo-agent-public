"""The optional Phoenix process must be local, even with a dirty parent environment."""
import pytest

from services.evaluation.local import HOST, configuration, guard_network, request


def test_closed_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOENIX_POSTGRES_HOST", "example.invalid")
    monkeypatch.setenv("HTTPS_PROXY", "example.invalid")
    monkeypatch.setenv("CEO_AGENT_DB", "not-a-test.db")
    env = configuration(tmp_path, 16006, 14317)
    assert env["PHOENIX_HOST"] == HOST == "127.0.0.1"
    assert env["PHOENIX_PORT"] == "16006"
    assert env["PHOENIX_GRPC_PORT"] == "14317"
    assert env["PHOENIX_TELEMETRY_ENABLED"] == env["PHOENIX_ALLOW_EXTERNAL_RESOURCES"] == "false"
    assert env["PHOENIX_ALLOWED_SANDBOX_PROVIDERS"] == "NONE"
    assert env["PHOENIX_ENABLE_MCP_SERVER"] == "false"
    assert env["PHOENIX_DISABLE_AGENT_ASSISTANT"] == "true"
    assert env["PHOENIX_AGENTS_DISABLE_BASH"] == "true"
    assert env["PHOENIX_DEFAULT_RETENTION_POLICY_DAYS"] == "14"
    assert "PHOENIX_POSTGRES_HOST" not in env and "CEO_AGENT_DB" not in env and "HTTPS_PROXY" not in env
    assert configuration(tmp_path, 16006, 14317) == env
    with pytest.raises(ValueError):
        configuration(tmp_path, 16006, 16006)
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "unrelated").touch()
    with pytest.raises(ValueError):
        configuration(shared, 16006, 14317)


def test_transport_is_loopback_only():
    guard_network("socket.connect", (None, (HOST, 1)))
    for event, args in [("socket.connect", (None, ("example.invalid", 443))),
                        ("socket.getaddrinfo", ("example.invalid", 443)),
                        ("socket.bind", (None, ("0.0.0.0", 0)))]:
        with pytest.raises(PermissionError):
            guard_network(event, args)
    for path in ["//outside", "https://example.invalid", "/bad\r\nheader"]:
        with pytest.raises(ValueError):
            request(16006, path)
