"""Project-scoped chief-of-staff relay. Run separately from the owner API.

bind/transfer/revoke/export/restore/reconcile are owner commands, never connector actions.
The connector cannot select an owner, create grants, approve or call arbitrary routes.
"""
from datetime import timedelta
from hashlib import sha256
import hmac
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field

from packages.contracts.schemas import new_id, now
from packages.contracts.v2 import Contract, Text
from services.control_plane import host
from services.control_plane.coordinator_gateway import KernelGateway
from services.control_plane.governance import reviewed
from services.control_plane.store import Store
from services.coordinator.core import COORDINATOR, OWNER, digest, guard, primary, utc

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
SCOPES = {"read", "dispatch", "remind"}


@app.exception_handler(RequestValidationError)
async def invalid_input(request, exc):
    return JSONResponse({"detail": "invalid connector action"}, status_code=422)


def pick(row, *keys):
    return {key: row[key] for key in keys if key in row}


def preference(db, mid):
    row = host.get(db, "coordinator_memories", mid)
    if (row["owner_id"] != OWNER or row["status"] != "ACTIVE"
            or row["sensitivity"] not in ("public", "internal") or row["verification_status"] != "USER_STATED"
            or row.get("valid_until") and utc(row["valid_until"]) <= now()):
        raise HTTPException(403, "preference cannot be shared")
    value = pick(row, "memory_id", "normalized_key", "statement", "version", "origin", "sensitivity", "valid_until")
    guard(value)
    return {**value, "source_hash": row.get("imported_source_hash") or digest(row["source_refs"])}


def export_state(db, pid, memory_ids):
    """Move approved preferences and a checkpoint only. Kernel business state stays authoritative."""
    with db.transaction():
        host.locked(db)
        project = host.get(db, "projects", pid)
        state = {"schema": "chief-of-staff/1", "project_id": pid, "owner_id": OWNER,
                 "coordinator_id": COORDINATOR, "project_hash": digest(pick(project, "title", "goal")),
                 "preferences": [preference(db, mid) for mid in memory_ids]}
        cursor = primary(db, pid)["cursor"]
        events = db.events(pid, after=max(0, cursor - 1), limit=1)["items"]
        state["event_id"] = events[0]["event_id"] if cursor else None
        return {"state": state, "sha256": digest(state)}


def restore_state(db, pid, state, expected_hash):
    """Compare with an independently supplied digest and map event identity across stores."""
    if (digest(state) != expected_hash or state.get("schema") != "chief-of-staff/1"
            or state.get("project_id") != pid or state.get("owner_id") != OWNER
            or state.get("coordinator_id") != COORDINATOR):
        raise HTTPException(409, "untrusted or mismatched handoff")
    guard(state)
    with db.transaction():
        host.locked(db)
        project = host.get(db, "projects", pid)
        if state["project_hash"] != digest(pick(project, "title", "goal")):
            raise HTTPException(409, "project does not match")
        current = primary(db, pid)
        if current.get("restored") == expected_hash:
            return current["import_receipt"]
        if current.get("setting_id"):
            raise HTTPException(409, "restore into an unbound project only")
        cursor = 0
        if state["event_id"]:
            with db.connect() as conn:
                match = conn.execute("SELECT cursor FROM events WHERE project_id=? AND event_id=?",
                                     (pid, state["event_id"])).fetchone()
            if not match:
                raise HTTPException(409, "Kernel does not contain this project checkpoint")
            cursor = match["cursor"]
        for item in state["preferences"]:
            if any(row["status"] == "ACTIVE" and row["normalized_key"] == item["normalized_key"]
                   for row in db.list("coordinator_memories", "owner_id", OWNER)):
                raise HTTPException(409, "existing preference requires owner reconciliation")
            db.insert("coordinator_memories", {**pick(item, "memory_id", "normalized_key", "statement", "version",
                      "origin", "sensitivity", "valid_until"), "owner_id": OWNER, "status": "ACTIVE",
                      "verification_status": "USER_STATED", "imported_source_hash": item["source_hash"],
                      "source_refs": [{"kind": "approved_handoff", "sha256": item["source_hash"]}]})
            if preference(db, item["memory_id"]) != item:
                raise HTTPException(409, "preference version mismatch")
        receipt = {"project_id": pid, "cursor": cursor, "sha256": expected_hash, "count": len(state["preferences"])}
        db.insert("settings", {"setting_id": "secretary-primary:" + pid, "kind": "self", "epoch": 0,
                               "cursor": cursor, "restored": expected_hash, "import_receipt": receipt})
        host.emit(db, pid, "SECRETARY_RESTORED", receipt)
        return receipt


