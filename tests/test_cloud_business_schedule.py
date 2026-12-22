import importlib
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from services.control_plane.main import create_app
from services.control_plane.store import Store
from test_cloud_business_store import database_cluster, postgres


RELEASE = Path(__file__).resolve().parents[1] / "deploy/cloud-business"
BASE = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(RELEASE))
    module = importlib.import_module("cloud_window")
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "kernel.sqlite3"))
    monkeypatch.delenv("CEO_AGENT_DB_BACKEND", raising=False)
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "0")
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "reports"))
    client = TestClient(create_app())
    pid = client.post("/api/v1/projects", json={"title":"synthetic", "goal":"verify",
                      "metadata":{"fixture":"ceo-agent-cloud-business-v1"}}).json()["project_id"]
    task = client.post(f"/api/v1/projects/{pid}/plan", json={"tasks":[{"title":"fixture"}]}).json()["tasks"][0]
    return module, {"fixture":"ceo-agent-cloud-business-v1", "project_id":pid, "task_id":task["task_id"]}


def test_unarmed_or_foreign_projects_never_register_or_execute(window):
    mod, receipt = window
    db = Store()
    assert mod.prepare(db, receipt, None, BASE) is None
    assert db.list("schedules") == db.list("routines") == []
    with pytest.raises(ValueError):
        mod.prepare(db, receipt, "2026-11-18T08:59:59Z", BASE)
    with pytest.raises(ValueError):
        mod.prepare(db, receipt, "2026-11-18T10:00:00", BASE)
    with pytest.raises(ValueError):
        mod.prepare(db, dict(receipt, fixture="other"), "2026-11-18T10:00:00Z", BASE)
    assert not db.list("schedules")


def test_same_scheduled_instant_survives_restart_emits_one_internal_report(window):
    mod, receipt = window
    db = Store()
    due = BASE + timedelta(seconds=5)
    original = mod.prepare(db, receipt, due.isoformat(), BASE)
    assert original == mod.prepare(db, receipt, due.isoformat(), BASE)
    assert mod.poll(db, original, BASE, BASE, str(uuid4())) is None
    with pytest.raises(ValueError):
        mod.prepare(db, receipt, (due+timedelta(seconds=5)).isoformat(), BASE)
    restart = due + timedelta(seconds=2)
    restored = mod.prepare(Store(), receipt, None, restart)
    assert restored["schedule_id"] == original["schedule_id"]
    deployment = str(uuid4())
    result = mod.poll(db, restored, restart, restart, deployment)
    assert result["delivery"] == "suppressed" and result["trigger"] == "catch_up"
    assert result["scheduled_at"] == due.isoformat() and UUID(result["run_id"])
    assert result["report_sha256"] and result["fired_deployment_id"] == deployment
    replay = mod.poll(db, original, restart, restart, str(uuid4()))
    assert replay["run_id"] == result["run_id"] and replay["state"] == "recovered"
    for table in ("schedule_runs", "notifications", "outbox", "artifacts"):
        assert len(db.list(table, "project_id", receipt["project_id"])) == 1
    assert db.list("outbox")[0]["status"] == "SUPPRESSED" and db.list("outbox")[0]["attempt_count"] == 0
    assert db.list("notifications")[0]["status"] == "SUPPRESSED"


def test_new_bad_window_does_not_preempt_an_already_registered_window(window):
    mod, receipt = window
    db = Store()
    original = mod.prepare(db, receipt, (BASE + timedelta(hours=1)).isoformat(), BASE)
    recovered, reason = mod.restore_or_register(db, receipt, "999-not-a-window", BASE)
    assert recovered == original and reason == "invalid_window_request"


