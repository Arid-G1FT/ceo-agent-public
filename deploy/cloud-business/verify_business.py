"""Write or reread one synthetic business task in the dedicated validation database."""
import argparse
from contextlib import contextmanager
from datetime import timedelta
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
from uuid import UUID, NAMESPACE_URL, uuid5

from packages.contracts.schemas import now
from services.control_plane.foundation import token_hash
from services.control_plane.store import Store


DATABASE = "ceo_validation_business"
FIXTURE = "ceo-agent-cloud-business-v1"
TITLE = "Private cloud business acceptance"
GOAL = "Persist and recover a synthetic project and its task."
TASK = "Read the synthetic private-cloud task"


@contextmanager
def fixture_device(store):
    """One scoped test principal, serialized by the database lock held by the CLI."""
    device_id = str(uuid5(NAMESPACE_URL, FIXTURE + "/device"))
    credential = secrets.token_urlsafe(32)
    record = {"name": FIXTURE, "owner_id": FIXTURE, "platform": "validation-cli",
              "token_hash": token_hash(credential), "status": "ACTIVE",
              "session_expires_at": (now() + timedelta(minutes=2)).isoformat()}
    try:
        old = store.get("devices", device_id)
    except KeyError:
        store.insert("devices", {"device_id": device_id, **record})
    else:
        if old.get("owner_id") != FIXTURE or old.get("name") != FIXTURE:
            raise RuntimeError("unexpected fixture principal")
        store.update("devices", device_id, record)
    try:
        yield credential
    finally:
        store.update("devices", device_id, {"status": "REVOKED"})


def verify(store, request, mode, receipt, deployment=None):
    expected = None
    if receipt.exists() or mode == "read":
        expected = json.loads(receipt.read_text(encoding="utf-8"))
        if expected.get("fixture") != FIXTURE:
            raise ValueError("unrecognized receipt")
    created_project = created_plan = False
    if expected is not None:
        project_id = str(UUID(expected["project_id"]))
    else:
        matches = [row for row in store.list("projects") if row.get("metadata", {}).get("fixture") == FIXTURE]
        if len(matches) > 1:
            raise ValueError("duplicate validation projects")
        if matches:
            project_id = matches[0]["project_id"]
        else:
            metadata = {"fixture": FIXTURE}
            if deployment:
                metadata["first_deployment_id"] = str(UUID(deployment))
            project = request("POST", "/api/v1/projects", {"title": TITLE, "goal": GOAL, "metadata": metadata})
            project_id = project["project_id"]
            created_project = True
    base = f"/api/v1/projects/{UUID(project_id)}"
    project = request("GET", base)
    if (project["project_id"] != project_id or project.get("metadata", {}).get("fixture") != FIXTURE
            or project["goal"] != GOAL or project["title"] != TITLE):
        raise ValueError("project receipt mismatch")
    tasks = request("GET", base + "/tasks")
    if not tasks and mode == "write" and expected is None:
        request("POST", base + "/plan", {"tasks": [{"title": TASK, "description": GOAL}]})
        created_plan = True
        tasks = request("GET", base + "/tasks")
    if len(tasks) != 1:
        raise ValueError("expected exactly one planned task")
    task = request("GET", "/api/v1/tasks/" + str(UUID(tasks[0]["task_id"])))
    if (task != tasks[0] or task["project_id"] != project_id or task["title"] != TASK
            or task["description"] != GOAL or task["status"] != "READY"):
        raise ValueError("task receipt mismatch")
    if request("GET", base)["status"] != "ACTIVE":
        raise ValueError("project plan was not committed")
    observed = {"fixture": FIXTURE, "project_id": project_id, "task_id": task["task_id"]}
    if deployment:
        observed["first_deployment_id"] = str(UUID(project["metadata"]["first_deployment_id"]))
    if expected is not None and expected != observed:
        raise ValueError("persisted business records differ from the prior receipt")
    if expected is None:
        temp = receipt.with_name(receipt.name + ".tmp")
        temp.write_text(json.dumps(observed, sort_keys=True) + "\n", encoding="utf-8")
        temp.replace(receipt)
    return {**observed, "created_project": created_project, "created_plan": created_plan}


def http(port, credential, method, path, body=None):
    headers = {"Content-Type": "application/json"}
    if credential:
        headers["X-Device-Token"] = credential
    connection = HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        connection.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = connection.getresponse()
        if response.status not in (200, 201):
            return response.status, None
        return response.status, json.load(response)
    finally:
        connection.close()


def mobile_readiness(port, index):
    expected = index.read_bytes()
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", "/mobile")
        page = connection.getresponse()
        if page.status != 200 or page.read(len(expected) + 1) != expected:
            raise ValueError("mobile page content differs from release")
    finally:
        connection.close()
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", "/api/mobile/task")
        if connection.getresponse().status != 401:
            raise ValueError("mobile task authentication missing")
    finally:
        connection.close()
    return {"page_http": 200, "anonymous_task_http": 401, "page_sha256": sha256(expected).hexdigest()}


def main():
    import psycopg
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("write", "read"))
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8080)))
    args = parser.parse_args()
    if os.getenv("CEO_AGENT_DB_BACKEND") != "postgres" or os.getenv("PGDATABASE") != DATABASE:
        raise RuntimeError("expected the dedicated postgres validation database")
    with psycopg.connect(connect_timeout=5) as lock:
        if lock.info.dbname != DATABASE:
            raise RuntimeError("connected to an unexpected database")
        lock.execute("SELECT pg_advisory_xact_lock(%s, %s)", (167758901, 1))
        store = Store()
        if getattr(store, "backend", None) != "postgres":
            raise RuntimeError("postgres backend is required")
        if http(args.port, None, "GET", "/api/v1/projects/unauthenticated-check")[0] != 401:
            raise RuntimeError("expected device authentication")
        with fixture_device(store) as credential:
            def request(method, path, body=None):
                status, data = http(args.port, credential, method, path, body)
                if status not in (200, 201):
                    raise RuntimeError(f"business route returned HTTP {status}")
                return data

            result = verify(store, request, args.mode, args.receipt, os.environ.get("RAILWAY_DEPLOYMENT_ID"))
    print(json.dumps({**result, "mode": args.mode, "anonymous_http": 401, "database": "postgres",
                      "review_note": "未经人工抽验"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
