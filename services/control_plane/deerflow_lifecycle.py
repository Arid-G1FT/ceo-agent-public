"""Account for a terminal dedicated Gateway without broad node or shared-grant revocation."""
from datetime import datetime, timedelta
import hashlib
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field

from packages.contracts.schemas import now
from packages.contracts.v2 import Contract
from services.control_plane.host import DeerFlowRunOwner, cancel_host_attempt, emit, fingerprint, get, locked
from services.control_plane.store import Store
from services.control_plane.system_ops import owned_job

router = APIRouter(prefix="/api/v1/attempts")


class JobOwner(DeerFlowRunOwner):
    job_id: UUID


class DeadlineInput(JobOwner):
    limit_ms: int = Field(strict=True, ge=100, le=86_400_000)


@router.post("/{attempt_id}/deerflow-job/deadline")
def arm_deadline(attempt_id: str, body: DeadlineInput):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, job = owned_job(db, attempt_id, body)
        if attempt["status"] != "RUNNING" or job.get("state") != "OBSERVED":
            raise HTTPException(409, "deadline requires the observed running Job")
        previous = attempt.get("dedicated_deadline")
        if previous:
            if previous["limit_ms"] != body.limit_ms:
                raise HTTPException(409, "different deadline already armed")
            return previous
        start = now()
        deadline = {"limit_ms": body.limit_ms, "armed_at": start.isoformat(),
                    "deadline_at": (start + timedelta(milliseconds=body.limit_ms)).isoformat(), "run_id": str(body.run_id)}
        db.update("attempts", attempt_id, {"dedicated_deadline": deadline})
        return deadline


@router.post("/{attempt_id}/deerflow-job/deadline/expire")
def expire_deadline(attempt_id: str, body: JobOwner):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, _ = owned_job(db, attempt_id, body)
        deadline = attempt.get("dedicated_deadline") or {}
        if deadline.get("expired_at"):
            return deadline
        if (attempt["status"] != "RUNNING" or not deadline.get("deadline_at") or deadline.get("run_id") != str(body.run_id)
                or now() < datetime.fromisoformat(deadline["deadline_at"])):
            raise HTTPException(409, "no elapsed deadline for the active Run")
        task = get(db, "tasks", attempt["task_id"])
        cancel_host_attempt(db, attempt, task)
        deadline = {**deadline, "expired_at": now().isoformat()}
        db.update("attempts", attempt_id, {"dedicated_deadline": deadline})
        emit(db, task["project_id"], "DEDICATED_DEADLINE_EXPIRED", {"attempt_id": attempt_id, **deadline})
        return deadline


class LeaseObservation(Contract):
    provider_shutdown: bool
    runtime_observed: bool
    owner_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    was_bound: bool
    binding_after: bool | None


class TerminalOwner(JobOwner):
    reason: Literal["success", "cancel", "deadline", "upstream_timeout", "error"]


def checked_terminal(attempt, job, body):
    live = job.get("live")
    if not live or live["run_id"] != str(body.run_id):
        raise HTTPException(409, "terminal receipt requires prior owned live membership")
    expected = {"success": ("SUBMITTED", "success"), "upstream_timeout": ("FAILED", "timeout"),
                "error": ("FAILED", "error")}
    if body.reason in expected:
        if ((attempt["status"], attempt.get("deerflow_gateway_status")) != expected[body.reason]
                or not attempt.get("deerflow_terminal_event_seen") or attempt.get("trace_id") != str(body.run_id)):
            raise HTTPException(409, "Run result and durable terminal event must precede cleanup")
    else:
        stop = attempt.get("deerflow_cancellation", {})
        expired = bool((attempt.get("dedicated_deadline") or {}).get("expired_at"))
        if (attempt["status"] != "CANCELLED" or stop.get("run_id") != str(body.run_id)
                or stop.get("gateway_status") not in ("interrupted", "timeout", "success", "error")
                or expired != (body.reason == "deadline")):
            raise HTTPException(409, "local cancellation or deadline and observed stop required")
    return live


