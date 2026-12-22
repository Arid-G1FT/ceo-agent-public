"""DSH stream admission and accounting. No API keys or provider calls in the Kernel."""
from datetime import datetime
import hashlib
import hmac
import os
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field

from packages.contracts.schemas import new_id, now
from packages.contracts.v2 import Contract, Text, Usage
from services.control_plane import governance, host_common as host, meter as billing
from services.control_plane.store import Store

router = APIRouter(prefix="/api/v2/host")


class Route(Contract):
    provider: Text
    model: Text


class Policy(Contract):
    routes: list[Route] = Field(min_length=1, max_length=50)
    max_call_tokens: int = Field(gt=0, strict=True)


def authorize(db, pid, routes, *, requests, tokens, expires, meter=None, offline=False, parallel=False):
    """Install an operator-approved ceiling. Replacement does not erase old calls."""
    limits = {"tokens": tokens, "requests": requests}
    if type(parallel) is not bool or type(offline) is not bool or (parallel and offline):
        raise HTTPException(422, "parallel metering requires an explicit real-provider approval")
    if (expires.tzinfo is None or expires <= now() or not routes or len(routes) > 50
            or any(type(v) is not int or v <= 0 for v in limits.values())):
        raise HTTPException(422, "time-bounded positive call and token limits required")
    approved = [Route.model_validate(r).model_dump() for r in routes]
    if offline is True and meter is not None:
        raise HTTPException(422, "offline adapters cannot use real provider attestations")
    proof = None if offline is True else billing.validate(meter)
    host.reject_secret(approved)
    with db.transaction():
        host.locked(db)
        host.get(db, "projects", pid)
        if proof:
            billing.window(db, pid, proof, approved)
        key = "dsh-routes:" + pid
        changes = {"grant_id": new_id(), "routes": approved, "enabled": True, "meter": proof,
                   "mode": "OFFLINE" if proof is None else "METERED", "parallel": parallel,
                   "limits": limits, "expires_at": expires.isoformat()}
        host.emit(db, pid, "MODEL_ROUTES_AUTHORIZED", changes)
        if db.list("settings", "setting_id", key):
            return db.update("settings", key, changes)
        return db.insert("settings", {"setting_id": key, **changes})


def revoke(db, pid):
    with db.transaction():
        host.locked(db)
        entry = db.update("settings", "dsh-routes:" + pid, {"enabled": False})
        host.emit(db, pid, "MODEL_ROUTES_REVOKED", {"grant_id": entry["grant_id"]})


def grant(db, pid, expected=None):
    rows = db.list("settings", "setting_id", "dsh-routes:" + pid)
    if (not rows or not rows[0]["enabled"] or datetime.fromisoformat(rows[0]["expires_at"]) <= now()
            or expected is not None and rows[0]["grant_id"] != expected):
        raise HTTPException(403, "no active owner route authorization")
    if rows[0].get("meter"):
        billing.window(db, pid, rows[0]["meter"], rows[0]["routes"])
    return rows[0]


def freeze(db, task, contract, cap):
    policy = task["routing_policy"]
    approval = grant(db, task["project_id"])
    budget = contract["budget_limit"]
    if (cap["identity"]["harness"] != "dsh" or cap["model"] not in [r["model"] for r in policy["routes"]]
            or not all(r in approval["routes"] for r in policy["routes"])
            or any(type(budget.get(k)) is not int or budget[k] <= 0 for k in ("tokens", "requests"))):
        raise HTTPException(403, "DSH routing requires an approved route and bounded responsibility")
    if approval["meter"] and approval["meter"]["max_tokens"] > policy["max_call_tokens"]:
        raise HTTPException(403, "provider bound exceeds work order")
    if approval["meter"] and "window_id" in approval["meter"]:
        policy = {**policy, "max_call_tokens": approval["meter"]["max_tokens"]}
    return {**policy, "grant_id": approval["grant_id"], "mode": approval["mode"], "parallel": approval["parallel"],
            "allowlist_sha256": host.fingerprint(approval["routes"]),
            "limits": approval["limits"], "expires_at": approval["expires_at"]}


class Reserve(governance.Lease):
    session_id: Text
    call_id: Text
    turn: int = Field(ge=0, strict=True)
    step: int = Field(ge=0, strict=True)
    route: Route


class Settle(governance.Lease):
    call_id: Text
    outcome: Literal["SUCCESS", "FAILED", "ABORTED"]
    actual: Route | None = None
    observation: Literal["DSH_ADAPTER", "PROVIDER", "UNAVAILABLE"]
    usage: Usage = Usage()


