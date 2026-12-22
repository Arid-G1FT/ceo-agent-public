"""Project-scoped browser access to the existing Kernel. No provider runs here."""
import asyncio
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import logging
from pathlib import Path
import re
import secrets
from threading import Lock
import time
from typing import Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError, model_validator

from packages.contracts.enums import ReviewerType, ReviewStatus
from packages.contracts.secrets import contains_secret
from services.control_plane.host import read_kickoff_report
from services.control_plane.memory import project_handoffs
from services.control_plane.store import Store

COOKIE = "__Secure-ceo_dashboard"
HOST_COOKIE = "__Secure-ceo_host_action"
ORIGIN = "https://ceo-dashboard.example.invalid"
TICKET_SECONDS = 120
SESSION_SECONDS = 900
HOST_CAPACITY = 256
HOST_PEER_CAPACITY = 64
HOST_HANDOFF_LIMIT = 20
READ_ACTIONS = {"subscribe_events", "get_handoff"}
UNKNOWN = "EXPIRED_OR_UNKNOWN"
REVIEWER_TYPES = ("HOST_INDEPENDENT", *(item.value for item in ReviewerType))
REVIEW_STATUSES = tuple(item.value for item in ReviewStatus)
log = logging.getLogger("ceo.cloud.dashboard")


class Launch(BaseModel):
    project_id: UUID


class Exchange(BaseModel):
    ticket: str = Field(min_length=1, max_length=200)


class HostRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: UUID
    host: Literal["dsh", "codex"]
    action: Literal["subscribe_events", "get_handoff", "pause_project", "resume_project"]
    request_id: UUID
    cursor: StrictInt | None = Field(default=None, ge=0, le=2**53 - 1)
    resume: StrictBool = False

    @model_validator(mode="after")
    def validate_cursor(self):
        if "cursor" in self.model_fields_set and (self.action != "subscribe_events" or self.cursor is None):
            raise ValueError("Cursor is limited to event reads")
        return self


async def parse_host_request(request: Request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, "Host request is too large")
        body.extend(chunk)
    try:
        return HostRequest.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid project host request") from None


@dataclass
class HostReceipt:
    project_id: str
    host: str
    proof_digest: bytes = field(repr=False)
    action: str
    cursor: int | None
    deadline: float
    forget_at: float
    status: str = "AWAITING_OWNER"
    url: str | None = None
    result: dict | None = None
    browser_digest: bytes | None = field(default=None, repr=False)
    peer: str | None = field(default=None, repr=False)

    @property
    def scope(self):
        return self.project_id, self.host, self.proof_digest


def event_view(row):
    return {key: row[key] for key in ("cursor", "event_id", "event_type", "created_at")}


def _uuid_id(value):
    return value if isinstance(value, str) and re.fullmatch(
        r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", value
    ) else None


def dashboard_event_view(db, row):
    entry = event_view(row)
    task_id = _uuid_id(row["payload"].get("task_id"))
    attempt_id = _uuid_id(row["payload"].get("attempt_id"))
    try:
        if attempt_id:
            attempt_task_id = _uuid_id(db.get("attempts", attempt_id)["task_id"])
            if not attempt_task_id or (task_id and task_id != attempt_task_id):
                return entry
            task_id = attempt_task_id
        if task_id and db.get("tasks", task_id)["project_id"] == row["project_id"]:
            entry["task_id"] = task_id
            if attempt_id:
                entry["attempt_id"] = attempt_id
    except KeyError:
        pass
    return entry


def _text(value):
    return value if isinstance(value, str) and len(value) <= 400 and not contains_secret(value) else None


def _text_list(values):
    if not isinstance(values, list):
        return []
    return [text for value in values[:8] if (text := _text(value))]


def handoff_view(row):
    packet = row.get("packet")
    task = packet.get("task") if isinstance(packet, dict) else None
    contract = packet.get("contract") if isinstance(packet, dict) else None
    packet = packet if isinstance(packet, dict) else {}
    task = task if isinstance(task, dict) else {}
    contract = contract if isinstance(contract, dict) else {}
    return {
        **{key: _text(row.get(key)) for key in ("handoff_id", "task_id", "node_id", "created_at")},
        "task_title": _text(task.get("title")), "task_status": _text(task.get("status")),
        "contract": {"scope": _text(contract.get("scope")),
                     "acceptance_criteria": _text_list(contract.get("acceptance_criteria")),
                     "non_goals": _text_list(contract.get("non_goals"))},
        "completed_artifact_refs": _text_list(packet.get("completed_artifact_refs")),
        "open_questions": _text_list(packet.get("open_questions")),
    }


