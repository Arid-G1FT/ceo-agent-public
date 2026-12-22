"""One-time, task-scoped device pairing and durable read acknowledgements."""
import argparse
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import sys
from uuid import UUID, uuid5

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.gzip import GZipMiddleware

from packages.contracts.schemas import new_id, now
from services.control_plane.host import fingerprint, locked
from services.control_plane.store import Store


class Pair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=22, max_length=22, pattern=r"^[A-Za-z0-9_-]+$")


def digest(value):
    return sha256(value.encode()).hexdigest()


def setting(db, key):
    try:
        return db.get("settings", key)
    except KeyError:
        return None


WINDOW_KIND = "cloud_validation_once_utc"
WINDOW_FIXTURE = "ceo-agent-cloud-business-v1"


def window_binding(db, task, schedule_id):
    project = task["project_id"]
    schedule = db.get("schedules", schedule_id)
    routine_id = str(uuid5(UUID(project), WINDOW_KIND))
    routine = db.get("routines", routine_id)
    due = datetime.fromisoformat(schedule["scheduled_at"])
    if (db.get("projects", project).get("metadata", {}).get("fixture") != WINDOW_FIXTURE
            or schedule["project_id"] != project or routine["project_id"] != project
            or schedule.get("kind") != WINDOW_KIND or routine.get("kind") != WINDOW_KIND
            or schedule["routine_id"] != routine_id or routine["owner_node_id"] != task["node_id"]
            or due.utcoffset() != timedelta(0) or due.microsecond
            or schedule["schedule_id"] != schedule_id or schedule_id != str(uuid5(UUID(routine_id), due.isoformat()))):
        raise ValueError("invalid private report window")
    return {"schedule_id": schedule_id, "project_id": project, "routine_id": routine_id,
            "scheduled_at": schedule["scheduled_at"]}, schedule, routine


def window_report_ref(db, task, scope):
    binding, schedule, _ = window_binding(db, task, scope["schedule_id"])
    if any(binding[key] != scope[key] for key in binding):
        raise ValueError("private report window changed")
    if schedule.get("window_state") == "ARMED" and schedule.get("enabled") is True:
        return None
    if schedule.get("window_state") != "COMPLETED" or schedule.get("enabled") is not False:
        raise ValueError("private report window is not releasable")
    runs = db.list("schedule_runs", "schedule_id", binding["schedule_id"])
    if len(runs) != 1:
        raise ValueError("private report window has no unique result")
    run = runs[0]
    if (run["run_id"] != schedule["run_id"] or run["project_id"] != binding["project_id"]
            or run["routine_id"] != binding["routine_id"] or run["scheduled_at"] != binding["scheduled_at"]
            or run["dedupe_key"] != f"{binding['schedule_id']}:{binding['scheduled_at']}"
            or run["status"] != "SUCCEEDED"):
        raise ValueError("private report occurrence changed")
    artifact = db.get("artifacts", run["artifact_id"])
    return {key: value for key, value in
            (("run_id", run["run_id"]), ("artifact_id", run["artifact_id"]), ("sha256", artifact["sha256"]))}


def issue(db, task_id, *, include_latest_report=False, report_window_id=None):
    task = db.get("tasks", task_id)
    report = None
    scope = {}
    issued = now()
    if report_window_id is not None:
        if include_latest_report:
            raise ValueError("cannot combine a future report and latest report")
        try:
            binding, schedule, routine = window_binding(db, task, report_window_id)
            due = datetime.fromisoformat(binding["scheduled_at"])
            expires = issued + timedelta(hours=2)
            if (schedule.get("window_state") != "ARMED" or schedule.get("enabled") is not True
                    or routine["current_schedule_id"] != report_window_id or not issued < due < expires):
                raise ValueError("private report window must be armed and due within the lease")
        except KeyError:
            raise ValueError("invalid private report window") from None
        scope = {"report_window": {**binding, "expires_at": expires.isoformat()}}
    if include_latest_report:
        completed = [run for run in db.list("schedule_runs", "project_id", task["project_id"])
                     if run["status"] == "SUCCEEDED"]
        if not completed:
            raise ValueError("当前项目还没有已完成的云端简报。")
        latest = max(completed, key=lambda run: datetime.fromisoformat(run["scheduled_at"]))
        artifact = db.get("artifacts", latest["artifact_id"])
        if artifact["project_id"] != task["project_id"] or artifact["attempt_id"] != "routine:" + latest["run_id"]:
            raise ValueError("简报与项目或调度记录不一致。")
        report = {"run_id": latest["run_id"], "artifact_id": artifact["artifact_id"], "sha256": artifact["sha256"]}
    code = secrets.token_urlsafe(16)
    db.insert("settings", {"setting_id": "mobile-invite/" + digest(code), "task_id": task_id,
                           "expires_at": (issued + timedelta(minutes=10)).isoformat(), "consumed": False, "report": report, **scope})
    return code