def require_runtime(x_ceo_dsh_proof: str = Header(default="")):
    """The generic host tool and model have no settlement authority."""
    digest = os.environ.get("CEO_AGENT_DSH_HOST_SHA256", "")
    actual = hashlib.sha256(x_ceo_dsh_proof.encode()).hexdigest()
    if len(x_ceo_dsh_proof) < 32 or not hmac.compare_digest(actual, digest):
        raise HTTPException(403, "managed DSH runtime required")


def routed(db, attempt_id, body):
    record = governance.active(db, attempt_id, body)
    if not record["order"]["task_input"].get("routing_policy"):
        raise HTTPException(403, "order does not authorize managed DSH calls")
    return record


def totals(db, order):
    project, node = ({"requests": 0, "tokens": 0} for _ in range(2))
    for record in db.list("host_work_orders", "order.project_id", order["project_id"]):
        for call in billing.order_charges(record):
            counters = [project] if "call_id" in call else []
            if record["order"]["node_id"] == order["node_id"]:
                counters.append(node)
            for counter in counters:
                counter["requests"] += 1
                counter["tokens"] += billing.tokens_used(call)
    return {"project_usage": project, "node_usage": node}


@router.post("/attempts/{attempt_id}/route-status")
def status(attempt_id: str, body: governance.Lease):
    db = Store()
    with db.transaction():
        host.locked(db)
        record = routed(db, attempt_id, body)
        order = record["order"]
        return {**totals(db, order), "calls": record.get("calls", []), "session_id": body.identity.provider_session_id,
                "policy": order["task_input"]["routing_policy"]}


def active_siblings(db, order):
    """Derive eligible outstanding calls from the Kernel, never the model or the host payload."""
    policy = order["task_input"]["routing_policy"]
    if not policy.get("parallel"):
        return {}
    held = {}
    for work in db.list("host_work_orders", "order.project_id", order["project_id"]):
        other = work["order"]
        aid = other["attempt_id"]
        if (aid == order["attempt_id"] or other["task_input"].get("routing_policy", {}).get("grant_id")
                != policy["grant_id"]):
            continue
        for call in work.get("calls", []):
            if call["status"] == "RESERVED" and call.get("budget_receipt"):
                try:
                    governance.active(db, aid, governance.Lease(**{k: other[k] for k in governance.Lease.model_fields}))
                except HTTPException:
                    continue
                held[call["budget_receipt"]] = (aid, "DSH:" + call["call_id"], call["reserved_tokens"])
    return held


def reserve_once(db, record, body):
    order = record["order"]
    policy = order["task_input"]["routing_policy"]
    if body.session_id != order["identity"]["provider_session_id"]:
        raise HTTPException(403, "wrong session")
    proposal = body.model_dump(exclude=set(governance.Lease.model_fields))
    host.reject_secret(proposal)
    if proposal["route"] not in policy["routes"]:
        raise HTTPException(403, "route outside approved set")
    calls = record.get("calls", [])
    if not calls and order["task_input"].get("initial_route", proposal["route"]) != proposal["route"]:
        raise HTTPException(403, "first dispatch differs from claimed route")
    for call in calls:
        if call["call_id"] == body.call_id:
            if any(call[key] != value for key, value in proposal.items()):
                raise HTTPException(409, "call id conflict")
            return {**call, "dispatch": False}
        if (call["turn"], call["step"]) == (body.turn, body.step) and call["route"] != proposal["route"]:
            raise HTTPException(409, "a prepared step and retries must use the same route")
        if call["status"] in ("RESERVED", "MISMATCH", "OVER_LIMIT"):
            raise HTTPException(409, "prior dispatch requires reconciliation")
    if calls and (body.turn, body.step) < (calls[-1]["turn"], calls[-1]["step"]):
        raise HTTPException(409, "step already superseded")
    estimates = totals(db, order)
    for used, ceiling in [(estimates["project_usage"], policy["limits"]),
                          (estimates["node_usage"], order["responsibility"]["budget_limit"])]:
        if (used["requests"] + 1 > ceiling["requests"]
                or used["tokens"] + policy["max_call_tokens"] > ceiling["tokens"]):
            raise HTTPException(409, "insufficient unreserved budget")
    row = {**proposal, "attempt_id": order["attempt_id"], "status": "RESERVED", "reserved_at": now().isoformat(),
           "mode": policy["mode"],
           "reserved_tokens": policy["max_call_tokens"], "allowlist_sha256": policy["allowlist_sha256"],
           "usage": {"status": "UNAVAILABLE"}, "cost_status": "PENDING"}
    if policy["mode"] == "METERED":
        approval = grant(db, order["project_id"], policy["grant_id"])
        billing.reserve_order(db, order, "DSH:" + body.call_id, row, approval["meter"], proposal["route"],
                              active_siblings=active_siblings(db, order))
    db.update("host_work_orders", order["attempt_id"], {"calls": [*calls, row]})
    db.update("attempts", order["attempt_id"], {"reconciliation_status": "PENDING"})
    host.emit(db, order["project_id"], "MODEL_CALL_RESERVED", row)
    return {**row, "dispatch": True}


