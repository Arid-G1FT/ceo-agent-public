"""Fixed host HTTPS sender boundaries; no network or credentials are used."""
from base64 import b64encode
import json
import io
from pathlib import Path
import subprocess
from time import monotonic
from types import SimpleNamespace

import pytest


CANARY = "sk-synthetic-http-canary-8d139970ca"
BODY = b'{"model":"deepseek-v4-pro","messages":[]}'


@pytest.fixture
def api():
    from adapters.executors.deerflow import provider_http
    return provider_http


def test_key_only_enters_child_stdin_with_bounded_deadline(api, monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stderr=b"", stdout=json.dumps({
            "status_code": 200, "body_base64": b64encode(b"{}").decode(),
        }).encode())

    monkeypatch.setattr(api.subprocess, "run", run)
    response = api.FixedHTTPSender(CANARY)(BODY, deadline=monotonic() + 10)
    assert response.status_code == 200 and response.body == b"{}"
    (argv, kwargs), = calls
    assert argv[1] == "-I" and Path(argv[-1]).name == "provider_http.py"
    assert CANARY not in repr(argv) and CANARY not in repr(kwargs["env"])
    assert json.loads(kwargs["input"])["api_key"] == CANARY
    assert 0 < kwargs["timeout"] <= 10 and kwargs["shell"] is False
    assert kwargs["stdout"] == subprocess.PIPE and kwargs["stderr"] == subprocess.PIPE


@pytest.mark.parametrize("outcome", ["timeout", "nonzero", "oversized", "invalid_json"])
def test_child_failure_never_returns_untrusted_diagnostics(api, monkeypatch, outcome):
    def run(*args, **kwargs):
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(args[0], 1, output=CANARY.encode(), stderr=CANARY.encode())
        output = (b"x" * 100000 if outcome == "oversized" else CANARY.encode())
        return SimpleNamespace(returncode=1 if outcome == "nonzero" else 0, stdout=output, stderr=CANARY.encode())

    monkeypatch.setattr(api.subprocess, "run", run)
    with pytest.raises(api.ProviderHTTPError) as error:
        api.FixedHTTPSender(CANARY)(BODY, deadline=monotonic() + 10)
    assert CANARY not in str(error.value) and error.value.__suppress_context__


def test_expired_deadline_never_starts_a_process(api, monkeypatch):
    monkeypatch.setattr(api.subprocess, "run", lambda *a, **kw: pytest.fail("must not start"))
    with pytest.raises(api.ProviderHTTPError):
        api.FixedHTTPSender(CANARY)(BODY, deadline=monotonic() - 1)


class Connection:
    instances = []
    status = 302
    data = b"{}"

    def __init__(self, host, **kwargs):
        self.host, self.options = host, kwargs
        self.requests = []
        self.closed = False
        self.instances.append(self)

    def request(self, method, path, body, headers):
        self.requests.append((method, path, body, headers))

    def getresponse(self):
        return self

    def getheader(self, key, default=None):
        return {"Content-Type": "application/json", "Content-Encoding": "identity",
                "Location": "https://unapproved.invalid/secret"}.get(key, default)

    def read1(self, count):
        data, self.data = self.data[:count], self.data[count:]
        return data

    def close(self):
        self.closed = True


def test_https_destination_is_fixed_and_redirect_is_never_followed(api, monkeypatch):
    Connection.instances = []
    monkeypatch.setattr(api, "HTTPSConnection", Connection)
    response = api.send_https(BODY, CANARY, deadline=monotonic() + 10)
    conn, = Connection.instances
    assert conn.host == "api.deepseek.com" and conn.closed
    (method, path, body, headers), = conn.requests
    assert (method, path, body) == ("POST", "/chat/completions", BODY)
    assert headers == {"Authorization": "Bearer " + CANARY, "Content-Type": "application/json",
                       "Accept": "application/json", "Accept-Encoding": "identity"}
    assert response.status_code == 302 and response.body == b"{}"


def test_https_response_cap_and_cleanup(api, monkeypatch):
    class Overflow(Connection):
        data = b"x" * (65536 + 1)

    Connection.instances = []
    monkeypatch.setattr(api, "HTTPSConnection", Overflow)
    with pytest.raises(api.ProviderHTTPError):
        api.send_https(BODY, CANARY, deadline=monotonic() + 10)
    assert Connection.instances[0].closed


def test_header_injection_key_rejected_before_child(api, monkeypatch):
    monkeypatch.setattr(api.subprocess, "run", lambda *a, **kw: pytest.fail("must not start"))
    with pytest.raises(api.ProviderHTTPError):
        api.FixedHTTPSender(CANARY + "\r\nInjected: value")(BODY, deadline=monotonic() + 10)


