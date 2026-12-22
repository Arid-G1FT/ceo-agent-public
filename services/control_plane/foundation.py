import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from packages.contracts.schemas import new_id, now
from services.control_plane.domain import DomainError, params_hash
from services.control_plane.store import Store


router = APIRouter(prefix="/api/v1")


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def public_device(device):
    return {key: value for key, value in device.items() if key != "token_hash"}


def authenticate(token):
    if not token:
        raise HTTPException(401, "device authentication required")
    matches = [item for item in Store().list("devices") if item["token_hash"] == token_hash(token)]
    if not matches or matches[0]["status"] != "ACTIVE":
        raise HTTPException(401, "device session is invalid or revoked")
    return matches[0]


def require_token(request):
    return authenticate(request.headers.get("X-Device-Token"))


def expected_version(value):
    if value is None:
        raise HTTPException(428, "If-Match entity version is required")
    try:
        return int(value.strip('"'))
    except ValueError as error:
        raise HTTPException(422, "If-Match must contain an integer version") from error


def domain_error(error):
    raise HTTPException(409, str(error))


class DeviceInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    platform: str = "web"


@router.post("/identity/devices", status_code=201)
def register_device(body: DeviceInput):
    db = Store()
    token = secrets.token_urlsafe(32)
    device = db.insert("devices", {
        "name": body.name, "platform": body.platform, "owner_id": "owner",
        "token_hash": token_hash(token), "status": "ACTIVE",
        "session_expires_at": (now() + timedelta(days=30)).isoformat(),
    })
    return {"device": public_device(device), "session_token": token, "token_display": "only_once"}


@router.get("/identity/devices")
def list_devices(request: Request):
    require_token(request)
    return [public_device(item) for item in Store().list("devices")]


@router.post("/identity/devices/{device_id}/session")
def refresh_device(device_id: str, request: Request):
    current = require_token(request)
    if current["device_id"] != device_id:
        raise HTTPException(403, "cannot refresh another device")
    token = secrets.token_urlsafe(32)
    device = Store().update("devices", device_id, {
        "token_hash": token_hash(token), "session_expires_at": (now() + timedelta(days=30)).isoformat(),
    })
    return {"device": public_device(device), "session_token": token, "token_display": "only_once"}


@router.post("/identity/devices/{device_id}/revoke")
def revoke_device(device_id: str, request: Request, if_match: str | None = Header(None)):
    current = require_token(request)
    if current["device_id"] != device_id:
        raise HTTPException(403, "cannot revoke another device")
    try:
        device = Store().update("devices", device_id, {"status": "REVOKED"}, expected_version(if_match))
    except DomainError as error:
        domain_error(error)


@router.post("/coordinator/route")
def route_message(body: dict):
    message = str(body.get("message", "")).strip()
    if not message:
        raise HTTPException(422, "message is required")
    if any(word in message for word in ("每天", "定时", "日报", "晨报")):
        route, profile, project, model = "ROUTINE", "workflow_worker", False, False
    elif any(word in message for word in ("固定工作流", "去重", "清洗", "转换")):
        route, profile, project, model = "WORKFLOW", "workflow_worker", False, False
    elif any(word in message for word in ("多角色", "团队", "并行", "软件项目", "多级")):
        route, profile, project, model = "PROJECT", "project_manager", True, True
    else:
        route, profile, project, model = "CONVERSATION", "router", False, True
    return {
        "route": route, "runtime_profile": profile, "project_required": project,
        "model_required": model, "side_effects": False, "max_steps": 1 if not project else 6,
        "stop_condition": "answer_ready" if not project else "acceptance_or_decision",
    }


class PermissionInput(BaseModel):
    node_id: str
    capability: str
    action: str = "read"
    resource: str
    params: dict = {}
    environment: str = "local"


def normalized(resource):
    path = PurePosixPath(resource)
    if not resource or "\\" in resource or path.is_absolute() or ".." in path.parts or ":" in path.parts[0]:
        raise DomainError("invalid or escaping resource path")
    return path


def within(resource, root):
    return resource == root or root in resource.parents