def test_private_postgres_timer_and_missed_window_use_independent_workers(postgres, tmp_path, monkeypatch):
    import psycopg
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "0")
    proof = tmp_path / "business.json"
    reports = tmp_path / "reports"
    deployment = str(uuid4())
    program = """
from datetime import datetime, timezone
import json, os, sys, time
from pathlib import Path
import cloud_window
from services.control_plane.store import Store
receipt = json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))
started = datetime.now(timezone.utc)
db = Store()
window = cloud_window.prepare(db, receipt, sys.argv[2] or None, started)
if sys.argv[3] == "arm":
    print(json.dumps({"pid": os.getpid(), **window}))
else:
    deadline = time.monotonic() + 18
    while time.monotonic() < deadline:
        result = cloud_window.poll(db, window, datetime.now(timezone.utc), started, sys.argv[4])
        if result:
            print(json.dumps({"pid": os.getpid(), **result}))
            break
        time.sleep(.15)
    else:
        raise TimeoutError("local report window")
"""

    def independent(at, mode, owner):
        allowed = ("SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "PATHEXT", "PGHOST", "PGPORT", "PGUSER",
                   "PGDATABASE", "PGPASSFILE", "TEMP", "TMP")
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        env.update(CEO_AGENT_DB_BACKEND="postgres", CEO_AGENT_ARTIFACTS=str(reports),
                   PYTHONPATH=os.pathsep.join((str(RELEASE), str(RELEASE.parents[1]))), PYTHONUTF8="1")
        data = subprocess.run([sys.executable, "-B", "-c", program, str(proof), at, mode, owner],
                              env=env, check=True, capture_output=True, timeout=30, encoding="utf-8")
        print(data.stdout.strip(), flush=True)
        return json.loads(data.stdout)

    def future():
        return (datetime.now(timezone.utc) + timedelta(seconds=5)).replace(microsecond=0)

    with postgres():
        with psycopg.connect(autocommit=True) as sql:
            sql.execute("CREATE DATABASE ceo_validation_business")
        monkeypatch.setenv("PGDATABASE", "ceo_validation_business")
        client = TestClient(create_app())
        pid = client.post("/api/v1/projects", json={"title":"cloud fixture","goal":"project scope",
                          "metadata":{"fixture":"ceo-agent-cloud-business-v1"}}).json()["project_id"]
        task = client.post(f"/api/v1/projects/{pid}/plan", json={"tasks":[{"title":"window trial"}]}).json()["tasks"][0]
        proof.write_text(json.dumps({"fixture":"ceo-agent-cloud-business-v1", "project_id":pid,
                                    "task_id":task["task_id"]}), encoding="utf-8")
        first = independent(future().isoformat(), "wait", deployment)
        assert first["trigger"] == "timer" and first["state"] == "fired"
        due = future()
        armed = independent(due.isoformat(), "arm", deployment)
    time.sleep(max(0, (due - datetime.now(timezone.utc)).total_seconds()) + .3)
    with postgres():
        replacement = str(uuid4())
        late = independent("", "wait", replacement)
        after = independent("", "wait", str(uuid4()))
        assert late["schedule_id"] == armed["schedule_id"] and late["trigger"] == "catch_up"
        assert late["scheduled_at"] == due.isoformat() and late["fired_deployment_id"] == replacement
        assert (late["run_id"], late["report_sha256"]) == (after["run_id"], after["report_sha256"])
        assert after["state"] == "recovered" and first["run_id"] != late["run_id"]
        db = Store()
        for table in ("schedules", "schedule_runs", "artifacts", "outbox", "notifications"):
            assert len(db.list(table, "project_id", pid)) == 2
        assert all(o["status"] == "SUPPRESSED" and o["attempt_count"] == 0 for o in db.list("outbox","project_id",pid))


def test_mobile_can_pair_before_exact_cloud_window_and_no_other_report(window, monkeypatch):
    from services.control_plane import mobile
    mod, receipt = window
    db = Store()
    task = receipt["task_id"]
    deployment = str(uuid4())
    when = [BASE]
    monkeypatch.setattr(mobile, "now", lambda: when[0])
    app = mobile.mount_mobile(create_app(), RELEASE, create_app().router.lifespan_context)
    client = TestClient(app)
    route = "/api/mobile/task/report"

    old_due = BASE + timedelta(seconds=5)
    earlier = mod.prepare(db, receipt, old_due.isoformat(), BASE)
    old = mod.poll(db, earlier, old_due, BASE, deployment)
    when[0] = old_due + timedelta(seconds=1)
    due = BASE + timedelta(minutes=1)
    target = mod.prepare(db, receipt, due.isoformat(), when[0])
    unrelated_project = str(uuid4())
    from packages.contracts.schemas import Task
    other = db.insert("tasks", Task(project_id=unrelated_project, node_id=str(uuid4()), title="other", description="other"))
    with pytest.raises(ValueError):
        mobile.issue(db, other["task_id"], report_window_id=target["schedule_id"])
    with pytest.raises(ValueError):
        mobile.issue(db, task, report_window_id=earlier["schedule_id"])
    with pytest.raises(ValueError):
        mobile.issue(db, task, report_window_id=target["schedule_id"], include_latest_report=True)
    code = mobile.issue(db, task, report_window_id=target["schedule_id"])
    paired = client.post("/api/mobile/pair", json={"code": code})
    assert paired.status_code == 200
    auth = {"X-Device-Token": paired.json()["token"]}
    assert not client.get("/api/mobile/task", headers=auth).json()["report_available"]
    pending = client.get(route, headers=auth)
    assert pending.status_code == 404 and old["run_id"] not in pending.text
    assert client.post("/api/mobile/pair", json={"code": code}).status_code == 401

    when[0] = due
    fired = mod.poll(db, target, due, BASE, deployment)
    assert fired["trigger"] == "timer" and fired["delivery"] == "suppressed"
    next_due = due + timedelta(seconds=1)
    later = mod.prepare(db, receipt, next_due.isoformat(), due)
    newer = mod.poll(db, later, next_due, BASE, deployment)
    assert newer["run_id"] != fired["run_id"]
    assert client.get("/api/mobile/task", headers=auth).json()["report_available"]
    report = client.get(route, headers=auth)
    assert report.status_code == 200 and report.headers["cache-control"] == "no-store"
    assert report.json()["run_id"] == fired["run_id"]
    assert report.json()["sha256"] == fired["report_sha256"]
    assert old["run_id"] not in report.text and newer["run_id"] not in report.text
    when[0] += timedelta(hours=2)
    assert client.get(route, headers=auth).status_code == 401
