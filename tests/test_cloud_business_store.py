import os
import shutil
import socket
import subprocess
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.control_plane.domain import DomainError
from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture(scope="module")
def database_cluster(tmp_path_factory):
    # Every test run owns its database, even when the parent has cloud credentials.
    system = shutil.which("initdb")
    package = find_spec("pgserver")
    if not system and package is None:
        pytest.fail("Install PostgreSQL server tools or the pgserver test wheel.")
    binaries = Path(system).parent if system else Path(package.origin).parent / "pginstall/bin"
    suffix = ".exe" if os.name == "nt" else ""
    directory = tmp_path_factory.mktemp("business-postgres")
    data = directory / "pgdata"
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT") if k in os.environ}
    env.update(HOME=str(directory), USERPROFILE=str(directory), TEMP=str(directory), TMP=str(directory),
               LANG="C", LC_ALL="C")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def command(name, *args):
        with (directory / "commands.log").open("ab") as output:
            subprocess.run([str(binaries / (name + suffix)), *args], cwd=directory, env=env,
                           stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, check=True, timeout=45)

    command("initdb", "-D", str(data), "-A", "trust", "-U", "ceo_test", "--encoding=UTF8", "--no-locale")
    (data / "postgresql.auto.conf").write_text("unix_socket_directories = ''\n", encoding="ascii")

    @contextmanager
    def running():
        command("pg_ctl", "-D", str(data), "-l", str(directory / "server.log"), "-w", "start",
                "-o", f"-h 127.0.0.1 -p {port}")
        try:
            yield
        finally:
            command("pg_ctl", "-D", str(data), "-w", "-m", "fast", "stop")

    return {"PGHOST": "127.0.0.1", "PGPORT": str(port), "PGUSER": "ceo_test", "PGDATABASE": "postgres",
            "PGPASSFILE": str(directory / "no-password-file")}, running


@pytest.fixture
def postgres(database_cluster, tmp_path, monkeypatch):
    env, running = database_cluster
    for name in list(os.environ):
        if name.startswith("PG"):
            monkeypatch.delenv(name)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "must-not-create.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "postgres")
    monkeypatch.setenv("CEO_AGENT_BACKUPS", str(tmp_path / "no-backups"))
    return running


def test_project_plan_and_events_survive_server_restart(postgres, tmp_path):
    with postgres(), TestClient(create_app()) as api:
        assert api.get("/api/v1/system/status").json()["database"] == "postgres"
        response = api.post("/api/v1/projects", json={"title": "Synthetic validation", "goal": "保留合成任务"})
        assert response.status_code == 201
        project = response.json()["project_id"]
        plan = api.post(f"/api/v1/projects/{project}/plan", json={"tasks": [
            {"title": "Persist this business task", "description": "Synthetic task."}]})
        assert plan.status_code in (200, 201)
        task = plan.json()["tasks"][0]
        before = Store().events(project)
        assert len(before["items"]) >= 2
        assert api.post("/api/v1/system/backups").status_code == 501
        assert api.post("/api/v1/system/backups/synthetic/restore-drill").status_code == 501
    with postgres(), TestClient(create_app()) as api:
        assert api.get(f"/api/v1/projects/{project}").json()["goal"] == "保留合成任务"
        assert api.get(f"/api/v1/projects/{project}/tasks").json() == [task]
        assert Store().events(project) == before
        assert not (tmp_path / "must-not-create.sqlite3").exists()


def test_postgres_dedupe_transactions_and_fencing(postgres):
    from concurrent.futures import ThreadPoolExecutor
    with postgres():
        db = Store()
        assert db.backend == "postgres" and db.path is None
        with pytest.raises(RuntimeError):
            with db.transaction():
                db.insert("projects", {"project_id": "rolled-back"})
                raise RuntimeError("rollback")
        with pytest.raises(KeyError):
            db.get("projects", "rolled-back")
        def write(_):
            return Store().insert("outbox", {"dedupe_key": "one-multiwriter", "title": "one"})["outbox_id"]
        with ThreadPoolExecutor(max_workers=4) as writers:
            assert len(set(writers.map(write, range(4)))) == 1
        with pytest.raises(DomainError, match="different content"):
            db.insert("outbox", {"dedupe_key": "one-multiwriter", "title": "two"})
        item = db.insert("settings", {"setting_id": "pg-version", "enabled": True})
        assert db.update("settings", item["setting_id"], {"enabled": False}, 1)["version"] == 2
        with pytest.raises(DomainError, match="version"):
            db.update("settings", item["setting_id"], {"enabled": True}, 1)
        assert db.list("settings", "enabled", False)[0]["setting_id"] == "pg-version"
        assert db.event("one", "VALIDATED", {}, "pg-event") == db.event("one", "VALIDATED", {}, "pg-event")
        with pytest.raises(DomainError, match="different content"):
            db.event("one", "VALIDATED", {"change": True}, "pg-event")


def test_unknown_database_backend_cannot_silently_use_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "postgrse")
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "unexpected.sqlite3"))
    with pytest.raises(ValueError, match="backend"):
        Store()
    assert not (tmp_path / "unexpected.sqlite3").exists()
    assert Store(tmp_path / "explicit.sqlite3").backend == "sqlite"


def test_replay_does_not_consume_a_local_event_cursor(tmp_path):
    store = Store(tmp_path / "legacy.sqlite3")
    original = store.event("p", "CREATED", {}, "event-1")
    assert store.event("p", "CREATED", {}, "event-1") == original
    assert store.event("p", "UPDATED", {}, "event-2")["cursor"] == original["cursor"] + 1


def test_competing_transactions_keep_read_modify_write_consistent(postgres):
    import time
    from concurrent.futures import ThreadPoolExecutor

    with postgres():
        db = Store()
        db.insert("settings", {"setting_id": "counter", "count": 0})

        def increment(_):
            client = Store()
            with client.transaction():
                current = client.get("settings", "counter")
                time.sleep(0.02)
                current["count"] += 1
                client.put("settings", current)

        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(increment, range(8)))
        assert db.get("settings", "counter")["count"] == 8