@router.post("/permissions/check")
def check_permission(body: PermissionInput):
    return evaluate_permission(Store(), body)


def evaluate_permission(db, body, *, exact_resource=False):
    try:
        node = db.get("responsibility_nodes", body.node_id)
        contracts = db.list("responsibility_contracts", "node_id", body.node_id)
        resource = normalized(body.resource)
    except (KeyError, DomainError) as error:
        return {"decision": "DENY", "reason_code": "RESOURCE_OUT_OF_SCOPE", "message": str(error)}
    if node["status"] != "ACTIVE" or not contracts or body.capability not in contracts[-1].get("permissions", []):
        return {"decision": "DENY", "reason_code": "CAPABILITY_NOT_DELEGATED"}
    for grant in db.list("policy_grants", "node_id", body.node_id):
        try:
            root = normalized(grant["resource_root"])
            if grant["status"] != "ACTIVE" or datetime.fromisoformat(grant["expires_at"]) <= now():
                continue
            if grant["capability"] != body.capability or body.action not in grant["actions"]:
                continue
            parameters_match = grant["environment"] == body.environment and grant["params_hash"] == params_hash(body.params)
            if exact_resource and (resource != root or not parameters_match):
                continue
            if not parameters_match:
                return {"decision": "REQUIRE_APPROVAL", "reason_code": "PARAMETERS_CHANGED"}
            if not within(resource, root):
                return {"decision": "DENY", "reason_code": "RESOURCE_OUT_OF_SCOPE"}
            return {"decision": "ALLOW", "grant_id": grant["grant_id"], "rule": "exact_approved_parameters"}
        except DomainError:
            return {"decision": "DENY", "reason_code": "INVALID_GRANT"}
    return {"decision": "REQUIRE_APPROVAL", "reason_code": "GRANT_REQUIRED", "side_effects": False}


@router.post("/permissions/grants", status_code=201)
def issue_policy_grant(body: dict):
    db = Store()
    try:
        decision = db.get("decisions", body["decision_id"])
        node = db.get("responsibility_nodes", body["node_id"])
        contract = db.list("responsibility_contracts", "node_id", node["node_id"])[-1]
    except (KeyError, IndexError):
        raise HTTPException(404, "decision, node or contract not found")
    if decision["status"] != "APPROVED" or decision["project_id"] != node["project_id"]:
        raise HTTPException(409, "an approved decision in the same project is required")
    action = decision["approved_action"]
    if action.get("capability") not in contract.get("permissions", []):
        raise HTTPException(403, "capability exceeds responsibility contract")
    try:
        root = normalized(action["resource_path"])
    except (KeyError, DomainError) as error:
        raise HTTPException(422, str(error))
    grant = db.insert("policy_grants", {
        "project_id": node["project_id"], "node_id": node["node_id"],
        "decision_id": decision["decision_id"], "capability": action["capability"],
        "actions": action.get("actions", ["read"]), "resource_root": str(root),
        "environment": action.get("environment", "local"), "params_hash": params_hash(action.get("params", {})),
        "expires_at": (now() + timedelta(hours=1)).isoformat(), "status": "ACTIVE",
    })
    db.event(node["project_id"], "GRANT_ISSUED", {"grant_id": grant["grant_id"], "node_id": node["node_id"]}, new_id())
    return grant


@router.get("/permissions/grants/{grant_id}")
def get_policy_grant(grant_id):
    try:
        return Store().get("policy_grants", grant_id)
    except KeyError:
        raise HTTPException(404, "grant not found")


@router.get("/projects/{project_id}/responsibilities")
def list_nodes(project_id):
    return Store().list("responsibility_nodes", "project_id", project_id)


@router.get("/responsibilities/{node_id}")
def get_node(node_id):
    try:
        return Store().get("responsibility_nodes", node_id)
    except KeyError:
        raise HTTPException(404, "node not found")


def descendant_ids(db, root_id):
    nodes = db.list("responsibility_nodes")
    result, queue = {root_id}, [root_id]
    while queue:
        parent = queue.pop(0)
        children = [item["node_id"] for item in nodes if item.get("parent_node_id") == parent]
        queue.extend(child for child in children if child not in result)
        result.update(children)
    return result