def revoke(db, device_id):
    with db.transaction():
        locked(db)
        db.update("settings", "mobile-device/" + str(UUID(device_id)), {"revoked": True})


def authenticate(db, token):
    if not token or len(token) != 80:
        raise HTTPException(401, "请重新配对此设备。")
    device_id, _, secret = token.partition(".")
    device = setting(db, "mobile-device/" + device_id)
    if (not device or device["revoked"] or datetime.fromisoformat(device["expires_at"]) <= now()
            or not secrets.compare_digest(device["secret_hash"], digest(secret))):
        raise HTTPException(401, "请重新配对此设备。")
    return device


def task_view(db, device):
    try:
        task = db.get("tasks", device["task_id"])
    except KeyError:
        raise HTTPException(404, "配对任务已不可用。") from None
    projection = {key: task[key] for key in ("task_id", "title", "description", "status")}
    etag = '"' + fingerprint({"task": projection, "version": task.get("version", 1), "updated_at": task.get("updated_at")}) + '"'
    receipt_key = "mobile-read/" + device["device_id"] + "/" + etag.strip('"')
    stored = setting(db, receipt_key)
    return {"task": projection, "etag": etag, "confirmation": stored["receipt"] if stored else None,
            "report_available": report_available(db, task, device)}, receipt_key


def report_available(db, task, device):
    if "report_window" not in device:
        return bool(device.get("report"))
    try:
        return window_report_ref(db, task, device["report_window"]) is not None
    except (KeyError, OSError, TypeError, ValueError):
        return False


def paired_report(db, device):
    ref = device.get("report")
    scoped = "report_window" in device
    if not ref and not scoped:
        raise HTTPException(403, "本次配对只授权查看任务。")
    try:
        task = db.get("tasks", device["task_id"])
        project = task["project_id"]
        if scoped:
            ref = window_report_ref(db, task, device["report_window"])
            if ref is None:
                raise HTTPException(404, "The bound report is not ready.")
        run = db.get("schedule_runs", ref["run_id"])
        artifact = db.get("artifacts", ref["artifact_id"])
        root = Path(os.environ.get("CEO_AGENT_ARTIFACTS", "data/artifacts")).resolve()
        path = root / (str(UUID(ref["artifact_id"])) + ".json")
        if (run["project_id"] != project or artifact["project_id"] != project or run["status"] != "SUCCEEDED"
                or run["artifact_id"] != ref["artifact_id"] or artifact["attempt_id"] != "routine:" + ref["run_id"]
                or artifact["sha256"] != ref["sha256"] or Path(artifact["storage_path"]) != path or path.resolve() != path):
            raise ValueError()
        with path.open("rb") as stream:
            data = stream.read(65537)
        if len(data) > 65536 or sha256(data).hexdigest() != ref["sha256"]:
            raise ValueError()
        report = json.loads(data)
        if (report["schema_version"] != "ceo-report/v1" or report["project_id"] != project
                or report["coverage"]["projects"] != [project] or report["data_cutoff"] != run["scheduled_at"]):
            raise ValueError()
        counts = {key: report[key] for key in ("trusted_deliveries", "in_progress", "blocked", "pending_decisions")}
        counts["tasks"] = report["coverage"]["tasks"]
        if any(type(value) is not int or value < 0 for value in counts.values()):
            raise ValueError()
        return {**ref, **counts, "data_cutoff": report["data_cutoff"], "review_note": "未经人工抽验"}
    except (KeyError, OSError, TypeError, ValueError):
        raise HTTPException(409, "简报文件或来源校验失败，请联系机主。") from None


