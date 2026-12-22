from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import subprocess
import sys
import sysconfig

import pytest
from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "deploy" / "cloud-business"


def load(name):
    spec = spec_from_file_location(name, RELEASE / f"{name}.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_business_routes_ship_and_the_normal_device_gate_is_active(monkeypatch):
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "0")
    app = load("business_server").validation_app()
    paths = {(method, route.path) for route in app.routes for method in route.methods}
    assert paths == {
        ("GET", "/health"),
        ("POST", "/api/v1/projects"), ("GET", "/api/v1/projects/{project_id}"),
        ("POST", "/api/v1/projects/{project_id}/plan"), ("GET", "/api/v1/projects/{project_id}/tasks"),
        ("GET", "/api/v1/tasks/{task_id}"),
    }
    client = TestClient(app)
    assert client.post("/api/v1/projects", json={"title": "synthetic", "goal": "verify"}).status_code == 401
    assert client.post("/api/v1/identity/devices", json={"name": "test"}).status_code == 404
    assert client.get("/health").status_code == 200


def test_release_requires_real_postgres_before_accepting_connections(monkeypatch):
    module = load("business_server")
    monkeypatch.delenv("CEO_AGENT_DB_BACKEND", raising=False)
    monkeypatch.setattr(module, "Store", lambda: pytest.fail("SQLite was opened"))
    with pytest.raises(RuntimeError, match="postgres"):
        module.validate_storage()
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "postgres")
    monkeypatch.setattr(module, "Store", lambda: type("LegacyStore", (), {"backend": "sqlite"})())
    with pytest.raises(RuntimeError, match="postgres"):
        module.validate_storage()


def test_validation_device_gate_is_scoped_to_its_application(tmp_path, monkeypatch):
    from services.control_plane.main import create_app
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "0")
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "isolated.sqlite3"))
    local = TestClient(create_app())
    private = TestClient(load("business_server").validation_app())
    endpoint = "/api/v1/projects"
    goal = {"title": "isolated test", "goal": "check scopes"}
    assert local.post(endpoint, json=goal).status_code == 201
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "0")
    assert private.post(endpoint, json=goal).status_code == 401


def test_mobile_readiness_compares_served_bytes_and_requires_private_task(tmp_path):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    import hashlib

    verifier = load("verify_business")
    index = tmp_path / "index.html"
    index.write_bytes(b"<title>synthetic mobile page</title>")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/mobile":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<title>synthetic mobile page</title>")
            else:
                self.send_response(self.server.task_status)
                self.end_headers()

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.task_status = 401
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = verifier.mobile_readiness(server.server_port, index)
            assert result == {"page_http": 200, "anonymous_task_http": 401,
                              "page_sha256": hashlib.sha256(index.read_bytes()).hexdigest()}
            server.task_status = 200
            with pytest.raises(ValueError, match="authentication"):
                verifier.mobile_readiness(server.server_port, index)
            index.write_bytes(b"other page")
            with pytest.raises(ValueError, match="content"):
                verifier.mobile_readiness(server.server_port, index)
        finally:
            server.shutdown()
            thread.join()


def test_staging_packages_only_application_source_and_pinned_release_files(tmp_path):
    staging = tmp_path / "source"
    load("package").stage(staging)
    assert (staging / "services/control_plane/main.py").read_bytes() == (ROOT / "services/control_plane/main.py").read_bytes()
    assert (staging / "business_server.py").read_bytes() == (RELEASE / "business_server.py").read_bytes()
    assert (staging / "verify_business.py").read_bytes() == (RELEASE / "verify_business.py").read_bytes()
    for component in ("offsite_daily.py", "offsite_object.py", "pg_recovery.py"):
        assert (staging / component).read_bytes() == (RELEASE / component).read_bytes()
    assert (staging / "Dockerfile").exists() and (staging / "railway.toml").exists()
    assert "psycopg[binary]==" in (staging / "requirements.txt").read_text()
    for file in staging.rglob("*"):
        if file.is_file() and file.parent != staging:
            assert file.suffix == ".py"
            assert file.relative_to(staging).parts[0] in ("adapters", "services", "packages")
    env = {
        "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
        "CEO_AGENT_DB": str(tmp_path / "synthetic.sqlite3"), "CEO_AGENT_DB_BACKEND": "sqlite",
    }
    if "SystemRoot" in os.environ:
        env["SystemRoot"] = os.environ["SystemRoot"]
    subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c",
         "from pathlib import Path\n"
         "import sys\n"
         "sys.path[:0] = [str(Path.cwd()), *sys.argv[1:]]\n"
         "from business_server import Store, validation_app\n"
         "assert validation_app().openapi()['paths']['/api/v1/projects']['post']\n"
         "assert Store().list('projects') == []\n",
         sysconfig.get_path("purelib"), sysconfig.get_path("platlib")],
        cwd=staging, env=env, check=True, timeout=30,
    )
    with pytest.raises(FileExistsError):
        load("package").stage(staging)