@router.post("/responsibilities/{node_id}/revoke")
def revoke_node(node_id):
    from services.control_plane.host import locked

    db = Store()
    with db.transaction():
        locked(db)
        return revoke_node_in_transaction(db, node_id)


def revoke_node_in_transaction(db, node_id, project_id=None):
    try:
        root = db.get("responsibility_nodes", node_id)
    except KeyError:
        raise HTTPException(404, "node not found")
    ids = descendant_ids(db, node_id)
    if project_id is not None and any(db.get("responsibility_nodes", key)["project_id"] != project_id for key in ids):
        raise HTTPException(422, "scale down requires a project node and descendants")
    for current_id in ids:
        db.update("responsibility_nodes", current_id, {"status": "CANCELLED"})
        for grant in db.list("policy_grants", "node_id", current_id):
            if grant["status"] == "ACTIVE":
                db.update("policy_grants", grant["grant_id"], {"status": "REVOKED"})
        for task in db.list("tasks", "node_id", current_id):
            if task["status"] not in ("DONE", "CANCELLED"):
                if project_id is not None and task["project_id"] != project_id:
                    raise HTTPException(422, "scale down requires project tasks")
                db.update("tasks", task["task_id"], {"status": "CANCELLED"})
                for attempt_id in task["attempt_ids"]:
                    attempt = db.get("attempts", attempt_id)
                    if project_id is not None and attempt["task_id"] != task["task_id"]:
                        raise HTTPException(422, "scale down requires project attempts")
                    if attempt["status"] in ("RUNNING", "SUSPENDED", "PENDING"):
                        if attempt.get("provider") == "host":
                            from services.control_plane.host import cancel_host_attempt
                            cancel_host_attempt(db, attempt, task)
                        else:
                            db.update("attempts", attempt_id, {"status": "CANCELLED", "cleanup_status": "CLEANED"})
    db.event(root["project_id"], "RESPONSIBILITY_REVOKED", {"node_id": node_id, "descendants": sorted(ids)}, new_id())
    return {"status": "REVOKED", "node_ids": sorted(ids)}


@router.post("/attempts/{attempt_id}/callbacks")
def provider_callback(attempt_id, body: dict):
    db = Store()
    try:
        attempt = db.check_fencing(attempt_id, body.get("fencing_token", ""))
    except (KeyError, DomainError) as error:
        raise HTTPException(409, str(error))
    status = body.get("status")
    if attempt.get("provider") == "host":
        raise HTTPException(409, "Host results require the V2 result contract")
    if status not in ("SUBMITTED", "FAILED", "CANCELLED") or not body.get("provider_event_id"):
        raise HTTPException(422, "provider_event_id and a non-DONE terminal status are required")
    task = db.get("tasks", attempt["task_id"])
    dedupe = f"kimi:{body['provider_event_id']}"
    existing = db.list("provider_events", "dedupe_key", dedupe)
    if existing:
        return {"event_id": existing[0]["event_id"], "duplicate": True}
    with db.transaction():
        event_id = new_id()
        event = db.event(task["project_id"], "PROVIDER_CALLBACK", {
            "attempt_id": attempt_id, "status": status, "provider_event_id": body["provider_event_id"],
        }, event_id)
        db.update("attempts", attempt_id, {"status": status, "reconciliation_status": "RECONCILED"})
        db.insert("provider_events", {
            "provider_event_id": hashlib.sha256(dedupe.encode()).hexdigest(), "event_id": event_id,
            "dedupe_key": dedupe, "attempt_id": attempt_id, "status": status,
        })
    return {"event_id": event["event_id"], "duplicate": False, "reconciled": True}


@router.get("/capabilities")
def capabilities():
    return [
        {"capability": "fake.execute", "risk": "low", "status": "supported", "side_effects": "local_artifact"},
        {"capability": "kimi.text", "risk": "medium", "status": "partial", "coverage": "L1; parallel receipts failed"},
        {"capability": "deerflow", "risk": "medium", "status": "unverified", "coverage": "L0 only"},
        {"capability": "computer_use", "risk": "high", "status": "disabled"},
    ]