class StaticGZipMiddleware(GZipMiddleware):
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/assets/"):
            await self.app(scope, receive, send)
            return

        async def send_static(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if "accept-encoding" not in headers.get("vary", "").lower():
                    headers.add_vary_header("Accept-Encoding")
                if headers.get("content-encoding") == "gzip" and "etag" in headers:
                    del headers["etag"]  # The source file's strong tag identifies different bytes.
            await send(message)

        quality = 0.0
        for coding in Headers(scope=scope).get("accept-encoding", "").lower().split(","):
            name, separator, parameters = coding.strip().partition(";")
            if name.strip() == "gzip":
                try:
                    quality = float(parameters.strip().removeprefix("q=")) if separator else 1.0
                except ValueError:
                    quality = 0.0
                break
        if 0 < quality <= 1:
            await super().__call__(scope, receive, send_static)
        else:
            await self.app(scope, receive, send_static)


def mount_mobile(business, web, lifespan):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(StaticGZipMiddleware, minimum_size=500, compresslevel=6)

    @app.middleware("http")
    async def no_store(request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/mobile/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # FastAPI's default validation detail includes the original input.
        return JSONResponse({"detail": "请求格式无效。"}, status_code=422)

    @app.post("/api/mobile/pair")
    def pair(body: Pair):
        db = Store()
        with db.transaction():
            locked(db)
            invite_key = "mobile-invite/" + digest(body.code)
            invite = setting(db, invite_key)
            if not invite or invite["consumed"] or datetime.fromisoformat(invite["expires_at"]) <= now():
                raise HTTPException(401, "配对码无效或已过期。")
            device_id, secret = new_id(), secrets.token_urlsafe(32)
            window = invite.get("report_window")
            expiry = (now() + timedelta(hours=24)).isoformat()
            scope = {}
            if window is not None:
                expiry = window["expires_at"]
                if datetime.fromisoformat(expiry) <= now():
                    raise HTTPException(401, "The report window has expired.")
                scope = {"report_window": window}
            db.insert("settings", {"setting_id": "mobile-device/" + device_id, "device_id": device_id,
                                   "task_id": invite["task_id"], "secret_hash": digest(secret), "revoked": False,
                                   "report": invite.get("report"),
                                   "expires_at": expiry, **scope})
            db.update("settings", invite_key, {"consumed": True, "device_id": device_id})
            return {"device_id": device_id, "token": device_id + "." + secret}

    @app.get("/api/mobile/task")
    def read_task(response: Response, x_device_token: str | None = Header(None)):
        db = Store()
        view, _ = task_view(db, authenticate(db, x_device_token))
        response.headers["ETag"] = view["etag"]
        return view

    @app.post("/api/mobile/task/confirm")
    def confirm(x_device_token: str | None = Header(None), if_match: str | None = Header(None),
                idempotency_key: UUID | None = Header(None)):
        db = Store()
        with db.transaction():
            locked(db)
            device = authenticate(db, x_device_token)
            if not if_match or not idempotency_key:
                raise HTTPException(428, "请提供当前任务版本和操作编号。")
            request_key = "mobile-confirm/" + device["device_id"] + "/" + str(idempotency_key)
            previous = setting(db, request_key)
            if previous and previous["etag"] != if_match:
                raise HTTPException(409, "操作编号已用于其他版本。")
            view, receipt_key = task_view(db, device)
            if view["etag"] != if_match:
                raise HTTPException(412, "任务已更新，请重新核对。")
            receipt = view["confirmation"]
            if receipt is None:
                receipt = {"receipt_id": new_id(), "device_id": device["device_id"], "task_id": device["task_id"],
                           "etag": if_match, "confirmed_at": now().isoformat()}
                db.insert("settings", {"setting_id": receipt_key, "receipt": receipt})
            if not previous:
                db.insert("settings", {"setting_id": request_key, "etag": if_match})
            return receipt

    @app.get("/api/mobile/task/report")
    def read_report(x_device_token: str | None = Header(None)):
        db = Store()
        return paired_report(db, authenticate(db, x_device_token))

    @app.get("/")
    @app.get("/briefing")
    def home():
        return RedirectResponse("/mobile")

    @app.get("/mobile")
    def page():
        return FileResponse(web / "index.html", headers={"Cache-Control": "no-cache", "Referrer-Policy": "no-referrer"})

    @app.get("/assets/{name}")
    def asset(name: str):
        if not re.fullmatch(r"index-[a-zA-Z0-9_-]+\.(css|js)", name) or not (web / "assets" / name).is_file():
            raise HTTPException(404)
        return FileResponse(web / "assets" / name)

    def shell_file(filename):
        def serve():
            if not (web / filename).is_file():
                raise HTTPException(404)
            return FileResponse(web / filename)
        return serve

    for filename in ("sw.js", "manifest.webmanifest", "icon.svg"):
        app.add_api_route("/" + filename, shell_file(filename), methods=["GET"])
    app.mount("/", business)
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Issue a private mobile invitation or revoke a paired device.")
    parser.add_argument("action", choices=("issue", "revoke"))
    parser.add_argument("id", type=UUID, help="task ID when issuing, device ID when revoking")
    args = parser.parse_args()
    if args.action == "issue":
        if not sys.stdout.isatty():
            parser.exit(2, "Open an interactive private terminal to display a one-time invitation.\n")
        print(issue(Store(), str(args.id)), flush=True)
    else:
        revoke(Store(), str(args.id))