@router.post("/{attempt_id}/deerflow-job/terminal")
def check_terminal(attempt_id: str, body: TerminalOwner):
    db = Store()
    with db.transaction():
        attempt, job = owned_job(db, attempt_id, body)
        checked_terminal(attempt, job, body)
        return {"live": job["live"], "receipt": job.get("lifecycle_receipt")}


class ResultReplay(JobOwner):
    marker_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/{attempt_id}/deerflow-job/result")
def replay_saved_result(attempt_id: str, body: ResultReplay):
    db = Store()
    with db.transaction():
        attempt, job = owned_job(db, attempt_id, body)
        if not job.get("lifecycle_receipt") or attempt.get("trace_id") != str(body.run_id):
            raise HTTPException(409, "finalized Run with a saved result required")
        rows = db.list("host_results", "dedupe_key", f"{attempt_id}:deerflow-run-{body.run_id}")
        if len(rows) != 1:
            raise HTTPException(409, "saved result unavailable")
        result = rows[0]["result"]
        if result["status"] == "SUBMITTED":
            marker = next((a["content"] for a in result["artifacts"] if a["name"] == "deerflow-output.txt"), None)
            expected = hashlib.sha256(marker.encode()).hexdigest() if marker is not None else None
            if expected != body.marker_sha256:
                raise HTTPException(409, "saved result used a different acceptance marker")
        return rows[0]["response"]


class FinalProof(TerminalOwner):
    active_after: int = Field(strict=True, ge=0, le=0)
    total: int = Field(strict=True, gt=0)
    port_closed: Literal[True]
    ephemeral: Literal["EMPTY", "PRESERVED_NONEMPTY", "UNAVAILABLE"]
    lease: LeaseObservation
    released_before_shutdown: bool | None = None


@router.post("/{attempt_id}/deerflow-job/finalize")
def finalize_job(attempt_id: str, body: FinalProof):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, job = owned_job(db, attempt_id, body)
        proof = body.model_dump(mode="json", exclude={"lease_id", "fencing_token", "identity"})
        digest = fingerprint(proof)
        previous = job.get("lifecycle_receipt")
        if previous:
            if previous["proof_sha256"] != digest:
                raise HTTPException(409, "conflicting dedicated lifecycle proof")
            return previous
        live = checked_terminal(attempt, job, body)
        if body.total < live["total"]:
            raise HTTPException(409, "observed process count decreased")
        task = get(db, "tasks", attempt["task_id"])
        grant = get(db, "policy_grants", job["grant_id"])
        shared = any(a["attempt_id"] != attempt_id and a["status"] in ("RUNNING", "SUSPENDED")
                     for a in db.list("attempts", "deerflow_grant_id", job["grant_id"]))
        grant_status = "RETAINED_SHARED"
        if (not shared and grant["project_id"] == task["project_id"] and grant["node_id"] == task["node_id"]
                and grant["resource_root"] == "deerflow/" + task["task_id"] and grant["actions"] == ["run"]):
            db.update("policy_grants", job["grant_id"], {"status": "REVOKED"})
            grant_status = "REVOKED"
        lease = body.lease
        native = "RELEASED" if (body.released_before_shutdown and lease.provider_shutdown and lease.runtime_observed
                                and lease.was_bound and lease.owner_hash and lease.binding_after is False) else "UNAVAILABLE"
        receipt = {"attempt_id": attempt_id, "run_id": str(body.run_id), "job_id": job["job_id"], "reason": body.reason,
                   "process_zero": True, "port_closed": True, "grant_id": job["grant_id"], "grant_status": grant_status,
                   "kernel_lease": "CLOSED", "native_lease": native, "ephemeral": body.ephemeral, "proof_sha256": digest,
                   "provider_shutdown": lease.provider_shutdown, "assurance": "dedicated_host_observation",
                   "review_note": "未经人工抽验"}
        job = {**job, "state": "CLOSED", "process_cleanup_status": "CLEANED", "lifecycle_receipt": receipt,
               "terminal_observation": proof}
        db.update("attempts", attempt_id, {"deerflow_job": job, "lease_expires_at": None, "execution_lease_closed": True})
        emit(db, task["project_id"], "DEDICATED_RESOURCES_FINALIZED", receipt)
        return receipt