def host_read(receipt):
    db = Store()
    if receipt.action == "get_handoff":
        handoffs = project_handoffs(db, receipt.project_id)
        return {"items": [handoff_view(row) for row in handoffs[-HOST_HANDOFF_LIMIT:]]}
    try:
        db.get("projects", receipt.project_id)
    except KeyError:
        raise HTTPException(404, "Project unavailable") from None
    page = db.events(receipt.project_id, receipt.cursor or 0)
    return {"items": [event_view(row) for row in page["items"]],
            "next_cursor": page["next_cursor"], "latest_cursor": page["latest_cursor"]}


def _review_approved(attempt, review):
    if review.get("status") not in ("AI_REVIEWED", "APPROVED"):
        return False
    if attempt["provider"] == "host":
        return review.get("reviewer_type") == "HOST_INDEPENDENT" and review.get("conclusion") == "PASSED"
    return not any(str(item.get("severity", "")).lower() in ("critical", "high", "major", "blocker")
                   for item in review.get("findings", []))


def _task_wait_reason(task, attempt, review, tasks, suspensions, project_status):
    status = task["status"]
    if status in ("DONE", "CANCELLED"):
        return None
    suspension = suspensions.get(attempt.get("suspension_id"), {})
    if (attempt.get("status") == "SUSPENDED" and suspension.get("resume_status") == "PENDING"
            and suspension.get("attempt_id") == attempt["attempt_id"]):
        return _text(suspension.get("reason_type"))
    if project_status == "PAUSED":
        return "PROJECT_PAUSED"
    if status in ("PENDING", "READY", "BLOCKED") and any(
        tasks.get(task_id, {}).get("status") != "DONE" for task_id in task["dependencies"]
    ):
        return "DEPENDENCY_PENDING"
    if status == "UNVERIFIED" and attempt.get("status") == "SUBMITTED" and not review:
        return "REVIEW_PENDING"
    return None


def _project_tasks(summary):
    project = summary["project"]
    tasks = {row["task_id"]: row for row in summary["tasks"]}
    attempts = {row["attempt_id"]: row for row in summary["attempts"]}
    nodes = {row["node_id"]: row for row in summary["responsibility_nodes"]}
    contracts = {row["node_id"]: row for row in summary["responsibility_contracts"]}
    reviews = {row["review_id"]: row for row in summary["reviews"]}
    suspensions = {row["suspension_id"]: row for row in summary["suspensions"]}
    artifacts = {row["artifact_id"]: row for row in summary["artifacts"]
                 if row.get("project_id", project["project_id"]) == project["project_id"]}
    evidence = {row["evidence_id"]: row for row in summary["evidence"]}
    result = []
    # Store.audit keeps the plan's insertion order and each task's execution order.
    for task_id, task in tasks.items():
        task_attempts = []
        latest_attempt, latest_review, latest_approved = {}, {}, False
        for attempt_id in task["attempt_ids"]:
            attempt = attempts.get(attempt_id, {})
            if attempt.get("task_id") != task_id:
                continue
            review = reviews.get(attempt.get("review_id"), {})
            if review.get("attempt_id") != attempt_id:
                review = {}
            review_status = review.get("status")
            reviewer_type = review.get("reviewer_type")
            approved = _review_approved(attempt, review)
            task_attempts.append({
                "attempt_id": attempt_id, "status": attempt["status"],
                "created_at": _text(attempt.get("created_at")),
                "review_id": _uuid_id(review.get("review_id")),
                "reviewer_type": reviewer_type if reviewer_type in REVIEWER_TYPES else None,
                "review_status": review_status if review_status in REVIEW_STATUSES else "PENDING",
                "approved": approved,
                "evidence_ids": [ref for ref in attempt["evidence_ids"]
                                 if evidence.get(ref, {}).get("attempt_id") == attempt_id
                                 and evidence[ref].get("task_id") == task_id],
                "artifact_ids": [ref for ref in attempt["artifact_ids"]
                                 if artifacts.get(ref, {}).get("attempt_id") == attempt_id],
            })
            if attempt_id == task["attempt_ids"][-1]:
                latest_attempt, latest_review, latest_approved = attempt, review, approved
        node = nodes.get(task["node_id"], {})
        owner = _text(node.get("accountable_owner"))
        if not owner or owner == task["node_id"]:
            owner = _text(node.get("title"))
        contract = contracts.get(task["node_id"], {})
        result.append({
            "task_id": task_id, "title": _text(task["title"]) or task_id,
            "status": task["status"], "owner": owner, "created_at": _text(task.get("created_at")),
            "dependencies": [ref for ref in task["dependencies"] if ref in tasks],
            "acceptance_criteria": _text_list(contract.get("acceptance_criteria")),
            "attempts": task_attempts, "accepted": task["status"] == "DONE" and latest_approved,
            "wait_reason": _task_wait_reason(task, latest_attempt, latest_review, tasks, suspensions, project["status"]),
        })
    return result