def bind(db, pid, kind, credential, scopes, memory_ids=(), artifact_ids=(), *, lifetime=3600):
    if (kind not in ("self", "dot", "muse") or not set(scopes) <= SCOPES or "read" not in scopes
            or not 1 <= lifetime <= 86400 or not 32 <= len(credential) <= 512 or not credential.isascii()
            or any(c.isspace() for c in credential)):
        raise HTTPException(422, "invalid binding")
    verifier = sha256(credential.encode()).hexdigest()
    with db.transaction():
        host.locked(db)
        host.get(db, "projects", pid)
        if db.list("settings", "credential_hash", verifier):
            raise HTTPException(409, "each connection needs a distinct credential")
        for mid in memory_ids:
            preference(db, mid)
        for aid in artifact_ids:
            reviewed(db, aid, pid)
        cid = new_id()
        receipt = {"connection_id": cid, "project_id": pid, "entry": kind, "scopes": sorted(set(scopes)),
                   "coordinator_id": COORDINATOR, "owner_id": OWNER,
                   "expires_at": (now() + timedelta(seconds=lifetime)).isoformat()}
        db.insert("settings", {**receipt, "setting_id": "secretary-connection:" + cid, "credential_hash": verifier,
                               "kind": "secretary_connection", "enabled": True,
                               "memory_ids": list(memory_ids), "artifact_ids": list(artifact_ids)})
        host.emit(db, pid, "SECRETARY_BOUND", receipt)
        return receipt


def available(connection, pid):
    return (connection.get("kind") == "secretary_connection" and connection["enabled"]
            and connection["project_id"] == pid and connection["owner_id"] == OWNER
            and connection["coordinator_id"] == COORDINATOR and utc(connection["expires_at"]) > now())


def transfer(db, pid, connection_id, expected_epoch):
    with db.transaction():
        host.locked(db)
        current = primary(db, pid)
        if current["epoch"] != expected_epoch:
            raise HTTPException(409, "handoff epoch changed")
        entry = host.get(db, "settings", "secretary-connection:" + connection_id)
        if not available(entry, pid) or set(entry["scopes"]) != SCOPES:
            raise HTTPException(403, "this connection cannot assume active duties")
        for mid in entry["memory_ids"]:
            preference(db, mid)
        for aid in entry["artifact_ids"]:
            reviewed(db, aid, pid)
        change = {"connection_id": connection_id, "kind": entry["entry"], "epoch": expected_epoch + 1,
                  "cursor": current["cursor"], "project_id": pid}
        if current.get("setting_id"):
            db.update("settings", current["setting_id"], change)
        else:
            db.insert("settings", {"setting_id": "secretary-primary:" + pid, **change})
        host.emit(db, pid, "SECRETARY_TRANSFERRED", {**change, "from_connection": current.get("connection_id")})
        return change


def revoke(db, pid, connection_id):
    with db.transaction():
        host.locked(db)
        key = "secretary-connection:" + connection_id
        entry = host.get(db, "settings", key)
        if entry["project_id"] != pid:
            raise HTTPException(403, "wrong project")
        db.update("settings", key, {"enabled": False})
        current = primary(db, pid)
        if current.get("connection_id") == connection_id:
            db.update("settings", current["setting_id"], {"kind": "paused", "connection_id": None,
                                                         "epoch": current["epoch"] + 1})
        return host.emit(db, pid, "SECRETARY_REVOKED", {"connection_id": connection_id})