def test_new_local_python_file_is_not_implicitly_part_of_the_upload(tmp_path, monkeypatch):
    pack = load("package")
    checkout = tmp_path / "checkout"
    pack.stage(checkout)
    extra = Path("services/control_plane/developer_local_config.py")
    (checkout / extra).write_text("local_setting = 'synthetic'", encoding="utf-8")
    monkeypatch.setattr(pack, "ROOT", checkout)
    uploaded = tmp_path / "uploaded"
    pack.stage(uploaded)
    assert not (uploaded / extra).exists()


def test_explicit_frontend_packages_only_index_referenced_assets(tmp_path, monkeypatch):
    pack = load("package")
    checkout = tmp_path / "checkout"
    pack.stage(checkout)
    (checkout / "services/control_plane/mobile.py").write_text("# synthetic module", encoding="utf-8")
    dist = checkout / "apps/web/dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text('<script type="module" src="/assets/index-AB12.js"></script>'
                                     '<link rel="stylesheet" href="/assets/index-B3.css">', encoding="utf-8")
    for name in ("icon.svg", "manifest.webmanifest", "sw.js", "assets/index-AB12.js", "assets/index-B3.css",
                 "assets/index-OLD.js", "assets/index-AB12.js.map", "unrelated.txt"):
        (dist / name).write_text("synthetic", encoding="utf-8")
    monkeypatch.setattr(pack, "ROOT", checkout)
    uploaded = tmp_path / "uploaded"
    pack.stage(uploaded, frontend_dir=dist)
    shaped = {item.relative_to(uploaded / "web").as_posix() for item in (uploaded / "web").rglob("*") if item.is_file()}
    assert shaped == {"index.html","manifest.webmanifest","icon.svg","sw.js","assets/index-AB12.js","assets/index-B3.css"}
    assert (uploaded / "services/control_plane/mobile.py").is_file()


def test_repeated_writes_and_reads_reuse_the_same_project_and_task(tmp_path, monkeypatch):
    from services.control_plane.store import Store
    check = load("verify_business")
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "fixture.sqlite3"))
    monkeypatch.delenv("CEO_AGENT_DB_BACKEND", raising=False)
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "1")
    client = TestClient(load("business_server").validation_app())
    db = Store()
    receipt = tmp_path / "business.json"
    with check.fixture_device(db) as credential:
        def request(method, path, body=None):
            res = client.request(method, path, json=body, headers={"X-Device-Token": credential})
            res.raise_for_status()
            return res.json()

        with pytest.raises(FileNotFoundError):
            check.verify(db, request, "read", receipt)
        first = check.verify(db, request, "write", receipt)
        second = check.verify(db, request, "write", receipt)
        after_restart = check.verify(db, request, "read", receipt)
        assert first["created_project"] and first["created_plan"]
        assert not second["created_project"] and not second["created_plan"]
        assert first["project_id"] == after_restart["project_id"] == second["project_id"]
        assert first["task_id"] == after_restart["task_id"] == second["task_id"]
        assert len(db.list("projects")) == len(db.list("tasks")) == 1
    device, = db.list("devices")
    assert device["status"] == "REVOKED"


def test_volume_profile_requires_named_validation_environment_and_actual_mount():
    volume = load("volume_server")
    deployment = "f3bf4038-8ace-44dc-b7b4-541001115451"
    env = dict(volume.TARGET, RAILWAY_DEPLOYMENT_ID=deployment)
    mount = "22 17 0:75 / /var/lib/ceo-validation rw - ext4 /dev/vdb rw\n"
    assert volume.check_target(env, mount) == deployment
    for key in volume.TARGET:
        with pytest.raises(ValueError):
            volume.check_target(dict(env, **{key: "unrelated"}), mount)
    with pytest.raises(ValueError):
        volume.check_target(env, mount.replace("/var/lib/ceo-validation ", "/var/lib/ceo-validation-other "))
    with pytest.raises(ValueError):
        volume.check_target(dict(env, RAILWAY_DEPLOYMENT_ID="not-an-id"), mount)


def test_durable_origin_is_the_project_creator_not_the_latest_observer(tmp_path, monkeypatch):
    from services.control_plane.store import Store
    verify = load("verify_business")
    monkeypatch.delenv("CEO_AGENT_DB_BACKEND", raising=False)
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "origin.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "1")
    db = Store()
    client = TestClient(load("business_server").validation_app())
    original = "d2082bb8-a5dc-4d72-99a7-ffa9bcd6164c"
    replacement = "bc006109-0e5f-4e29-a786-4adbe7573e02"
    with verify.fixture_device(db) as credential:
        def request(method, path, body=None):
            result = client.request(method, path, json=body, headers={"X-Device-Token": credential})
            result.raise_for_status()
            return result.json()

        receipt = tmp_path / "write.json"
        first = verify.verify(db, request, "write", receipt, original)
        second = verify.verify(db, request, "read", receipt, replacement)
        recovered = verify.verify(db, request, "write", tmp_path / "recovered.json", replacement)
        assert first["first_deployment_id"] == second["first_deployment_id"] == recovered["first_deployment_id"] == original
        assert not recovered["created_project"]