def project_view(project_id):
    db = Store()
    summary = db.audit(project_id)
    try:
        kickoff = json.loads(read_kickoff_report(project_id, "metadata").body)
    except HTTPException as error:
        if error.status_code != 404:
            raise
        kickoff = None
    project = summary["project"]
    tasks = _project_tasks(summary)
    accepted, total = sum(task["accepted"] for task in tasks), len(tasks)
    progress = {"accepted": accepted, "total": total, "percent": 100 * accepted // total if total else None}
    usage = {"status": "UNAVAILABLE", "input_tokens": None, "output_tokens": None}
    ledger = summary["usage_ledger"]["records"]
    ledger_attempts = {row.get("attempt_id") for row in ledger}
    records = ledger + [row for row in summary["native_usage"] if row["attempt_id"] not in ledger_attempts]
    if records and all(row.get("status") != "UNAVAILABLE" and
                       all(type(row.get(k)) is int and row[k] >= 0 for k in ("input_tokens", "output_tokens"))
                       for row in records):
        usage = {"status": "OBSERVED", **{k: sum(row[k] for row in records)
                                         for k in ("input_tokens", "output_tokens")}}
    return {
        "project": {k: project[k] for k in ("project_id", "title", "status")},
        "kickoff": {k: kickoff[k] for k in ("title", "revision")} if kickoff else None,
        "decisions": [{"decision_id": d["decision_id"],
                       "title": next((d["requested_action"][k] for k in ("title", "summary", "capability")
                                      if isinstance(d["requested_action"].get(k), str) and d["requested_action"][k]),
                                     d["decision_type"]),
                       "description": d.get("reason", ""), "requested_action": d["requested_action"],
                       "status": d["status"]} for d in summary["decisions"]],
        "artifacts": [{"artifact_id": a["artifact_id"], "name": a["name"], "sha256": a["sha256"],
                       "review_status": a.get("review_status") or "UNVERIFIED",
                       "evidence_ids": a.get("evidence_ids", [])} for a in summary["artifacts"]],
        "tasks": tasks, "progress": progress,
        "usage": usage,
    }


def build_dashboard(owner_valid, approve, reject, origin=ORIGIN, *, set_project_pause=None):
    # A single-worker service invalidates browser sessions on restart. Anonymous
    # launch links carry no authority and create no server-side state.
    signing_key = secrets.token_bytes(32)
    sessions = {}
    redeemed = {}
    host_pending = {}
    host_receipts = {}
    host_read_results = {}
    expired_requests = {}
    host_grants = {}
    host_lock = Lock()
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    dist = Path(__file__).resolve().parents[2] / "web-dashboard"

    def require_owner(request):
        if request.headers.get("origin") != origin:
            raise HTTPException(403, "Same-origin action required")
        if not owner_valid(request):
            log.info("owner authentication required")
            raise HTTPException(401, "Owner authentication required")

    def session(request):
        expected = request.query_params.get("project_id")
        entries = []
        for name, token in request.cookies.items():
            if not name.startswith(COOKIE + "_") or (expected and name != COOKIE + "_" + expected):
                continue
            key = hashlib.sha256(token.encode()).digest()
            current = sessions.get(key)
            if current and current[1] > time.monotonic() and name == COOKIE + "_" + current[0]:
                entries.append(current)
        if len(entries) != 1:
            raise HTTPException(401, "Open the dashboard from the host")
        return entries[0]

    def ticket_signature(payload, *, host=False):
        return hmac.digest(signing_key, (b"host:" if host else b"") + payload.encode(), "sha256").hex()

    def launch_url(project_id, request_id=None):
        expires = int(time.time()) + TICKET_SECONDS
        nonce = request_id.replace("-", "") if request_id else secrets.token_hex(16)
        payload = f"{project_id}.{expires}.{nonce}"
        sig = ticket_signature(payload, host=request_id is not None)
        query = f"?host_request={request_id}" if request_id else ""
        return f"{origin}/dashboard/{query}#ticket={payload}.{sig}"

    def remember_expired(request_id, forget_at, now):
        if forget_at > now:
            if len(expired_requests) >= HOST_CAPACITY:
                del expired_requests[next(iter(expired_requests))]
            expired_requests[request_id] = forget_at

    def prune_host(now):
        for request_id in [key for key, deadline in expired_requests.items() if deadline <= now]:
            del expired_requests[request_id]
        for cache in (host_pending, host_read_results, host_receipts):
            expired = [key for key, receipt in cache.items() if receipt.forget_at <= now
                       or (receipt.deadline <= now and receipt.status == "AWAITING_OWNER")]
            for request_id in expired:
                remember_expired(request_id, cache.pop(request_id).forget_at, now)
        for scope in [key for key, deadline in host_grants.items() if deadline <= now]:
            del host_grants[scope]

    def invalidate_missing_project(receipt):
        try:
            Store().get("projects", receipt.project_id)
        except KeyError:
            host_grants.pop(receipt.scope, None)
            receipt.status = UNKNOWN
            receipt.result = None

    def browser_receipt(request, project_id, request_id, receipt, now):
        response = {"project_id": project_id, "request_id": request_id}
        token = request.cookies.get(f"{HOST_COOKIE}_{request_id}", "")
        if (receipt is None or receipt.project_id != project_id or receipt.deadline <= now
                or not token or receipt.browser_digest is None
                or not hmac.compare_digest(receipt.browser_digest, hashlib.sha256(token.encode()).digest())):
            return {**response, "status": UNKNOWN}
        invalidate_missing_project(receipt)
        return {**response, "action": receipt.action, "host": receipt.host, "status": receipt.status}

    def browser_project(request):
        project_id, deadline = session(request)
        if request.query_params.get("project_id") != project_id:
            raise HTTPException(401, "Project session is required")
        return project_id, deadline

    def resolve_host(receipt, now, *, deny=False, grant_deadline=None):
        if deny:
            receipt.status = "DENIED"
            receipt.deadline = now + SESSION_SECONDS
        else:
            # Mark the request spent before a write. An ambiguous outcome never permits another write.
            receipt.status = UNKNOWN
            try:
                if receipt.action in READ_ACTIONS:
                    receipt.result = host_read(receipt)
                    receipt.deadline = grant_deadline
                    host_grants[receipt.scope] = grant_deadline
                else:
                    changed = set_project_pause(receipt.project_id, receipt.action == "pause_project")
                    receipt.result = {"project_id": changed["project_id"], "status": changed["status"]}
                    receipt.deadline = now + SESSION_SECONDS
                receipt.status = "OK"
            except HTTPException as error:
                if error.status_code in (404, 409):
                    receipt.status = "DENIED"
                receipt.deadline = now + SESSION_SECONDS
            except Exception:
                log.warning("Host request outcome could not be established")
                receipt.deadline = now + SESSION_SECONDS
        receipt.url = None
        receipt.forget_at = max(receipt.forget_at, receipt.deadline)

    @app.get("/")
    def dashboard_page():
        html = dist / "cloud-dashboard.html"
        if not html.is_file():
            raise HTTPException(503, "Dashboard build unavailable")
        return FileResponse(html, media_type="text/html")

    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.post("/api/launch")
    def launch(body: Launch):
        return {"url": launch_url(body.project_id), "expires_in": TICKET_SECONDS}

    @app.post("/api/host/request")
    def host_request(request: Request, body: HostRequest = Depends(parse_host_request)):
        proofs = request.headers.getlist("X-CEO-Host-Proof")
        if (len(proofs) != 1 or not re.fullmatch(r"[a-f0-9]{64}", proofs[0])
                or "cookie" in request.headers or "authorization" in request.headers):
            raise HTTPException(422, "Invalid host request proof or transport")
        proof = hashlib.sha256(proofs[0].encode("ascii")).digest()
        project_id, request_id = str(body.project_id), str(body.request_id)
        response = {"project_id": project_id, "action": body.action, "request_id": request_id}
        with host_lock:
            now = time.monotonic()
            prune_host(now)
            receipt = host_receipts.get(request_id) or host_pending.get(request_id) or host_read_results.get(request_id)
            if receipt is None:
                if body.resume or request_id in expired_requests:
                    return {**response, "status": UNKNOWN}
                scope = (project_id, body.host, proof)
                grant_deadline = host_grants.get(scope) if body.action in READ_ACTIONS else None
                receipt = HostReceipt(project_id, body.host, proof, body.action, body.cursor,
                                      now + TICKET_SECONDS, now + SESSION_SECONDS)
                if grant_deadline is not None:
                    # Read-cache eviction never discards owner-approved write receipts or grants.
                    if len(host_read_results) >= HOST_CAPACITY:
                        oldest = next(iter(host_read_results))
                        remember_expired(oldest, host_read_results.pop(oldest).forget_at, now)
                    resolve_host(receipt, now, grant_deadline=grant_deadline)
                    host_read_results[request_id] = receipt
                else:
                    peer = request.client.host if request.client else "unknown"
                    if len(host_pending) >= HOST_CAPACITY or sum(item.peer == peer for item in host_pending.values()) >= HOST_PEER_CAPACITY:
                        raise HTTPException(429, "Too many pending host requests")
                    receipt.peer = peer
                    receipt.url = launch_url(project_id, request_id)
                    host_pending[request_id] = receipt
            if (receipt.project_id, receipt.host, receipt.action, receipt.cursor) != (
                project_id, body.host, body.action, body.cursor
            ) or receipt.deadline <= now or not hmac.compare_digest(receipt.proof_digest, proof):
                return {**response, "status": UNKNOWN}
            if receipt.status == "OK":
                invalidate_missing_project(receipt)
            result = {**response, "status": receipt.status}
            if receipt.status == "AWAITING_OWNER":
                result["url"] = receipt.url
            elif receipt.status == "OK":
                result["result"] = receipt.result
            return result

    @app.get("/api/host/requests/{request_id}")
    def read_host_request(request: Request, request_id: UUID):
        project_id, deadline = browser_project(request)
        request_id = str(request_id)
        with host_lock:
            now = time.monotonic()
            if deadline <= now:
                raise HTTPException(401, "Project session is required")
            prune_host(now)
            return browser_receipt(request, project_id, request_id, host_receipts.get(request_id), now)

    @app.post("/api/host/requests/{request_id}/{operation}")
    def resolve_host_request(request: Request, request_id: UUID, operation: Literal["confirm", "deny"], body: dict):
        project_id, deadline = browser_project(request)
        require_owner(request)
        if body:
            raise HTTPException(422, "Host confirmation requires an empty object")
        request_id = str(request_id)
        with host_lock:
            now = time.monotonic()
            if deadline <= now:
                raise HTTPException(401, "Project session is required")
            prune_host(now)
            receipt = host_receipts.get(request_id)
            response = browser_receipt(request, project_id, request_id, receipt, now)
            if response["status"] != "AWAITING_OWNER":
                return response
            if operation == "confirm" and receipt.action in READ_ACTIONS and receipt.scope not in host_grants and len(host_grants) >= HOST_CAPACITY:
                raise HTTPException(429, "Too many active host grants")
            resolve_host(receipt, now, deny=operation == "deny", grant_deadline=deadline)
            return browser_receipt(request, project_id, request_id, receipt, now)

    @app.post("/api/exchange")
    def exchange(request: Request, body: Exchange):
        require_owner(request)
        parts = body.ticket.split(".")
        if len(parts) != 4:
            raise HTTPException(401, "Invalid launch link")
        project, expiry, nonce, sig = parts
        payload = ".".join(parts[:3])
        if not sig.isascii() or not expiry.isascii() or not expiry.isdigit() or int(expiry) <= time.time():
            raise HTTPException(401, "Invalid or expired launch link")
        request_id = None
        if not hmac.compare_digest(sig, ticket_signature(payload)):
            if not re.fullmatch(r"[a-f0-9]{32}", nonce) or not hmac.compare_digest(sig, ticket_signature(payload, host=True)):
                raise HTTPException(401, "Invalid or expired launch link")
            request_id = str(UUID(hex=nonce))
        with host_lock:
            now = time.monotonic()
            for cache in (sessions, redeemed):
                for key in [key for key, value in cache.items() if value[1] <= now]:
                    del cache[key]
            if sig in redeemed:
                raise HTTPException(409, "Launch link already used")
            if request_id:
                prune_host(now)
                receipt = host_pending.get(request_id)
                if (receipt is None or receipt.status != "AWAITING_OWNER" or receipt.project_id != project
                        or not receipt.url or not hmac.compare_digest(receipt.url.split("#ticket=", 1)[1], body.ticket)):
                    raise HTTPException(401, "Invalid or expired host launch link")
                if len(host_receipts) >= HOST_CAPACITY:
                    raise HTTPException(429, "Too many authenticated host requests")
            try:
                Store().get("projects", project)
            except KeyError:
                raise HTTPException(404, "Project unavailable") from None
            if len(sessions) >= 1024 or len(redeemed) >= 1024:
                raise HTTPException(429, "Too many active dashboard sessions")
            token = secrets.token_urlsafe(32)
            redeemed[sig] = (project, now + TICKET_SECONDS)
            sessions[hashlib.sha256(token.encode()).digest()] = (project, now + SESSION_SECONDS)
            response = JSONResponse({"project_id": project})
            response.set_cookie(COOKIE + "_" + project, token, max_age=SESSION_SECONDS, path="/dashboard",
                                secure=True, httponly=True, samesite="strict")
            if request_id:
                host_token = secrets.token_urlsafe(32)
                receipt.browser_digest = hashlib.sha256(host_token.encode()).digest()
                receipt.peer = None
                host_receipts[request_id] = host_pending.pop(request_id)
                response.set_cookie(f"{HOST_COOKIE}_{request_id}", host_token, max_age=SESSION_SECONDS,
                                    path=f"/dashboard/api/host/requests/{request_id}",
                                    secure=True, httponly=True, samesite="strict")
        log.info("dashboard session opened")
        return response

    @app.get("/api/state")
    def state(request: Request):
        return project_view(session(request)[0])

    @app.get("/api/report")
    def report(request: Request):
        return read_kickoff_report(session(request)[0])

    @app.post("/api/decisions/{decision_id}/{operation}")
    def decide(request: Request, decision_id: UUID, operation: str, body: dict):
        project, _ = session(request)
        require_owner(request)
        if operation == "approve":
            if set(body) != {"requested_action"} or not isinstance(body["requested_action"], dict):
                raise HTTPException(422, "Approval requires the reviewed requested action")
            result = approve(str(decision_id), {"approved_action": body["requested_action"]}, project)
        elif operation == "reject":
            if body:
                raise HTTPException(422, "Rejection requires an empty object")
            result = reject(str(decision_id), project)
        else:
            raise HTTPException(404, "Decision unavailable")
        log.info("owner decision %s %s", operation, result["status"])
        return {"decision_id": result["decision_id"], "status": result["status"]}

    @app.get("/api/events")
    async def events(request: Request, after: int = Query(0, ge=0, le=2**63-1)):
        project, deadline = session(request)
        last = request.headers.get("last-event-id", str(after))
        if not last.isascii() or not last.isdigit() or len(last) > 19 or int(last) > 2**63-1:
            raise HTTPException(400, "Invalid event cursor")
        async def stream():
            position = max(after, int(last))
            db = Store()
            yield "event: snapshot\ndata: {}\n\n"
            while time.monotonic() < deadline and not await request.is_disconnected():
                batch = db.events(project, position)
                for row in batch["items"]:
                    if time.monotonic() >= deadline:
                        return
                    position = row["cursor"]
                    entry = dashboard_event_view(db, row)
                    yield f"id: {position}\nevent: update\ndata: {json.dumps(entry)}\n\n"
                if position >= batch["latest_cursor"]:
                    yield ": keepalive\n\n"
                    await asyncio.sleep(1)
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering":"no"})

    return app