def snapshot(db, entry, current):
    pid = entry["project_id"]
    project = host.get(db, "projects", pid)
    preferences, artifacts, unavailable = [], [], []
    for mid in entry["memory_ids"]:
        try:
            preferences.append(preference(db, mid))
        except HTTPException:
            unavailable.append("preference")
    for aid in entry["artifact_ids"]:
        try:
            _, item, _ = reviewed(db, aid, pid)
            artifacts.append(pick(item, "name", "artifact_id", "version", "sha256"))
        except HTTPException:
            unavailable.append("artifact")
    tasks = db.list("tasks", "project_id", pid)
    result = {**pick(project, "project_id", "title", "status"), "coordinator_id": COORDINATOR,
              "primary": current.get("connection_id") == entry["connection_id"], "epoch": current["epoch"],
              "preferences": preferences, "artifacts": artifacts, "withheld": unavailable,
              "tasks": [pick(task, "task_id", "title", "status", "dependencies") for task in tasks],
              "progress": {"done": sum(task["status"] == "DONE" for task in tasks), "total": len(tasks)},
              "open_items": [pick(r, "item_id", "reason") for r in db.list("coordinator_open_items", "project_id", pid)
                             if r["owner_id"] == OWNER and r["status"] == "OPEN"],
              "decisions": [pick(d, "decision_id", "reason", "status") for d in db.list("decisions", "project_id", pid)
                            if d["status"] == "PENDING"],
              "reminders": [pick(s, "schedule_id", "title", "due_at") for s in db.list("coordinator_schedules", "project_id", pid)
                            if s["owner_id"] == OWNER and s["status"] == "ACTIVE"],
              "cursor": current["cursor"], "latest_cursor": db.events(pid, limit=1)["latest_cursor"],
              "review_note": "未经人工抽验"}
    guard(result)
    return result


def delivery_receipt(row):
    return pick(row, "delivery_id", "status", "schedule_id", "occurrence", "trigger_id", "receipt")


def take(db, entry, epoch, sid):
    pid = entry["project_id"]
    schedule = host.get(db, "coordinator_schedules", sid)
    if schedule.get("project_id") != pid or schedule["owner_id"] != OWNER:
        raise HTTPException(403, "wrong schedule")
    due = utc(schedule["due_at"])
    if (schedule["status"] != "ACTIVE" or due > now()
            or host.get(db, "projects", pid)["status"] != "ACTIVE"):
        raise HTTPException(409, "not due or inactive")
    occurrence = due.isoformat()
    key = "secretary-delivery:" + digest([sid, occurrence])
    previous = db.list("settings", "setting_id", key)
    if previous and previous[0]["status"] != "RETRY_AUTHORIZED":
        return delivery_receipt(previous[0])
    if host.get(db, "coordinator_profiles", OWNER)["proactive_mode"] != "assist":
        raise HTTPException(403, "proactive delivery disabled")
    if any(not row["enabled"] for row in db.list("settings", "setting_id", "execution")):
        raise HTTPException(409, "execution paused")
    if previous:
        trigger_id = previous[0]["trigger_id"]
    else:
        old = next((t for t in db.list("coordinator_triggers", "source_id", sid)
                    if t["kind"] == "schedule" and utc(t["due_at"]) == due), None)
        # The local scheduler may already have recorded this occurrence before the transfer.
        if old and (old.get("notify") is not False or old.get("fencing_token") or
                    (old["gate"], old["semantic_status"]) not in {
                        ("NOT_DUE", "NOT_REQUESTED"), ("OBSERVE", "NOT_REQUESTED"),
                        ("PASS", "HOST_ASSESSMENT_REQUIRED")}):
            raise HTTPException(409, "existing routine must be reconciled first")
        marker = {"gate": "PASS", "semantic_status": "RELAY_CLAIMED", "notify": False}
        if old:
            trigger_id = old["trigger_id"]
            db.update("coordinator_triggers", trigger_id, marker)
        else:
            trigger = db.insert("coordinator_triggers", {**marker, "kind": "schedule", "owner_id": OWNER,
                "source_id": sid, "due_at": occurrence, "event_key": "schedule:" + sid + ":" + occurrence,
                "dedupe_key": "trigger:" + key, "fingerprint": digest({"schedule_id": sid, "scheduled_at": occurrence}),
                "input_hash": digest(key)})
            trigger_id = trigger["trigger_id"]
    # Commit an uncertain delivery before exposing the payload. A lost response never auto-retries.
    run = {"delivery_id": new_id(), "status": "UNKNOWN", "project_id": pid, "schedule_id": sid,
           "trigger_id": trigger_id, "connection_id": entry["connection_id"], "epoch": epoch,
           "occurrence": occurrence, "receipt": None}
    if previous:
        db.update("settings", key, run)
    else:
        db.insert("settings", {**run, "setting_id": key, "kind": "secretary_delivery"})
    host.emit(db, pid, "SECRETARY_DELIVERY_STARTED", delivery_receipt(run))
    return {**delivery_receipt(run), "payload": pick(schedule, "title", "due_at")}