def test_parent_passes_original_deadline_to_child(api, monkeypatch):
    deadline = monotonic() + 10
    captured = []

    def run(argv, **kwargs):
        captured.append(json.loads(kwargs["input"]))
        return SimpleNamespace(returncode=0, stderr=b"", stdout=b'{"status_code":200,"body_base64":"e30="}')

    monkeypatch.setattr(api.subprocess, "run", run)
    api.FixedHTTPSender(CANARY)(BODY, deadline=deadline)
    assert captured[0].get("deadline") == deadline
    assert "timeout" not in captured[0]


def test_child_does_not_reset_deadline_after_slow_start(api, monkeypatch):
    values = {"api_key": CANARY, "body_base64": b64encode(BODY).decode(), "deadline": 10.0}
    monkeypatch.setattr(api.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    monkeypatch.setattr(api.sys, "stdout", io.StringIO())
    monkeypatch.setattr(api.sys, "stderr", io.StringIO())
    monkeypatch.setattr(api, "monotonic", lambda: 8.0)
    observed = []

    def send(body, key, *, deadline):
        observed.append(deadline)
        return api.HTTPResponse(200, b"{}")

    monkeypatch.setattr(api, "send_https", send)
    assert api._main() == 0
    assert observed == [10.0]


def test_encoded_request_bound_is_checked_before_broker_transport():
    from packages.contracts.deerflow_inference import build_inference_request
    with pytest.raises(ValueError):
        build_inference_request("\b" * 8192)


def test_real_offline_child_is_reaped_at_the_parent_deadline(api, monkeypatch, tmp_path):
    helper = tmp_path / "blocking_child.py"
    marker = tmp_path / "started"
    helper.write_text("from pathlib import Path\nimport time\n"
                      "Path(__file__).with_name('started').write_text('started')\n"
                      "time.sleep(30)\n", encoding="utf-8")
    monkeypatch.setattr(api, "__file__", str(helper))
    popen = api.subprocess.Popen
    children = []

    def observed_popen(*args, **kwargs):
        process = popen(*args, **kwargs)
        children.append(process)
        return process

    monkeypatch.setattr(api.subprocess, "Popen", observed_popen)
    with pytest.raises(api.ProviderHTTPError):
        api.FixedHTTPSender(CANARY)(BODY, deadline=monotonic() + 2)
    assert marker.read_text() == "started"
    child, = children
    assert child.poll() is not None
@pytest.mark.parametrize("credential", [None, "", "has space", "nonascii-é", "x" * 513])
def test_sender_rejects_bad_credential_before_it_can_enter_the_broker_gate(api, credential, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("invalid synthetic credential reached a subprocess")
    monkeypatch.setattr(api.subprocess, "run", unexpected)
    with pytest.raises(api.ProviderHTTPError):
        api.FixedHTTPSender(credential)


def test_report_sender_accepts_its_own_bound_without_expanding_text_mode(api, monkeypatch):
    from packages.contracts.deerflow_report import report_policy

    body = BODY + b" " * (report_policy()["max_request_bytes"] - len(BODY))
    sent = []
    def run(argv, **kwargs):
        sent.append(json.loads(kwargs["input"]))
        return SimpleNamespace(returncode=0, stderr=b"", stdout=b'{"status_code":200,"body_base64":"e30="}')
    monkeypatch.setattr(api.subprocess, "run", run)
    deadline = monotonic() + 10
    with pytest.raises(api.ProviderHTTPError):
        api.FixedHTTPSender(CANARY)(body, deadline=deadline)
    send_report = api.FixedHTTPSender(CANARY, report=True)
    with pytest.raises(api.ProviderHTTPError):
        send_report(body + b" ", deadline=deadline)
    assert sent == []
    assert send_report(body, deadline=deadline).body == b"{}"
    envelope, = sent
    assert envelope["report"] is True
    assert envelope["body_base64"] == b64encode(body).decode("ascii")


def test_report_child_accepts_full_size_parent_envelope(api, monkeypatch):
    from packages.contracts.deerflow_report import report_policy

    body = BODY + b" " * (report_policy()["max_request_bytes"] - len(BODY))
    values = {"api_key": "\\" * 512, "body_base64": b64encode(body).decode(), "deadline": 10.0, "report": True}
    monkeypatch.setattr(api.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(values).encode())))
    monkeypatch.setattr(api.sys, "stdout", io.StringIO())
    monkeypatch.setattr(api.sys, "stderr", io.StringIO())
    monkeypatch.setattr(api, "monotonic", lambda: 8.0)
    observed = []

    def send(raw, key, *, deadline, report=False):
        observed.append((raw, report))
        return api.HTTPResponse(200, b"{}")
    monkeypatch.setattr(api, "send_https", send)
    assert api._main() == 0
    assert observed == [(body, True)]
