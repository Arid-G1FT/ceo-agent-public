import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import deerflow_container_entry as entry


ATTEMPT = "4ee458b9-539d-49cd-ab01-0029e9d72513"
INSTANCE = "a1e34d2a-4ccd-462a-b789-d62980110f79"
GRANT = "d09cb62b-4a42-4e81-a0d4-b1c12dc29a14"


def stdin(value):
    return io.BytesIO(json.dumps(value).encode("utf-8"))


@pytest.fixture
def binding():
    return {
        "attempt_id": ATTEMPT,
        "instance_id": INSTANCE,
        "container_id": "a" * 64,
        "grant_id": GRANT,
        "prompt_sha256": "b" * 64,
        "mode": "regional-sales-fixture",
        "files": {
            "brief.md": {"content_type": "text/markdown", "max_bytes": 512},
            "sales.csv": {"content_type": "text/csv", "max_bytes": 128},
        },
    }


def test_bootstrap_publish_is_owned_idempotent_and_nonreplacing(tmp_path, binding):
    entry.install(stdin(binding), tmp_path)
    path = tmp_path / "bootstrap.json"
    first = path.read_bytes()
    assert json.loads(first) == binding
    reordered = {key: binding[key] for key in reversed(binding)}
    entry.install(stdin(reordered), tmp_path)
    assert path.read_bytes() == first
    assert set(tmp_path.iterdir()) == {path}
    with pytest.raises(ValueError):
        entry.install(stdin({**binding, "grant_id": INSTANCE}), tmp_path)
    assert path.read_bytes() == first
    assert set(tmp_path.iterdir()) == {path}