def reconcile(db, pid, delivery_id, outcome, receipt, *, sender=None):
    guard(receipt)
    if outcome not in ("DELIVERED", "RETRY_AUTHORIZED") or not receipt.strip():
        raise HTTPException(422, "receiver evidence required")
    with db.transaction():
        host.locked(db)
        rows = db.list("settings", "delivery_id", delivery_id)
        if not rows or rows[0].get("kind") != "secretary_delivery" or rows[0]["project_id"] != pid:
            raise HTTPException(403, "delivery unavailable")
        run = rows[0]
        if sender and ((run["connection_id"], run["epoch"]) != sender or outcome != "DELIVERED"):
            raise HTTPException(403, "owner reconciliation required")
        if run["status"] == outcome and run["receipt"] == receipt:
            return delivery_receipt(run)
        if run["status"] != "UNKNOWN":
            raise HTTPException(409, "delivery already reconciled")
        row = db.update("settings", run["setting_id"], {"status": outcome, "receipt": receipt})
        host.emit(db, pid, "SECRETARY_RECONCILED", delivery_receipt(row))
        return delivery_receipt(row)


class Call(Contract):
    action: Literal["snapshot", "artifact", "intent", "cursor", "take", "ack"]
    artifact_id: Text | None = None
    epoch: int | None = Field(default=None, strict=True, gt=0)
    cursor: int | None = Field(default=None, strict=True, ge=0)
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    instruction: str | None = Field(default=None, min_length=1, max_length=4000)
    schedule_id: Text | None = None
    delivery_id: Text | None = None
    receipt: str | None = Field(default=None, min_length=1, max_length=200)


def dispatch(db, entry, body):
    pid = entry["project_id"]
    current = primary(db, pid)
    expected = {"snapshot": (), "artifact": ("artifact_id",), "intent": ("epoch", "request_id", "instruction"),
                "cursor": ("epoch", "cursor"), "take": ("epoch", "schedule_id"),
                "ack": ("epoch", "delivery_id", "receipt")}
    fields = body.model_dump(exclude_none=True)
    if set(fields) != {"action", *expected[body.action]}:
        raise HTTPException(422, "action payload does not match contract")
    guard(fields)
    if body.action == "snapshot":
        return snapshot(db, entry, current)
    if body.action == "artifact":
        if body.artifact_id not in entry["artifact_ids"]:
            raise HTTPException(403, "not shared")
        _, item, data = reviewed(db, body.artifact_id, pid)
        return {**pick(item, "name", "artifact_id", "version", "sha256"), "content": data.decode()}
    sender = (entry["connection_id"], body.epoch)
    scope = "remind" if body.action in ("take", "ack") else "dispatch"
    if scope not in entry["scopes"] or (current.get("connection_id"), current["epoch"]) != sender:
        raise HTTPException(403, "current dispatch authority required")
    if body.action == "cursor":
        if body.cursor < current["cursor"] or (body.cursor and not any(e["cursor"] == body.cursor for e in
                db.events(pid, after=body.cursor - 1, limit=1)["items"])):
            raise HTTPException(409, "cursor must advance within this project")
        db.update("settings", current["setting_id"], {"cursor": body.cursor})
        return {"cursor": body.cursor}
    if body.action == "take":
        return take(db, entry, body.epoch, body.schedule_id)
    if body.action == "ack":
        return reconcile(db, pid, body.delivery_id, "DELIVERED", body.receipt, sender=sender)
    command_id = "relay:" + digest([pid, body.request_id])
    proposal = {"project_id": pid, "reason": body.instruction, "requested_action": {"type": "project_instruction"}}
    result = KernelGateway(db).call("decision", proposal, command_id, connection=sender)
    return {**pick(result, "project_id", "decision_id", "status"), "request_id": body.request_id}


@app.post("/v1/projects/{pid}/call")
def call(pid: str, body: Call, request: Request, authorization: str = Header(default="")):
    if request.query_params or not authorization.startswith("Bearer ") or len(request.headers.getlist("authorization")) != 1:
        raise HTTPException(403, "invalid connector")
    verifier = sha256(authorization[7:].encode()).hexdigest()
    db = Store()
    with db.transaction():
        host.locked(db)
        rows = db.list("settings", "credential_hash", verifier)
        if (len(rows) != 1 or not hmac.compare_digest(rows[0]["credential_hash"], verifier)
                or not available(rows[0], pid)):
            raise HTTPException(403, "connection unavailable")
        result = dispatch(db, rows[0], body)
        guard(result)
        return result
