from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from packages.contracts.schemas import Project, Task, now
from services.control_plane import mobile
from services.control_plane.store import Store


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "synthetic.sqlite3"))
    monkeypatch.delenv("CEO_AGENT_DB_BACKEND", raising=False)
    db = Store()
    task = db.insert("tasks", Task(project_id=str(uuid4()), node_id=str(uuid4()),
                                   title="指定任务", description="请核对这份合成任务"))
    other = db.insert("tasks", Task(project_id=str(uuid4()), node_id=str(uuid4()),
                                    title="另一项任务", description="另一项目"))
    spec = spec_from_file_location("business_server", ROOT / "deploy/cloud-business/business_server.py")
    server = module_from_spec(spec)
    spec.loader.exec_module(server)
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<title>CEO</title>")
    return db, task, other, lambda: TestClient(server.validation_app(web_dir=web))


def test_redeem_once_and_limit_device_to_its_assigned_task(setup):
    db, task, other, start = setup
    code = mobile.issue(db, task["task_id"])
    client = start()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: client.post("/api/mobile/pair", json={"code": code}), range(2)))
    assert sorted(r.status_code for r in results) == [200, 401]
    response = next(r for r in results if r.status_code == 200)
    device = response.json()
    assert response.headers["cache-control"] == "no-store"
    headers = {"X-Device-Token": device["token"]}
    read = client.get("/api/mobile/task", headers=headers)
    assert read.json()["task"]["task_id"] == task["task_id"]
    assert read.headers["etag"] == read.json()["etag"]
    assert read.headers["cache-control"] == "no-store"
    assert read.json()["confirmation"] is None
    assert client.get("/api/mobile/task").status_code == 401
    assert client.post("/api/v1/projects", headers=headers, json={"title": "x", "goal": "y"}).status_code == 401
    assert client.get("/api/v1/tasks/" + other["task_id"], headers=headers).status_code == 401
    assert client.post("/api/v1/identity/devices", json={"name": "anonymous"}).status_code == 404
    assert client.get("/api/mobile/task/" + other["task_id"], headers=headers).status_code in {401, 404}
    assert code not in json.dumps(db.list("settings"))
    assert device["token"] not in json.dumps(db.list("settings"))
    assert not db.list("devices")
    assert client.get("/mobile").status_code == 200
    assert client.get("/briefing").url.path == "/mobile"
    mobile.revoke(db, device["device_id"])
    assert client.get("/api/mobile/task", headers=headers).status_code == 401


def test_stale_content_replay_and_confirmation_survive_restart(setup):
    db, task, _, start = setup
    client = start()
    token = client.post("/api/mobile/pair", json={"code": mobile.issue(db, task["task_id"])}).json()["token"]
    auth = {"X-Device-Token": token}
    path = "/api/mobile/task"
    current = client.get(path, headers=auth).json()
    key = str(uuid4())
    confirm = {**auth, "If-Match": current["etag"], "Idempotency-Key": key}
    assert client.post(path + "/confirm", headers=auth).status_code == 428
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: client.post(path + "/confirm", headers=confirm), range(2)))
    assert all(r.status_code == 200 for r in replies)
    receipt = replies[0].json()
    assert replies[1].json() == receipt
    assert receipt["task_id"] == task["task_id"] and receipt["etag"] == current["etag"]
    assert client.post(path + "/confirm", headers={**confirm, "Idempotency-Key": str(uuid4())}).json() == receipt
    assert start().get(path, headers=auth).json()["confirmation"] == receipt
    assert db.get("tasks", task["task_id"]) == task
    db.update("tasks", task["task_id"], {"description": "新内容"})
    changed = client.get(path, headers=auth).json()
    assert changed["confirmation"] is None and changed["etag"] != current["etag"]
    assert client.post(path + "/confirm", headers={**confirm, "Idempotency-Key": str(uuid4())}).status_code == 412
    assert client.post(path + "/confirm", headers={**confirm, "If-Match": changed["etag"]}).status_code == 409
    assert client.post(path + "/confirm", headers={**auth, "If-Match": changed["etag"],
                                                  "Idempotency-Key": str(uuid4())}).json()["receipt_id"] != receipt["receipt_id"]


def test_expiration_and_private_static_files(setup, monkeypatch):
    db, task, _, start = setup
    with pytest.raises(KeyError):
        mobile.issue(db, str(uuid4()))
    code = mobile.issue(db, task["task_id"])
    instant = now()
    monkeypatch.setattr(mobile, "now", lambda: instant + timedelta(minutes=11))
    client = start()
    assert client.post("/api/mobile/pair", json={"code": code}).status_code == 401
    new_code = mobile.issue(db, task["task_id"])
    assert client.post("/api/mobile/pair", json={"code": new_code, "task_id": str(uuid4())}).status_code == 422
    reply = client.post("/api/mobile/pair", json={"code": new_code})
    token = reply.json()["token"]
    monkeypatch.setattr(mobile, "now", lambda: instant + timedelta(days=2))
    assert client.get("/api/mobile/task", headers={"X-Device-Token": token}).status_code == 401
    denied = client.post("/api/mobile/pair", json={"code": code * 10})
    assert denied.status_code == 422 and code not in denied.text
    assert client.get("/business_server.py").status_code in {401, 404}


def test_only_explicitly_paired_report_can_be_read_and_bytes_are_verified(setup, tmp_path, monkeypatch):
    from services.control_plane.routines import execute_schedule
    db, task, other, start = setup
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "reports"))
    for item in (task, other):
        db.insert("projects", Project(project_id=item["project_id"], title="报告测试", goal="核对配对范围",
                                      status="ACTIVE"))
    def make_report(task):
        routine = db.insert("routines", {"project_id": task["project_id"], "owner_node_id": task["node_id"], "enabled": True})
        schedule = db.insert("schedules", {"project_id": task["project_id"], "routine_id": routine["routine_id"],
            "enabled": True, "quiet_hours": {"enabled": False}, "timezone": "UTC"})
        return execute_schedule(schedule["schedule_id"], None, str(uuid4()))
    client = start()
    url = "/api/mobile/task/report"
    assert client.get(url).status_code == 401
    def pair(code):
        return {"X-Device-Token": client.post("/api/mobile/pair", json={"code": code}).json()["token"]}
    basic = pair(mobile.issue(db, task["task_id"]))
    assert client.get(url, headers=basic).status_code == 403
    own = make_report(task)
    code = mobile.issue(db, task["task_id"], include_latest_report=True)
    newer, unrelated = make_report(task), make_report(other)
    auth = pair(code)
    assert client.get("/api/mobile/task", headers=auth).json()["report_available"]
    response = client.get(url, headers=auth)
    result = response.json()
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert result["run_id"] == own["run_id"] and result["artifact_id"] == own["artifact_id"]
    assert result["tasks"] == 1 and result["review_note"] == "未经人工抽验"
    assert all(r["run_id"] not in response.text for r in (newer, unrelated))
    artifact = db.get("artifacts", own["artifact_id"])
    assert result["sha256"] == artifact["sha256"]
    assert "storage_path" not in result and "token" not in result
    path = Path(artifact["storage_path"])
    path.write_bytes(b"changed")
    assert client.get(url, headers=auth).status_code == 409
    mobile.revoke(db, auth["X-Device-Token"].split(".")[0])
    assert client.get(url, headers=auth).status_code == 401