@router.post("/attempts/{attempt_id}/route-reserve", dependencies=[Depends(require_runtime)])
def reserve(attempt_id: str, body: Reserve):
    db = Store()
    with db.transaction():
        host.locked(db)
        record = routed(db, attempt_id, body)
        try:
            return reserve_once(db, record, body)
        except HTTPException as exc:
            host.emit(db, record["order"]["project_id"], "MODEL_ROUTE_DENIED",
                      {"attempt_id": attempt_id, "reason": exc.detail, "proposal_hash": host.fingerprint(body.route.model_dump())})
            # Commit the refusal audit even on a rejected request.
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


def lookup(record, call_id):
    for item in record.get("calls", []):
        if item["call_id"] == call_id:
            return item
    raise HTTPException(404, "unreserved call")


def account(db, record, row, usage, billed_micros, receipt):
    if billed_micros is not None and (not receipt or type(billed_micros) is not int or billed_micros < 0):
        raise HTTPException(422, "provider billing receipt required")
    row.update(usage=usage.model_dump(exclude_none=True), billed_micros=billed_micros, provider_receipt=receipt,
               cost_status="RECONCILED" if billed_micros is not None else "PENDING", recorded_at=now().isoformat())
    if usage.status == "OBSERVED":
        row["billable_tokens"] = usage.input_tokens + usage.output_tokens
        if row["billable_tokens"] > row["reserved_tokens"]:
            row["status"] = "OVER_LIMIT"
    db.update("host_work_orders", record["attempt_id"], {"calls": record["calls"]})
    host.emit(db, record["order"]["project_id"], "MODEL_CALL_ACCOUNTED", row)
    return row


@router.post("/attempts/{attempt_id}/route-settle", dependencies=[Depends(require_runtime)])
def settle(attempt_id: str, body: Settle):
    from services.control_plane.host import owned_attempt
    db = Store()
    with db.transaction():
        host.locked(db)
        # The trusted adapter still owes the observed usage of an already dispatched call.
        owned_attempt(db, body, attempt_id)
        record = host.get(db, "host_work_orders", attempt_id)
        policy = record["order"]["task_input"].get("routing_policy")
        if not policy:
            raise HTTPException(403, "order does not authorize managed DSH calls")
        row = lookup(record, body.call_id)
        payload = body.model_dump(exclude=set(governance.Lease.model_fields))
        host.reject_secret(payload)
        value = host.fingerprint(payload)
        if row["status"] != "RESERVED":
            if row.get("receipt_hash") == value:
                return row
            raise HTTPException(409, "settlement cannot be overwritten")
        if (body.actual is None) != (body.observation == "UNAVAILABLE"):
            raise HTTPException(422, "observation source does not match receipt")
        actual = payload["actual"]
        status = body.outcome
        try:
            grant(db, record["order"]["project_id"], policy["grant_id"])
        except HTTPException as exc:
            if exc.status_code != 403 or not row.get("window_id"):
                raise
            status = "UNVERIFIED"
        else:
            governance.active(db, attempt_id, body)
        if actual and row["route"] != actual:
            status = "MISMATCH"
        elif not actual and status == "SUCCESS":
            status = "UNVERIFIED"
        row.update(status=status, actual=actual, observation=body.observation, receipt_hash=value)
        return account(db, record, row, body.usage, None, None)


