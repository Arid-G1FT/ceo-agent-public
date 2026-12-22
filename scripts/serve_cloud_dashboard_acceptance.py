"""Serve a staged dashboard with synthetic records on loopback for browser acceptance."""

import argparse
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
from urllib.parse import parse_qs


ROOT = Path(__file__).resolve().parents[1]
OWNER_KEY = "local-dashboard-fixture-owner-v1"  # Public fixture value. Never deploy it.
FIXTURE_KIND = "cloud-dashboard-acceptance-fixture/v1"
PROJECT_TITLE = "云工作台本地验收项目"
DISCONNECT_SIGNAL = "sse-disconnect.request"
SSE_TRACE = "sse-trace.jsonl"


def trace_streams(app, scratch):
    connection_count = 0
    signal = scratch / DISCONNECT_SIGNAL

    def cursor_number(value):
        return int(value) if value.isascii() and value.isdigit() and len(value) <= 19 else None

    def record(entry):
        with (scratch / SSE_TRACE).open("a", encoding="utf-8") as output:
            output.write(json.dumps(entry) + "\n")

    async def traced(scope, receive, send):
        nonlocal connection_count
        if (scope["type"], scope.get("method"), scope.get("path")) != ("http", "GET", "/dashboard/api/events"):
            await app(scope, receive, send)
            return

        query = parse_qs(scope.get("query_string", b"").decode("ascii", errors="ignore"))
        after = cursor_number(query.get("after", ["0"])[0])
        connection = None
        last_cursor = after
        ended = asyncio.Event()

        async def upstream_receive():
            if ended.is_set():
                return {"type": "http.disconnect"}
            incoming = asyncio.create_task(receive())
            closed = asyncio.create_task(ended.wait())
            try:
                done, _ = await asyncio.wait((incoming, closed), return_when=asyncio.FIRST_COMPLETED)
                return {"type": "http.disconnect"} if closed in done else incoming.result()
            finally:
                incoming.cancel()
                closed.cancel()

        async def downstream_send(message):
            nonlocal connection_count, connection, last_cursor
            if ended.is_set():
                return
            if message["type"] == "http.response.start" and message["status"] == 200:
                connection_count += 1
                connection = connection_count
                record({"kind": "sse_get", "connection": connection, "after": after})
            if connection is not None and message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if chunk.startswith(b"id: "):
                    value = cursor_number(chunk.split(b"\n", 1)[0][4:].decode("ascii", errors="ignore"))
                    if value is not None:
                        last_cursor = value
                if chunk.startswith(b": keepalive\n"):
                    try:
                        signal.unlink()
                    except FileNotFoundError:
                        pass
                    else:
                        await send({"type": "http.response.body", "body": b"", "more_body": False})
                        ended.set()
                        record({"kind": "sse_ended", "connection": connection, "after": after,
                                "last_cursor": last_cursor, "reason": "fixture_signal"})
                        return
            await send(message)

        await app(scope, upstream_receive, downstream_send)

    return traced


def staged_runtime(release):
    sys.dont_write_bytecode = True
    # This release uses Python namespace packages. Keep repository copies out of their search path.
    sys.path[:] = [str(release)] + [entry for entry in sys.path if entry and
                                  Path(entry).resolve() not in (ROOT, ROOT / "scripts")]
    for name in ("services", "packages", "adapters"):
        spec = importlib.util.find_spec(name)
        expected = (release / name).resolve()
        if not spec or not spec.submodule_search_locations or any(
            Path(location).resolve() != expected for location in spec.submodule_search_locations
        ):
            raise SystemExit(f"Expected staged package at {expected}")
    from services.control_plane import cloud_dashboard, host, railway, store
    from packages.contracts import schemas

    for module in (cloud_dashboard, host, railway, store, schemas):
        if not Path(module.__file__).resolve().is_relative_to(release):
            raise SystemExit("A runtime module was imported from outside the selected release")
    return host, railway, store.Store, schemas


