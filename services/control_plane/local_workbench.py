"""Local release only. Serve the compiled UI and the API in one Kernel process."""
import asyncio
from contextlib import contextmanager, nullcontext
from datetime import timedelta
import re
from threading import Lock
from time import monotonic
from uuid import uuid4

from fastapi import HTTPException, Request
from pydantic import PositiveInt
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from packages.contracts.schemas import now
from services.control_plane.host_common import fingerprint, get, locked
from services.control_plane.planning import engineering, require
from services.control_plane.planning.contracts import Form, Text
from services.control_plane.store import Store
from services.control_plane.native_admission import original_binding

INSTANCE = "workbench-instance-v1"
RUNNING_BUILD = None
WINDOW_ID = r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}"
WINDOW_SECONDS = 1800


class SessionAction(Form):
    """Identity and authority are never supplied by the browser."""


class Revision(Form):
    version: PositiveInt
    scope: Text


def identify(db):
    """Assign an opaque instance id once, at explicit staging time only."""
    with db.transaction():
        locked(db)
        try:
            return db.get("settings", INSTANCE)["instance"]
        except KeyError:
            return db.insert("settings", {"setting_id": INSTANCE, "instance": str(uuid4())})["instance"]


def install(app, dist, build, instance, consent_sha=None, native=None):
    from services.control_plane.owner_return import ExistingOwnerStore, configured_database
    from services.control_plane import workbench_external_funding as external_funding
    from services.control_plane import native_reconnect, native_run, native_team, windows_consent, workbench_owner, workbench_roles
    path = configured_database()
    identity = (path.stat().st_dev, path.stat().st_ino)
    if ExistingOwnerStore(path).get("settings", INSTANCE)["instance"] != instance:
        raise RuntimeError("Kernel instance mismatch")
    if not re.fullmatch(r"[0-9a-f]{40}", build) or not re.fullmatch(r"[0-9a-f-]{36}", instance):
        raise RuntimeError("Invalid release identity")
    index = (dist / "index.html").read_text(encoding="utf-8")
    meta = f'<meta name="kernel-release" content="{build}/{instance}">'
    index = index.replace("</head>", meta + "</head>")
    owner_available = windows_consent.available(path, consent_sha)
    windows = {}
    verifying = {}
    guard = Lock()

    def window(request, pid, value=None):
        if value is None:
            values = request.headers.getlist("x-workbench-window")
            value = values[0] if len(values) == 1 else ""
        if re.fullmatch(WINDOW_ID, value):
            return (request.headers["host"], pid, value)
        return None

    def binding(state):
        # The installation fixes the build and instance. Ordinary progress must not change this scope.
        pid = state["project_id"]
        work = state.get("engineering")
        if state["revoked"] or not work or not state.get("authorization"):
            return None
        channel = native if native and native.pid == pid else None
        client = getattr(channel, "client", None)
        if channel and (getattr(channel, "closed", False) or getattr(channel, "account_failure", None)
                        or getattr(client, "account_failure", None)):
            return None
        current = native_reconnect.current(state) or {}
        applied = {key: [change["result"].get("decision"), (change.get("receipt") or {}).get("digest")]
                   for key, change in state.get("changes", {}).items() if "result" in change}
        scope = fingerprint([state["authorization"], work.get("scope"), work.get("iteration", {}).get("id"), applied,
                             current.get("digest"), current.get("actors"), work.get("receipt", {}).get("digest"),
                             state.get("approval"), state.get("current_change"), state["spec"]])
        return scope, client

    def valid(key, identity):
        grant = windows.get(key)
        if grant:
            deadline, expires, scope, client = grant
            if (identity and identity[0] == scope and identity[1] is client and monotonic() < deadline
                    and now() < expires):
                return grant
            windows.pop(key)
        return None

    def grant(key, state, *, lost=False):
        if not key:
            return None
        identity = None if lost else binding(state)
        with guard:
            return valid(key, identity)

    @contextmanager
    def confirmation(db, key, expected=None):
        """Bind inside the verified write, expose only after commit. A replay never calls verified."""
        if not key:
            yield None
            return
        token = object()
        observed = []
        with guard:
            verifying[token] = key

        def verified():
            identity = binding(get(db, "planning_cases", key[1]))
            if expected is not None:
                require(identity and identity[0] == expected[0] and identity[1] is expected[1],
                        "project or identity changed during verification", 403)
            if identity:
                observed.append(identity)

        try:
            yield verified
            with guard:
                if observed and token in verifying and not valid(key, observed[0]):
                    instant = monotonic()
                    for entry, period in list(windows.items()):
                        if period[0] <= instant:
                            windows.pop(entry)
                    windows[key] = (instant + WINDOW_SECONDS, now() + timedelta(seconds=WINDOW_SECONDS), *observed[0])
        finally:
            with guard:
                verifying.pop(token, None)

    def forget(pid, key=None):
        with guard:
            for entry in list(windows):
                if entry[1] == pid and (not key or entry == key):
                    windows.pop(entry)
            for token, entry in list(verifying.items()):
                if entry[1] == pid and (not key or entry == key):
                    verifying.pop(token)

    @contextmanager
    def connected(pid):
        # Check the existing client outside any SQLite write and outside the OS prompt.
        channel = native if native and native.pid == pid else None
        # A returning owner should not have to race the next automatic turn. No database
        # transaction or OS prompt is held while waiting for the current one to settle.
        driver = getattr(channel, "driver", None)
        boundary = driver.boundary if driver and driver.run_id else nullcontext()
        with boundary, native_team.serialized(channel):
            if channel and getattr(channel, "client", None) is not None and not channel.live():
                forget(pid)
                raise HTTPException(403, "original live session required")
            yield channel

    @app.middleware("http")
    async def local_boundary(request: Request, call_next):
        try:
            stat = path.stat()
            if (stat.st_dev, stat.st_ino) != identity or configured_database() != path:
                raise ValueError("database replaced")
        except (OSError, ValueError):
            return JSONResponse({"detail": "Kernel database unavailable or changed"}, status_code=503)
        headers = request.headers
        host = headers.get("host", "")
        local = "http://" + host
        if (not re.fullmatch(r"(?:127\.0\.0\.1|localhost):[1-9][0-9]{0,4}", host)
                or len(headers.getlist("host")) != 1
                or any(h in headers for h in ("forwarded", "x-forwarded-host", "x-forwarded-for"))
                or any(origin != local for origin in headers.getlist("origin"))
                or (request.url.path.startswith("/api/v1/workbench/") and request.method != "GET"
                    and headers.getlist("origin") != [local])
                or headers.get("sec-fetch-site") == "cross-site" and request.method != "GET"):
            return JSONResponse({"detail": "Local origin required"}, status_code=403)
        workbench = request.url.path.startswith("/api/v1/workbench/projects/")
        if workbench and (request.method != "GET" or "x-workbench-window" in headers) and (
                headers.getlist("sec-fetch-site") not in ([], ["same-origin"])
                or (not request.url.path.endswith("/native/login")
                    and headers.getlist("sec-fetch-mode") not in ([], ["cors"], ["same-origin"]))
                or ("x-workbench-window" in headers and not window(request, ""))):
            return JSONResponse({"detail": "Same-origin workbench required"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        if request.scope.get("endpoint") is page:
            # no-referrer turns even a local POST navigation's Origin into null in Chromium.
            response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/assets/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/v1/workbench/ready")
    def ready():
        try:
            current = ExistingOwnerStore(path).get("settings", INSTANCE)["instance"]
        except KeyError:
            current = None
        if current != instance:
            raise HTTPException(503, "Kernel instance mismatch")
        return {"service": "ceo-agent-kernel", "build": build, "instance": instance, "backend": "sqlite"}

    @app.post("/api/v1/workbench/projects")
    def register(body: engineering.Intake):
        return engineering.register(Store(), **body.model_dump())

    @app.get("/api/v1/workbench/projects/{pid}")
    def project(pid: str, request: Request, verify_order: str | None = None):
        from services.control_plane.planning import denial
        db = Store()
        with db.transaction():
            state = get(db, "planning_cases", pid)
            require("engineering" in state, "not an engineering project", 404)
            result = engineering.status(state)
            result["snapshot_read_at"] = now().isoformat()
            if advice := (state["engineering"].get("staffing_advice") or state["engineering"].get("proposed_advice")):
                from .planning.staffing_evidence import cost
                measured = cost(state)
                result["staffing"] = {**advice, "measured": measured}
            if profile := state["engineering"].get("proposed_staffing"):
                result["staffing_profile"] = profile
            result["can_suggest_staffing"] = bool(state["stage"] == "SCOPING" and not state["revoked"]
                                                 and not state["engineering"].get("source"))
            result.update(owner_available=owner_available, reason=denial(db, state))
            if native and native.pid == pid and not state["revoked"]:
                result["native"] = native_team.display(native, db)
                if result["native"]["status"] == "CONNECTED":
                    funding = external_funding.view(db, native, state)
                    if funding:
                        result["native"]["external_window"] = funding
            elif receipt := original_binding(state["engineering"]):
                result["native"] = {"status": "DISCONNECTED", "can_connect": False, "verified_at": receipt.get("verified_at")}
                if receipt.get("method") == "PRIVATE_ROOT_PLANNING_ONLY" and not state["engineering"].get("receipt"):
                    result["native"]["planning_only"] = True
            if result.get("native", {}).get("status") == "DISCONNECTED" and not state["revoked"]:
                # Even after restart with no bank, the original authenticated ledger
                # is still visible. Never call the offer/presenter from this branch.
                channel = native if native and native.pid == pid else None
                if hold := external_funding.historical_hold(db, state, channel):
                    result["native"]["external_window"] = hold
            if original_binding(state["engineering"]) and result["native"]["status"] not in ("CONNECTED", "BUSY"):
                result["reason"] = result["reason"] or "NATIVE_DISCONNECTED"
            lost = native and native.pid == pid and result.get("native", {}).get("status") == "DISCONNECTED"
            key = window(request, pid)
            access = grant(key, state, lost=lost)
            board = workbench_roles.board(db, pid, workbench_roles.OWNER)
            if board["project_status"] == "COMPLETED" and result["reason"] in ("SUSPENDED", "NATIVE_DISCONNECTED"):
                result["reason"] = None
            if state["engineering"].get("iteration") and not state["revoked"]:
                from .planning.iteration import view
                result["iteration"] = view(db, state)
            if original_binding(state["engineering"]) and state["stage"] in ("PROPOSE", "CHANGE_DRAFT"):
                from services.control_plane.planning import panel
                remaining = panel.unresolved(state)
                result["objections"] = [b for b in state["blockers"] if b["id"] in remaining]
            iteration = result.get("iteration")
            round_known = iteration is None or iteration["id"] is not None
            if (round_known and board["project_status"] != "COMPLETED"
                    and state["stage"] in ("AWAITING_APPROVAL", "CHANGE_APPROVAL")
                    and not result["reason"] and result.get("native", {}).get("status") != "BUSY"):
                result["approval"] = workbench_owner.preview(db, pid, build, instance, native=native)
            if "receipt" in state["engineering"]:
                implementation = workbench_owner.implementation_readback(db, state, build, instance)
                result["implementation"] = implementation
                if implementation["status"] != "UNVERIFIED":
                    result["receipt"] = state["engineering"]["receipt"]
            # Recheck after board assembly, including a scope change or explicit end during the read.
            current = get(db, "planning_cases", pid) if access else state
            available = bool(access and grant(key, current, lost=lost) is access)
            result["unlocked"] = available
            result["unlocked_until"] = access[1].isoformat() if available else None
            result["communication"] = ("VERIFIED" if available else
                                       "RECOVERY_REQUIRED" if not lost and binding(current) else "UNAVAILABLE")
            if not result["unlocked"]:
                board.pop("archived_messages", None)
                board["messages"] = [{k: m[k] for k in ("id", "sender", "target", "status", "task_id")}
                                     for m in board["messages"]]
                for order in board["orders"]:
                    order["rework"] = None
                board["requests"] = []
            if dispatch := native_run.view(current, native if native and native.pid == pid else None):
                if not available or not dispatch["attached"]:
                    dispatch.pop("control", None)
                if lost and dispatch["status"] not in ("DETACHED", "RECONCILE", "PAUSED", "EXPIRED", "REVOKED"):
                    dispatch["status"] = "WAITING_ENVIRONMENT"
                result["dispatch"] = dispatch
            if not state["revoked"] and "execution" in state["engineering"]:
                from .project_brief import measure
                board["measurement"] = measure(state["engineering"]["execution"], board["orders"])
            from .round_receipts import project_trail
            board["receipt_trail"] = project_trail(db, current, result, board, instance, focus=verify_order)
            result["board"] = board
            return result

    @app.post("/api/v1/workbench/projects/{pid}/native")
    def connect(pid: str, body: native_team.Command, request: Request):
        require(native and native.pid == pid, "no native controller for this project", 403)
        key = window(request, pid)
        if body.action == "connect":
            require(key and request.headers.get("sec-fetch-site") == "same-origin"
                    and request.headers.get("sec-fetch-mode") in ("cors", "same-origin"),
                    "请从发起连接的本机工作台继续。", 403)
        db = Store()
        if body.action in ("connect", "stop_temporary"):
            return native.act(db, body, consent_sha, window=key)
        require(key, "project window required", 403)
        with confirmation(db, key) as verified:
            return native.act(db, body, consent_sha, window=key, on_verified=verified)

    @app.post("/api/v1/workbench/projects/{pid}/external-funding")
    def external_window(pid: str, body: external_funding.Choice, request: Request):
        require(owner_available and native and native.pid == pid and window(request, pid),
                "original local owner workbench required", 403)
        require(request.headers.get("sec-fetch-site") == "same-origin" and
                request.headers.get("sec-fetch-mode") in ("cors", "same-origin"), "local workbench required", 403)
        with native_team.serialized(native):
            return external_funding.accept(Store(), native, digest=body.digest, choice_id=body.choice_id,
                                           window=window(request, pid), consent_sha=consent_sha)

    @app.post("/api/v1/workbench/projects/{pid}/native/login")
    async def open_login(pid: str, request: Request):
        # Require a user-activated form from the initiating workbench, before redirecting externally.
        require(native and native.pid == pid and request.headers.get("sec-fetch-mode") == "navigate"
                and request.headers.get("sec-fetch-site") == "same-origin"
                and request.headers.get("sec-fetch-user") == "?1"
                and request.headers.get("content-type") == "application/x-www-form-urlencoded"
                and request.headers.get("content-length") == "85" and not request.url.query,
                "请从原工作台打开登录页。", 403)
        match = re.fullmatch(rf"open=({WINDOW_ID})&window=({WINDOW_ID})".encode("ascii"), await request.body())
        require(match, "登录入口无效。", 403)
        key = window(request, pid, match[2].decode("ascii"))
        target = await asyncio.to_thread(lambda: native.login_target(Store(), match[1].decode("ascii"), key))
        return RedirectResponse(target, status_code=303, headers={"Referrer-Policy": "no-referrer"})

    @app.post("/api/v1/workbench/projects/{pid}/objection")
    def objection(pid: str, body: workbench_owner.Objection, request: Request):
        require(native and native.pid == pid, "no native controller for this project", 403)
        db = Store()
        with native_team.serialized(native), confirmation(db, window(request, pid)) as verified:
            return workbench_owner.resolve(db, native, body, consent_sha, on_verified=verified)

    @app.post("/api/v1/workbench/projects/{pid}/owner")
    def owner(pid: str, body: workbench_owner.Action, request: Request):
        channel = native if native and native.pid == pid else None
        db = Store()
        with native_team.serialized(channel), confirmation(db, window(request, pid)) as verified:
            return workbench_owner.decide(db, pid, build, instance, body, consent_sha,
                                          on_verified=verified, native=channel)

    @app.post("/api/v1/workbench/projects/{pid}/revoke")
    def revoke(pid: str, body: workbench_owner.Revocation, request: Request):
        require(window(request, pid), "project window required", 403)
        receipt = workbench_owner.revoke(Store(), pid, build, instance, body, consent_sha)
        forget(pid)
        return receipt

    @app.post("/api/v1/workbench/projects/{pid}/lock")
    def end_session(pid: str, request: Request, body: SessionAction | None = None):
        key = window(request, pid)
        require(key, "project window required", 403)
        forget(pid, key)
        return {"unlocked": False, "unlocked_until": None}

    @app.post("/api/v1/workbench/projects/{pid}/unlock")
    def unlock(pid: str, request: Request, body: SessionAction | None = None):
        key = window(request, pid)
        require(key, "project window required", 403)
        db = Store()
        with connected(pid):
            if access := grant(key, get(db, "planning_cases", pid)):
                return {"unlocked": True, "unlocked_until": access[1].isoformat()}
        require(workbench_owner._PROMPT.acquire(blocking=False), "owner confirmation already pending")
        try:
            state = get(db, "planning_cases", pid)
            identity = binding(state)
            require(identity, "active project window required", 403)
            if not (access := grant(key, state)):
                with confirmation(db, key, identity) as verified:
                    windows_consent.unlock(path, pid, instance, consent_sha)
                    with connected(pid):
                        verified()
                access = grant(key, get(db, "planning_cases", pid))
                require(access, "window ended during verification", 403)
            return {"unlocked": True, "unlocked_until": access[1].isoformat()}
        finally:
            workbench_owner._PROMPT.release()

    @app.post("/api/v1/workbench/projects/{pid}/dispatch")
    def dispatch_control(pid: str, body: native_run.Control, request: Request):
        db = Store()
        key = window(request, pid)
        access = grant(key, get(db, "planning_cases", pid))
        require(access and native and native.pid == pid, "verify the project window", 403)

        def owner(current):
            return grant(key, current) is access

        if body.action == "pause":
            # Don't wait for a model. The durable pause invalidates any earlier preflight.
            return native_run.control(db, native, body.action, body.control, owner=owner)
        with connected(pid) as channel:
            return native_run.control(db, channel, body.action, body.control, owner=owner)

    @app.post("/api/v1/workbench/projects/{pid}/messages")
    def messages(pid: str, body: workbench_roles.Message, request: Request):
        key = window(request, pid)
        db = Store()
        state = get(db, "planning_cases", pid)
        access = grant(key, state)
        require(access, "verify the project window", 403)
        with connected(pid) as channel:
            # Only responses to outstanding project questions may outlive the completed team.
            archived_reply = (body.action in ("ack", "answer", "close") and not body.task_id
                              and get(db, "projects", pid)["status"] == "COMPLETED")
            if not archived_reply:
                workbench_owner.require_connected(db, pid, channel)
            with db.transaction():
                locked(db)
                current = get(db, "planning_cases", pid)
                require(grant(key, current) is access, "verify the project window", 403)
                return workbench_roles.message(db, pid, workbench_roles.OWNER, body)

    from . import outcome_observations
    outcome_observations.install(app, window, grant, connected)

    from .planning import staffing_evidence

    @app.post("/api/v1/workbench/projects/{pid}/staffing-preview")
    def staffing_preview(pid: str, body: staffing_evidence.Preview):
        return staffing_evidence.preview(Store(), pid, body)

    @app.put("/api/v1/workbench/projects/{pid}/staffing-preference")
    def staffing_preference(pid: str, body: staffing_evidence.Preference):
        return staffing_evidence.set_preference(Store(), pid, body)

    @app.put("/api/v1/workbench/projects/{pid}/scope")
    def scope(pid: str, body: Revision):
        return engineering.revise(Store(), pid, body.version, body.scope)

    def page():
        return HTMLResponse(index)

    for route in ("/", "/briefing", "/chat", "/decisions", "/delivery", "/projects/new",
                  "/workspace", "/workspace/{section}", "/mobile"):
        app.add_api_route(route, page, methods=["GET"], include_in_schema=False)

    def asset(filename: str):
        if filename not in {"sw.js", "manifest.webmanifest", "icon.svg"} or not (dist / filename).is_file():
            raise HTTPException(404, "Not found")
        return FileResponse(dist / filename)

    app.mount("/assets", StaticFiles(directory=dist / "assets"))
    app.add_api_route("/{filename}", asset, methods=["GET"], include_in_schema=False)
