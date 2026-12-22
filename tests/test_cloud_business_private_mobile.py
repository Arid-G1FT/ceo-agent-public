import importlib.util
from io import BytesIO
from pathlib import Path
import sys
import tarfile

import pytest
from fastapi.testclient import TestClient


RELEASE = Path(__file__).resolve().parents[1] / "deploy/cloud-business"


@pytest.fixture
def mobile():
    spec = importlib.util.spec_from_file_location("private_mobile", RELEASE / "private_mobile.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_gateway_serves_only_mobile_and_never_mounts_the_business_app(mobile, tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "fixture.sqlite3"))
    monkeypatch.delenv("CEO_AGENT_DB_BACKEND", raising=False)
    (tmp_path / "index.html").write_text("mobile landing")
    (tmp_path / "icon.svg").write_text("icon")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/index-ABC.js").write_text("script")
    client = TestClient(mobile.gateway(tmp_path))
    assert client.get("/mobile").text == "mobile landing"
    assert client.get("/icon.svg").text == "icon"
    assert client.get("/assets/index-ABC.js").text == "script"
    assert client.get("/api/mobile/task").status_code == 401
    for route in ("/", "/briefing"):
        assert client.get(route, follow_redirects=False).headers["location"] == "/mobile"
    for route in ("/health", "/docs", "/openapi.json", "/api/v1/projects", "/api/mobile/other"):
        assert client.get(route).status_code == client.post(route).status_code == 404
    assert client.post("/mobile").status_code == 405


def test_gateway_compresses_static_assets_without_changing_bytes_or_exposing_business(mobile, tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "fixture.sqlite3"))
    monkeypatch.delenv("CEO_AGENT_DB_BACKEND", raising=False)
    (tmp_path / "assets").mkdir()
    content = b"const example = 'synthetic mobile asset';\n" * 300
    (tmp_path / "assets/index-ABC.js").write_bytes(content)
    client = TestClient(mobile.gateway(tmp_path))
    compressed = client.get("/assets/index-ABC.js", headers={"Accept-Encoding": "gzip"})
    assert compressed.headers.get("content-encoding") == "gzip"
    assert "Accept-Encoding" in compressed.headers["vary"]
    assert compressed.content == content
    identity = client.get("/assets/index-ABC.js", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in identity.headers and identity.content == content
    refused = client.get("/assets/index-ABC.js", headers={"Accept-Encoding": "gzip;q=0, identity;q=1"})
    assert "content-encoding" not in refused.headers and refused.content == content
    assert "etag" not in compressed.headers and "etag" in identity.headers
    private = client.get("/api/mobile/task", headers={"Accept-Encoding": "gzip"})
    assert private.status_code == 401 and private.headers["cache-control"] == "no-store"
    assert "content-encoding" not in private.headers
    assert client.get("/assets/private_mobile.py").status_code == 404
    assert client.get("/api/v1/projects").status_code == 404


def test_official_package_is_digest_checked_before_installing_only_two_regular_files(mobile, tmp_path):
    import hashlib
    source = tmp_path / "package.tgz"
    with tarfile.open(source, "w:gz") as archive:
        for name in ("tailscale", "tailscaled", "extra"):
            info = tarfile.TarInfo("tailscale_1.104.7_amd64/" + name)
            info.size = len(name)
            archive.addfile(info, BytesIO(name.encode()))
    target = tmp_path / "binaries"
    target.mkdir()
    with pytest.raises(ValueError, match="checksum"):
        mobile.install_binaries(source, target, "amd64", "0" * 64)
    assert not list(target.iterdir())
    mobile.install_binaries(source, target, "amd64", hashlib.sha256(source.read_bytes()).hexdigest())
    assert sorted(p.name for p in target.iterdir()) == ["tailscale", "tailscaled"]


def test_private_daemon_state_and_cli_are_scoped_to_the_operator_session(mobile, tmp_path):
    td, up, serve = mobile.commands(tmp_path)
    assert "--tun=userspace-networking" in td and "--state=mem:" in td
    assert "--no-logs-no-support" in td
    assert "--accept-routes=false" in up and "--accept-dns=false" in up and "--ssh=false" in up
    assert "serve" in serve and "--https=443" in serve and serve[-1] == f"http://127.0.0.1:{mobile.GATEWAY_PORT}"
    flags = " ".join(str(x) for argv in (td, up, serve) for x in argv)
    for flag in ("funnel", "--advertise-routes", "--auth-key", "--advertise-exit-node", "--socks5-server", "--bg"):
        assert flag not in flags


def test_readiness_creates_no_tailnet_state_and_prohibits_business_port_collision(mobile, monkeypatch):
    monkeypatch.setattr(mobile, "landlock_version", lambda: 5)
    assert mobile.capabilities(8080) == {"mode":"operator_only", "landlock_abi":5, "direct_business_tcp_blocked":True,
                                         "automatic_join":False, "phone_path_verified":False}
    for port in (53, 443, mobile.GATEWAY_PORT):
        assert mobile.capabilities(port)["direct_business_tcp_blocked"] is False
    monkeypatch.setattr(mobile, "landlock_version", lambda: 3)
    assert mobile.capabilities(8080)["direct_business_tcp_blocked"] is False


def test_noninteractive_start_refuses_before_downloading_or_starting_any_process(mobile, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda:False)
    with pytest.raises(RuntimeError, match="private interactive terminal"):
        mobile.require_terminal()


def test_runtime_receipt_never_asserts_a_block_without_an_actual_socket_denial(mobile, monkeypatch):
    import subprocess
    monkeypatch.setattr(mobile, "landlock_version", lambda: 6)
    monkeypatch.setattr(mobile, "private_ram_available", lambda: True)
    def probe(args, **kwargs):
        assert args[-2:] == ["_probe_block", "8080"]
        return subprocess.CompletedProcess(args, 1)
    monkeypatch.setattr(subprocess, "run", probe)
    receipt = mobile.readiness(8080)
    assert receipt["direct_business_tcp_blocked"] is False
    assert receipt["mode"] == "operator_only" and receipt["automatic_join"] is False
    assert receipt["bounded_session_limit_seconds"] == 7200 and receipt["bounded_session_tmpfs"] is True


def test_bounded_lease_reports_only_foreground_https_for_the_isolated_loopback_app(mobile):
    good = {"TCP":{"443":{"HTTPS":True}}, "Web":{"device.example.ts.net:443":{"Handlers":{
        "/":{"Proxy":"http://127.0.0.1:19477"}}}}}
    assert mobile.LEASE_SECONDS == 7200
    assert mobile.serve_url({"Foreground":{"session":good}}) == "https://device.example.ts.net/mobile"
    for bad in ({}, {**good, "Web":{}}, {**good, "AllowFunnel":{"device.example.ts.net:443":True}},
                {**good, "TCP":{"443":{"HTTPS":True},"8443":{"HTTPS":True}}},
                {**good, "Web":{"device.example.ts.net:443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:8080"}}}}}):
        assert mobile.serve_url(bad) is None


def test_bounded_daemon_keeps_state_in_verified_memory_filesystem(mobile,tmp_path):
    mount = "7 1 0:7 / /dev/shm rw,nosuid,nodev - tmpfs shm rw"
    assert mobile.has_memory_state_mount(mount)
    assert not mobile.has_memory_state_mount(mount.replace("tmpfs","ext4"))
    assert not mobile.has_memory_state_mount(mount.replace("/dev/shm","/other"))
    ram = Path("/dev/shm/ceo-mobile-test")
    daemon,_,_ = mobile.commands(tmp_path,state_directory=ram)
    assert "--statedir="+str(ram) in daemon and "--state=mem:" in daemon