@pytest.mark.parametrize(("field", "value"), [
    ("attempt_id", ATTEMPT.upper()),
    ("instance_id", "unscoped"),
    ("container_id", "a" * 12),
    ("grant_id", 42),
    ("prompt_sha256", "B" * 64),
    ("mode", "real-provider"),
    ("path", "/tmp/other.json"),
    ("url", "https://example.invalid"),
    ("config", {}),
    ("import", "unapproved:Tool"),
    ("files", {"../brief.md": {"content_type": "text/markdown", "max_bytes": 512}}),
    ("files", {"brief.md": {"content_type": "text/markdown", "max_bytes": 512}}),
])
def test_invalid_bootstrap_never_publishes(tmp_path, binding, field, value):
    binding[field] = value
    with pytest.raises(ValueError):
        entry.install(stdin(binding), tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("field", "value"), [
    ("content_type", "text/plain"),
    ("max_bytes", 0),
    ("max_bytes", True),
    ("max_bytes", 200_001),
    ("destination", "/var/run/docker.sock"),
])
def test_rejects_unapproved_file_policy(tmp_path, binding, field, value):
    binding["files"]["brief.md"][field] = value
    with pytest.raises(ValueError):
        entry.install(stdin(binding), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_missing_duplicate_oversized_bootstrap_is_rejected(tmp_path, binding):
    del binding["grant_id"]
    with pytest.raises(ValueError):
        entry.install(stdin(binding), tmp_path)
    with pytest.raises(ValueError, match="duplicate"):
        entry.install(io.BytesIO(b'{"mode":"regional-sales-fixture","mode":"other"}'), tmp_path)
    with pytest.raises(ValueError, match="256 KiB"):
        entry.install(io.BytesIO(b" " * (256 * 1024 + 1)), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_stop_creates_only_the_fixed_sentinel(tmp_path):
    entry.stop(tmp_path)
    entry.stop(tmp_path)
    assert {item.name: item.read_bytes() for item in tmp_path.iterdir()} == {"stop": b""}


def test_config_uses_native_gateway_writer_and_fail_closed_rbac(tmp_path):
    config = entry.gateway_config(tmp_path)
    assert config["config_version"] == 67
    assert config["models"] == [{
        "name": "offline-regional-sales",
        "model": "offline-regional-sales",
        "use": "scripts.deerflow_writer_fixture:RegionalSalesModel",
    }]
    assert config["tools"] == [{
        "name": "write_approved_file",
        "group": "validation",
        "use": "adapters.executors.deerflow.approved_files:write_approved_file",
    }]
    roles = {
        "tools": {"allow": ["write_approved_file", "present_files"]},
        "skills": {"allow": []},
        "mcp_servers": {"allow": []},
        "sandbox": {"allow": False},
        "plugin_actions": {"allow": []},
        "plugin_management": {"allow": []},
    }
    assert config["authorization"] == {
        "enabled": True,
        "fail_closed": True,
        "default_role": "user",
        "provider": {
            "use": "deerflow.authz.rbac:RbacAuthorizationProvider",
            "config": {"roles": {"admin": roles, "user": roles}},
        },
    }
    assert config["sandbox"] == {"use": "deerflow.sandbox.local:LocalSandboxProvider", "allow_host_bash": False}
    assert config["database"] == {"backend": "sqlite", "sqlite_dir": str(tmp_path / "db")}
    assert config["skills"] == {"path": str(tmp_path / "skills")}
    assert config["run_events"] == {"backend": "db", "track_token_usage": True}
    assert config["memory"] == {"enabled": False, "manager_class": "noop"}
    assert config["title"] == {"enabled": False}


def test_baked_config_path_is_fixed():
    assert getattr(entry, "CONFIG_PATH", None) == Path("/opt/ceo/deerflow-config.json")


@pytest.fixture
def isolated_serve(monkeypatch, tmp_path, binding):
    work = tmp_path / "work"
    work.mkdir()
    config_path = tmp_path / "deerflow-config.json"
    loaded = []

    def run_gateway(received_binding, config):
        loaded.append((received_binding, config))
        return SimpleNamespace(read=lambda: {})

    monkeypatch.setattr(entry, "WORK", work)
    monkeypatch.setattr(entry, "CONFIG_PATH", config_path, raising=False)
    monkeypatch.setattr(entry, "_wait_for_bootstrap", lambda work: binding)
    monkeypatch.setattr(entry, "_run_gateway", run_gateway)
    monkeypatch.setattr(entry.os, "umask", lambda mode: 0o077)
    monkeypatch.setattr(entry.os, "environ", {})
    return work, config_path, loaded


@pytest.mark.parametrize("existing_override", [False, True])
def test_serve_loads_baked_config_without_writing_work_config(isolated_serve, binding, existing_override):
    work, config_path, loaded = isolated_serve
    baked = entry.gateway_config(work)
    config_path.write_text(json.dumps(baked), encoding="utf-8")
    override = work / "config.json"
    if existing_override:
        override.write_text("unapproved override", encoding="utf-8")

    entry.serve()

    assert loaded == [(binding, baked)]
    assert entry.os.environ["DEER_FLOW_CONFIG_PATH"] == str(config_path)
    if existing_override:
        assert override.read_text(encoding="utf-8") == "unapproved override"
    else:
        assert not override.exists()


def test_serve_fails_if_baked_config_is_missing(isolated_serve):
    work, _, loaded = isolated_serve
    (work / "config.json").write_text(json.dumps(entry.gateway_config(work)), encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        entry.serve()
    assert not loaded


@pytest.fixture
def request_data():
    return {
        "method": "POST",
        "path": f"/api/threads/{ATTEMPT}/runs",
        "headers": {"Content-Type": "application/json", "Idempotency-Key": ATTEMPT},
        "body": {"input": {"messages": [{"role": "user", "content": "regional fixture"}]}},
    }


@pytest.mark.parametrize(("field", "value"), [
    ("method", "CONNECT"),
    ("method", "DELETE"),
    ("path", "https://example.invalid/health"),
    ("path", "//example.invalid/health"),
    ("path", "/health#fragment"),
    ("path", "/\\example.invalid"),
    ("path", "/health\r\nHost: proxy"),
    ("headers", {"Host": "example.invalid"}),
    ("headers", {"Authorization": "unapproved"}),
    ("headers", {"Content-Length": "500"}),
    ("headers", {"Transfer-Encoding": "chunked"}),
    ("headers", {"Content-Type": "text/plain"}),
    ("headers", {"Idempotency-Key": "unbound"}),
    ("headers", {"Idempotency-Key": ATTEMPT + "\r\n"}),
    ("body", "arbitrary stream"),
    ("origin", "https://example.invalid"),
])
def test_rejects_unapproved_bridge_input_before_connect(monkeypatch, request_data, field, value):
    monkeypatch.setattr(entry, "HTTPConnection", lambda *args, **kwargs: pytest.fail("unexpected connection"))
    request_data[field] = value
    with pytest.raises(ValueError):
        entry.request(stdin(request_data))


def test_rejects_oversized_bridge_input_before_connect(monkeypatch):
    monkeypatch.setattr(entry, "HTTPConnection", lambda *args, **kwargs: pytest.fail("unexpected connection"))
    with pytest.raises(ValueError, match="256 KiB"):
        entry.request(io.BytesIO(b" " * (256 * 1024 + 1)))


def test_bridge_get_rejects_body_before_connect(monkeypatch, request_data):
    monkeypatch.setattr(entry, "HTTPConnection", lambda *args, **kwargs: pytest.fail("unexpected connection"))
    request_data.update(method="GET", headers={})
    with pytest.raises(ValueError):
        entry.request(stdin(request_data))


class Response:
    def __init__(self, body, *, status=200, remaining=0):
        self.status = status
        self.body = body
        self.length = remaining
        self.closed = False

    def getheader(self, name, default=None):
        return {"content-type": "application/json", "location": "https://example.invalid",
                "set-cookie": "fixture"}.get(name.lower(), default)

    def read(self, count):
        return self.body[:count]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True


def connect_to_fixture(monkeypatch, response):
    calls = []

    class Connection:
        def __init__(self, host, port, *, timeout):
            calls.append((host, port, timeout))

        def request(self, method, path, body=None, headers=None):
            calls.append((method, path, body, headers))

        def getresponse(self):
            return response

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(entry, "HTTPConnection", Connection)
    return calls


def test_bridge_uses_fixed_loopback_and_does_not_follow_redirect(monkeypatch, request_data):
    response = Response(b"one response", status=302)
    calls = connect_to_fixture(monkeypatch, response)
    result = entry.request(stdin(request_data))
    assert calls[0][:2] == ("127.0.0.1", 8001)
    assert len(calls) == 3 and calls[-1] == "closed" and response.closed
    method, path, body, headers = calls[1]
    assert (method, path, json.loads(body), headers) == (
        "POST", request_data["path"], request_data["body"], request_data["headers"],
    )
    assert result == {
        "status": 302,
        "headers": {"content-type": "application/json"},
        "body_base64": base64.b64encode(b"one response").decode("ascii"),
    }


@pytest.mark.parametrize(("response", "message"), [
    (Response(b"12345"), "exceeds"),
    (Response(b"123", remaining=1), "Incomplete"),
])
def test_bridge_rejects_oversized_and_incomplete_response(monkeypatch, request_data, response, message):
    monkeypatch.setattr(entry, "MAX_RESPONSE_BYTES", 4)
    calls = connect_to_fixture(monkeypatch, response)
    with pytest.raises(ValueError, match=message):
        entry.request(stdin(request_data))
    assert calls[-1] == "closed" and response.closed