def reconcile(db, attempt_id, call_id, usage, billed_micros, receipt):
    """Owner-side settlement can release reservations without reviving expired leases."""
    with db.transaction():
        host.locked(db)
        record = host.get(db, "host_work_orders", attempt_id)
        row = lookup(record, call_id)
        measured = Usage.model_validate(usage)
        host.reject_secret([usage, receipt])
        if (row["cost_status"] != "PENDING" or measured.status != "OBSERVED"
                or billed_micros is None or row.get("billable_tokens") is not None
                and row["billable_tokens"] != measured.input_tokens + measured.output_tokens):
            raise HTTPException(409, "conflicting or incomplete provider reconciliation")
        if row["status"] == "RESERVED":
            row.update(status="UNVERIFIED", actual=None, observation="UNAVAILABLE")
        if row.get("budget_receipt"):
            billing.reconcile(row, measured, billed_micros, receipt, db=db)
        saved = account(db, record, row, measured, billed_micros, receipt)
        if all(r["cost_status"] == "RECONCILED" for r in record["calls"]):
            db.update("attempts", attempt_id, {"reconciliation_status": "RECONCILED"})
        return saved


def recover_managed(db, attempt_id, key, observation):
    """Trusted operator only. Release one reclaimed DSH child to an exact new claim key."""
    if (not isinstance(key, str) or not key.strip() or not isinstance(observation, dict)
            or observation.get("attempt_id") != attempt_id or observation.get("status") != "CLEANED"
            or observation.get("kind") != "windows_job" or observation.get("termination") != "REVOKED"
            or not isinstance(observation.get("job_id"), str) or not observation["job_id"].strip()
            or type(observation.get("pid")) is not int or observation["pid"] <= 0
            or not isinstance(observation.get("members"), list) or observation["pid"] not in observation["members"]
            or any(type(pid) is not int or pid <= 0 for pid in observation["members"])
            or len(set(observation["members"])) != len(observation["members"])
            or type(observation.get("total")) is not int or observation["total"] < len(observation["members"])
            or type(observation.get("active")) is not int or observation["active"] != 0
            or observation.get("scratch_removed") is not True):
        raise HTTPException(409, "managed supervisor reclamation required")
    host.reject_secret([key, observation])
    with db.transaction():
        host.locked(db)
        record = host.get(db, "host_work_orders", attempt_id)
        order = record["order"]
        task = host.get(db, "tasks", order["task_id"])
        attempt = host.get(db, "attempts", attempt_id)
        digest = host.fingerprint(observation)
        if previous := record.get("recovery"):
            if previous["key"] == key and previous.get("observation_sha256") == digest:
                return previous
            raise HTTPException(409, "managed recovery already assigned")
        if (not order["task_input"].get("routing_policy") or order["identity"]["harness"] != "dsh"
                or order["identity"]["provider_session_id"] != observation.get("session_id")
                or attempt["status"] != "CANCELLED" or task["status"] != "CANCELLED"
                or task["attempt_ids"][-1] != attempt_id or not record.get("calls")
                or any(c["status"] == "RESERVED" or c["cost_status"] != "RECONCILED" for c in record["calls"])
                or any(w["claim_key"] == key for w in db.list("host_work_orders", "task_id", order["task_id"]))):
            raise HTTPException(409, "latest cancelled and reconciled DSH session required")
        receipt = dict(key=key, previous_attempt_id=attempt_id, recovery_id=new_id(), observation_sha256=digest)
        db.update("host_work_orders", attempt_id, {"recovery": receipt})
        db.update("attempts", attempt_id, {"cleanup_status": "CLEANED"})
        db.update("tasks", task["task_id"], {"status": "READY", "recovery_key": key})
        host.emit(db, task["project_id"], "DSH_RECOVERY_READY", receipt)
        return receipt


def result(db, order, status):
    calls = db.get("host_work_orders", order["attempt_id"]).get("calls", [])
    if any(c["status"] == "RESERVED" for c in calls):
        raise HTTPException(409, "dispatch not accounted for")
    if status == "SUBMITTED" and (not calls or calls[-1]["status"] != "SUCCESS" or
            any(c["status"] in ("MISMATCH", "OVER_LIMIT", "UNVERIFIED") for c in calls)):
        raise HTTPException(409, "missing successful and verified route")
    usage = {"status": "UNAVAILABLE"}
    if calls and all(c["usage"]["status"] == "OBSERVED" for c in calls):
        usage = {"status": "OBSERVED", "source_ref": "DSH_STREAM:" + order["attempt_id"],
                 **{key: sum(c["usage"][key] for c in calls) for key in ("input_tokens", "output_tokens")}}
    return {"usage": usage, "routing_receipts": calls}
