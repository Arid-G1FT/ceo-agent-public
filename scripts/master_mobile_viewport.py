"""Verify the production PWA at phone dimensions with a disposable local database."""
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import time
from uuid import UUID, uuid4

import uvicorn


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from services.control_plane.mobile import issue, revoke
from services.control_plane.routines import execute_schedule
from services.control_plane.store import Store


def release_module(name):
    spec = spec_from_file_location(name, ROOT / "deploy/cloud-business" / (name + ".py"))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(destination):
    destination = destination.resolve()
    if not destination.is_relative_to(ROOT / "evidence/v2/kernel") or destination.exists():
        raise ValueError("choose a fresh evidence directory under evidence/v2/kernel")
    destination.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=destination) as scratch:
        os.environ["CEO_AGENT_DB_BACKEND"] = "sqlite"
        os.environ["CEO_AGENT_DB"] = str(Path(scratch) / "local.sqlite3")
        os.environ["CEO_AGENT_ARTIFACTS"] = str(Path(scratch) / "reports")
        build = ROOT / "apps/web/dist"
        if not (build / "index.html").is_file():
            raise RuntimeError("build the production PWA before running this check")
        app = release_module("business_server").validation_app(web_dir=build)
        # This isolated viewport run uses SQLite. Railway validates PostgreSQL in its own lifespan.
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, log_level="error"))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started and thread.is_alive() and time.monotonic() < deadline:
                    time.sleep(0.05)
                if not server.started:
                    raise RuntimeError("local application did not start")
                db = Store()
                business = release_module("verify_business")
                with business.fixture_device(db) as principal:
                    def request(method, path, body=None):
                        status, result = business.http(port, principal, method, path, body)
                        if status not in (200, 201):
                            raise RuntimeError(f"application returned {status}")
                        return result
                    baseline = business.verify(db, request, "write", Path(scratch) / "business.json")
                task = db.get("tasks", baseline["task_id"])
                routine = db.insert("routines", {"project_id": task["project_id"], "owner_node_id": task["node_id"], "enabled": True})
                schedule = db.insert("schedules", {"project_id": task["project_id"], "routine_id": routine["routine_id"],
                                     "enabled": True, "timezone": "UTC", "quiet_hours": {"enabled": False}})
                run = execute_schedule(schedule["schedule_id"], None, str(uuid4()))
                report_digest = db.get("artifacts", run["artifact_id"])["sha256"]
                payload = {"url": f"http://127.0.0.1:{port}", "title": task["title"],
                           "reportSha256": report_digest, "code": issue(db, task["task_id"], include_latest_report=True),
                           "screenshot": str(destination / "confirmed.png")}
                result = subprocess.run(["node", "e2e/mobile-viewport.mjs"], cwd=ROOT / "apps/web",
                                        input=json.dumps(payload), encoding="utf-8", capture_output=True, timeout=65)
                if result.returncode:
                    safe_stage = next((s for s in result.stderr.splitlines() if s.startswith("Mobile viewport validation failed while ")), None)
                    raise RuntimeError(safe_stage or "Mobile viewport browser failed to launch or finish")
                observed = json.loads(result.stdout)
                receipt_id = str(UUID(observed["receipt"]))
                saved = [item["receipt"] for item in db.list("settings") if "receipt" in item]
                if (len(saved) != 1 or saved[0]["receipt_id"] != receipt_id or saved[0]["task_id"] != task["task_id"]
                        or db.get("tasks", task["task_id"]) != task):
                    raise RuntimeError("stored acknowledgement or task did not match the browser")
                revoke(db, saved[0]["device_id"])
                report = {**observed, "task_id": task["task_id"], "task_status_after": task["status"],
                          "device_revoked_after_test": True, "database": "isolated local SQLite",
                          "environment": "local production build, Chromium mobile viewport",
                          "physical_device": False, "review_note": "未经人工抽验"}
                (destination / "result.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                print(json.dumps(report, ensure_ascii=False))
            finally:
                server.should_exit = True
                thread.join(8)
                if thread.is_alive():
                    raise RuntimeError("local test server did not stop")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
