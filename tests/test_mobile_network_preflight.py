from http import HTTPStatus
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import socket
import ssl

import pytest


@pytest.fixture
def check():
    path = Path(__file__).resolve().parents[1] / "deploy/cloud-business/mobile_network_preflight.py"
    spec = spec_from_file_location("mobile_network_preflight", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def directory(*nodes):
    return json.dumps({"Regions": {"1": {"Nodes": list(nodes)}}}).encode()


def test_one_official_listed_relay_no_auth_redirect_or_second_probe(check):
    calls = []
    doc = directory({"HostName": "untrusted.invalid"}, {"HostName": "derp9.tailscale.com", "STUNOnly": True},
                    {"HostName": "derp1f.tailscale.com"}, {"HostName": "derp2.tailscale.com"})

    def get(host, path, limit):
        calls.append((host, path))
        return (200, doc) if len(calls) == 1 else (HTTPStatus.OK, b"")

    result = check.probe(get)
    assert calls == [("controlplane.tailscale.com", "/derpmap/default"), ("derp1f.tailscale.com", "/derp/probe")]
    assert result["control"]["state"] == result["derp"]["state"] == "reachable"
    assert result["derp"]["host"] == "derp1f.tailscale.com"
    assert result["basic_https"] and result["tailnet_authenticated"] is False
    assert result["phone_path_verified"] is False


@pytest.mark.parametrize("payload", [
    b"not-json", b"[]", b'{"Regions":null}', b'{"Regions":{"1":null}}',
    directory({"HostName": "127.0.0.1"}, {"HostName": "derp1.tailscale.com.other.test"},
              {"HostName": "derp1.tailscale.com:8443"}, {"HostName": "derp1.tailscale.com", "DERPPort": 8443}),
])
def test_invalid_directory_never_contacts_another_host(check, payload):
    calls = []

    def get(host, path, limit):
        calls.append(host)
        return 200, payload

    result = check.probe(get)
    assert calls == ["controlplane.tailscale.com"]
    assert result["derp"]["state"] == "not_attempted"
    assert result["basic_https"] is False


@pytest.mark.parametrize("error,state", [(TimeoutError(), "timeout"), (socket.gaierror(), "dns_error"),
                                         (ssl.SSLError("synthetic-sensitive-text"), "tls_error")])
def test_single_failure_is_classified_without_echoing_response_or_exception(check, error, state):
    calls = []

    def get(host, path, limit):
        calls.append(host)
        if len(calls) == 1:
            return 200, directory({"HostName": "derp1f.tailscale.com"})
        raise error

    result = check.probe(get)
    assert len(calls) == 2 and result["derp"]["state"] == state and not result["basic_https"]
    assert "synthetic-sensitive-text" not in json.dumps(result)


def test_redirect_response_has_no_redirect_followup(check):
    calls = []

    def get(host, path, limit):
        calls.append(host)
        return 302, b"redirect-to-untrusted-example"

    result = check.probe(get)
    assert calls == ["controlplane.tailscale.com"]
    assert result["control"]["http_status"] == 302
    assert result["derp"]["state"] == "not_attempted" and not result["basic_https"]


def test_wire_request_goes_direct_to_port_443_with_a_timeout_and_size_cap(check, monkeypatch):
    operations = []

    class Connection:
        def __init__(self, host, port, timeout):
            operations.append((host, port, timeout))

        def request(self, method, path, headers):
            operations.append((method, path, headers))

        def getresponse(self):
            return self

        status = 200

        def read(self, size):
            operations.append(size)
            return b"x" * size

        def close(self):
            operations.append("closed")

    monkeypatch.setattr(check, "HTTPSConnection", Connection)
    with pytest.raises(ValueError):
        check.https_get("controlplane.tailscale.com", "/derpmap/default", 4)
    assert operations == [("controlplane.tailscale.com", 443, 3),
                          ("GET", "/derpmap/default", {"User-Agent": "ceo-agent-mobile-preflight/1"}),
                          5, "closed"]
def test_optional_network_probe_times_out_without_stopping_business(monkeypatch):
    import importlib.util
    from pathlib import Path
    import subprocess

    path = Path(__file__).resolve().parents[1] / "deploy/cloud-business/volume_server.py"
    spec = importlib.util.spec_from_file_location("network_probe_launch", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    def slow(command, *, timeout, **kwargs):
        assert command[-1] == "mobile_network_preflight.py" and timeout <= 12
        raise subprocess.TimeoutExpired(command, timeout)
    monkeypatch.setattr(module.subprocess, "run", slow)
    observation = module.mobile_network_receipt()
    assert observation["state"] == "timeout"
    assert observation["basic_https"] is False and observation["tailnet_authenticated"] is False