def configure_scratch(scratch, port):
    for name in tuple(os.environ):
        if name.startswith(("CEO_AGENT_", "DEERFLOW_", "KIMI_")):
            del os.environ[name]
    os.chdir(scratch)
    os.environ.update(
        CEO_AGENT_DB_BACKEND="sqlite",
        CEO_AGENT_DB=str(scratch / "fixture.sqlite3"),
        CEO_AGENT_LEDGER=str(scratch / "usage.json"),
        CEO_AGENT_ARTIFACTS=str(scratch / "artifacts"),
        CEO_AGENT_BACKUPS=str(scratch / "backups"),
        CEO_AGENT_PROVIDER_OUTPUT=str(scratch / "provider-output"),
        CEO_AGENT_MAX_REQUESTS="0",
        CEO_AGENT_MAX_TOKENS="0",
        CEO_AGENT_ADMIN_KEY_SHA256=hashlib.sha256(OWNER_KEY.encode()).hexdigest(),
    )
    if port is not None:
        os.environ["CEO_AGENT_DASHBOARD_TEST_ORIGIN"] = f"http://127.0.0.1:{port}"


def seed(scratch, port, host, store, schemas):
    db = store()
    db.insert("settings", {"setting_id": "execution", "enabled": False, "reason": "Local synthetic fixture"})
    project = db.insert("projects", schemas.Project(
        title=PROJECT_TITLE, goal="核对开工报告、实时事件、待决策与交付证据的显示。",
        constraints=["仅使用合成记录，未经人工抽验。"], expected_deliverables=["工作台合成验收证据.txt"],
    ))
    project_id = project["project_id"]
    planned = host.host_plan(project_id, host.PlanProposal.model_validate({
        "nodes": [{"key": "owner", "title": "验收协调", "profile": "project_manager",
                   "mission": "复核合成证据与批准范围", "reason": "本地工作台验收"}],
        "tasks": [{"key": "check", "node": "owner", "title": "核对本地工作台",
                   "description": "检查报告、实时事件与证据链。"}],
    }))
    task_id = planned["tasks"][0]["task_id"]
    attempt_id = schemas.new_id()
    directory = scratch / "artifacts"
    directory.mkdir()

    def artifact(name, content):
        path = directory / name
        path.write_bytes(content)
        return schemas.Artifact(attempt_id=attempt_id, name=name, storage_path=str(path),
                                sha256=hashlib.sha256(content).hexdigest())

    reviewed = artifact("工作台合成验收证据.txt", b"Synthetic dashboard fixture evidence.\n")
    unverified = artifact("待验证的合成产物.txt", b"Synthetic artifact awaiting verification.\n")
    evidence = schemas.Evidence(task_id=task_id, attempt_id=attempt_id, artifact_id=reviewed.artifact_id,
                                statement="合成证据，用于检查证据链显示，未经人工抽验。")
    review = schemas.Review(attempt_id=attempt_id, reviewer_type="SYSTEM", reviewer_id="synthetic-fixture",
                            status="AI_REVIEWED", evidence_refs=[evidence.evidence_id])
    attempt = schemas.Attempt(attempt_id=attempt_id, task_id=task_id, status="COMPLETED", provider="host",
                              model="synthetic-fixture", artifact_ids=[reviewed.artifact_id],
                              evidence_ids=[evidence.evidence_id], review_id=review.review_id)
    decision = schemas.Decision(
        project_id=project_id, decision_type="APPROVAL", reason="请确认合成记录可用于本地验收。",
        requested_action={"title": "确认合成交付验收范围", "capability": "fixture.review",
                          "params": {"scope": "local acceptance"}},
        evidence_refs=[evidence.evidence_id],
    )
    with db.transaction():
        db.insert("artifacts", reviewed)
        db.insert("artifacts", {**unverified.model_dump(mode="json"), "project_id": project_id,
                                "review_status": "UNVERIFIED"})
        db.insert("evidence", evidence)
        db.insert("reviews", {**review.model_dump(mode="json"), "conclusion": "UNVERIFIED",
                              "review_note": "合成评审状态，未经人工抽验"})
        db.insert("attempts", {**attempt.model_dump(mode="json"), "usage": {"status": "UNAVAILABLE"}})
        db.update("tasks", task_id, {"attempt_ids": [attempt_id], "status": "UNVERIFIED"})
        db.insert("decisions", decision)
        db.event(project_id, "DECISION_REQUESTED", {"decision_id": decision.decision_id}, schemas.new_id())
    return {
        "kind": FIXTURE_KIND, "project_id": project_id, "decision_id": decision.decision_id,
        "evidence_id": evidence.evidence_id, "reconnect_event_id": schemas.new_id(),
        "dashboard_url": f"http://127.0.0.1:{port}/dashboard/",
        "launch_url": f"http://127.0.0.1:{port}/dashboard/api/launch",
    }


def append_event(scratch, store):
    marker = scratch / "fixture.json"
    data = json.loads(marker.read_text(encoding="utf-8"))
    if data.get("kind") != FIXTURE_KIND:
        raise SystemExit("Scratch directory is not a dashboard acceptance fixture")
    db = store()
    if db.get("projects", data["project_id"])["title"] != PROJECT_TITLE:
        raise SystemExit("The SQLite project does not match the generated dashboard fixture")
    event = db.event(data["project_id"], "EVIDENCE_ATTACHED", {"evidence_id": data["evidence_id"]},
                     data["reconnect_event_id"])
    print(json.dumps({key: event[key] for key in ("project_id", "cursor", "event_id", "event_type")}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path, help="staged Railway private-repository directory")
    parser.add_argument("--scratch", required=True, type=Path, help="new isolated directory for fixture files")
    parser.add_argument("--port", type=int, help="fixed loopback port for the fixture server")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--append-event", action="store_true", help="insert the reconnect event into an existing fixture")
    action.add_argument("--disconnect-stream", action="store_true", help="end one SSE stream at its next keepalive")
    args = parser.parse_args()
    if any(name.startswith("RAILWAY_") for name in os.environ):
        parser.error("run the fixture outside Railway")
    if not (args.append_event or args.disconnect_stream) and (args.port is None or not 1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535 when serving")
    release = args.release.resolve()
    scratch = args.scratch.resolve()
    if release == ROOT or not (release / "web-dashboard" / "cloud-dashboard.html").is_file():
        parser.error("--release must name a staged Railway runtime with the built dashboard")
    if scratch.is_relative_to(release) or scratch.is_relative_to(ROOT / "data"):
        parser.error("use a scratch directory outside the staged release and workspace data")

    if args.append_event or args.disconnect_stream:
        for path in (scratch / "fixture.sqlite3", scratch / "fixture.json"):
            if not path.is_file() or path.resolve() != path:
                parser.error("fixture controls require the files of an existing dashboard fixture")
        if args.disconnect_stream:
            metadata = json.loads((scratch / "fixture.json").read_text(encoding="utf-8"))
            if metadata.get("kind") != FIXTURE_KIND:
                parser.error("scratch directory is not a dashboard acceptance fixture")
            try:
                with (scratch / DISCONNECT_SIGNAL).open("x", encoding="utf-8"):
                    pass
            except FileExistsError:
                pass
            print(json.dumps({"kind": "sse_disconnect_queued"}))
            return
        configure_scratch(scratch, args.port)
        _, _, store, _ = staged_runtime(release)
        append_event(scratch, store)
        return

    import uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", args.port))
        scratch.mkdir()
        configure_scratch(scratch, args.port)
        host, railway, store, schemas = staged_runtime(release)
        metadata = seed(scratch, args.port, host, store, schemas)
        app = trace_streams(railway.create_cloud_app(), scratch)
        (scratch / "fixture.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        listener.listen()
        print("FIXTURE_READY", json.dumps(metadata), flush=True)
        config = uvicorn.Config(app, host="127.0.0.1", port=args.port, lifespan="off",
                                access_log=False, proxy_headers=False)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
