"""Typed container ownership and cleanup, independent of Gateway availability."""
from datetime import datetime, timedelta
import hashlib
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from packages.contracts.schemas import now
from packages.contracts.deerflow import current_deerflow_run
from packages.contracts.deerflow_context import LINUX_CONTAINER_TOOL, digest, dispatch_prompt, execution_binding
from packages.contracts.deerflow_inference import build_inference_request, inference_policy, inference_policy_sha256, inference_turn_digest
from packages.contracts.deerflow_report import build_report_request, report_policy, report_policy_sha256, report_source_seal, report_turn_digest
from services.control_plane import meter
from services.control_plane.host import (
    DEERFLOW_INFERENCE, DeerFlowLease, active_result, cancel_host_attempt, deerflow_dispatch_params,
    deerflow_dispatch_permission, emit, fingerprint, get, locked, registered,
    require_output_authority,
)
from services.control_plane.store import Store

router = APIRouter(prefix="/api/v1/attempts")


class ContainerRegistration(DeerFlowLease):
    instance_id: UUID
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    profile_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    context_manifest_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    execution_manifest_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    profile_template_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    limit_ms: int = Field(strict=True, ge=100, le=360_000)


class ContainerOwner(DeerFlowLease):
    instance_id: UUID
    container_id: str = Field(pattern=r"^[a-f0-9]{64}$")


def _owner(db, attempt_id, body, *, need_container=True):
    attempt = get(db, "attempts", attempt_id)
    if attempt.get("provider") != "host" or attempt.get("host_identity") != body.identity.model_dump():
        raise HTTPException(403, "container work order owner mismatch")
    source = (get(db, "host_work_orders", attempt_id)["order"]
              if attempt["status"] == "CANCELLED" else attempt)
    if source.get("lease_id") != body.lease_id or source.get("fencing_token") != body.fencing_token:
        raise HTTPException(409, "container work order fence mismatch")
    container = attempt.get("deerflow_container")
    if need_container and (not container or container["instance_id"] != str(body.instance_id)
                           or container.get("container_id") != body.container_id):
        raise HTTPException(409, "wrong owned container identity")
    return attempt, container


CANONICAL_UUID = r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$"


class ContainerInferenceAuthorization(ContainerOwner):
    phase: Literal["send", "deliver"]
    preflight: bool = Field(default=False, strict=True)
    run_id: str = Field(pattern=CANONICAL_UUID)
    request_id: str = Field(pattern=CANONICAL_UUID)
    body_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    turn_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    slot: int | None = Field(default=None, strict=True, ge=1, le=6)
    purpose: Literal["lead", "summary"] | None = None
    previous_delivery_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    delivery_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def report_slot_projection(db, attempt_id):
    rows = [row for row in db.list("provider_events", "attempt_id", attempt_id)
            if row.get("egress_policy_sha256") == report_policy_sha256()]
    if len(rows) > 6 or any(type(row.get("slot")) is not int for row in rows):
        raise HTTPException(409, "invalid report slot ledger")
    rows.sort(key=lambda row: row["slot"])
    if [row["slot"] for row in rows] != list(range(1, len(rows) + 1)):
        raise HTTPException(409, "incomplete report slot ledger")
    fields = ("attempt_id", "slot", "purpose", "run_id", "request_id", "container_id", "instance_id", "grant_id",
              "body_sha256", "turn_digest", "previous_delivery_sha256", "delivery_sha256", "egress_policy_sha256")
    return [{field: row.get(field) for field in fields} for row in rows]


def _authorize_report_slot(db, attempt_id, order, grant_id, body, attempt, container):
    # The trusted Host Broker rebuilds later bodies from its own Provider cache
    # and independent tool observations. These hashes do not authenticate a
    # container's history; this transaction enforces the shared Attempt budget.
    if (body.slot is None or body.purpose is None
            or (body.phase == "deliver") != (body.delivery_sha256 is not None)):
        raise HTTPException(409, "report authorization requires its slot and phase-specific delivery digest")
    checkpoint = attempt.get("deerflow_checkpoint") or {}
    if body.run_id != attempt["deerflow_run_id"] or checkpoint.get("state") == "RESTORED":
        _require_report_continuation(db, attempt, container, checkpoint, body, order)
    if body.slot == 1:
        if body.purpose != "lead" or body.previous_delivery_sha256 is not None:
            raise HTTPException(409, "report must start with the approved lead request")
        try:
            files = order["task_input"]["deerflow_context"]["snapshot"]["output_policy"]
            initial = build_report_request(dispatch_prompt(order["task_input"], grant_id), files, [])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(403, "approved input is outside the report policy") from None
        if hashlib.sha256(initial).hexdigest() != body.body_sha256:
            raise HTTPException(409, "report first request differs from the approved input")
    elif body.previous_delivery_sha256 is None:
        raise HTTPException(409, "report continuation requires its previous delivered response")
    if body.turn_digest != report_turn_digest(attempt_id, body.run_id, body.slot, body.purpose,
                                              body.body_sha256, body.previous_delivery_sha256):
        raise HTTPException(409, "report slot digest differs from its binding")
    policy = report_policy_sha256()
    binding = body.model_dump(include={"run_id", "request_id", "body_sha256", "turn_digest", "container_id",
                                       "slot", "purpose", "previous_delivery_sha256"})
    binding.update(attempt_id=attempt_id, instance_id=str(body.instance_id), grant_id=grant_id,
                   egress_policy_sha256=policy)
    key = f"deerflow-report-slot:{attempt_id}:{body.slot}"
    record_id = digest(f"deerflow-inference-request:{body.request_id}")
    existing = db.list("provider_events", "dedupe_key", key)
    delivered = None
    if existing:
        if body.preflight:
            raise HTTPException(409, "bound report slot requires its original Broker reservation")
        if any(existing[0].get(field) != value for field, value in binding.items()):
            raise HTTPException(409, "report slot already bound to another request")
        delivered = existing[0].get("delivery_sha256")
        if body.phase == "deliver":
            if delivered is not None and delivered != body.delivery_sha256:
                raise HTTPException(409, "report delivery already bound to another response")
            if delivered is None:
                db.update("provider_events", record_id, {"delivery_sha256": body.delivery_sha256})
                delivered = body.delivery_sha256
    else:
        if body.phase == "deliver" or db.list("provider_events", "provider_event_id", record_id):
            raise HTTPException(409, "report request has no matching send binding")
        records = [row for row in db.list("provider_events", "attempt_id", attempt_id)
                   if row.get("egress_policy_sha256") == policy]
        records.sort(key=lambda row: row["slot"])
        if ([row["slot"] for row in records] != list(range(1, body.slot))
                or (records and records[-1].get("delivery_sha256") != body.previous_delivery_sha256)):
            raise HTTPException(409, "report must follow the previous delivered slot")
        if body.purpose == "summary" and any(row["purpose"] == "summary" for row in records):
            raise HTTPException(409, "report summary budget exhausted")
        # Only the first request is reconstructible here. Later turns add at most one
        # assistant/tool pair each. Hold the policy bound until the Broker book settles.
        caps = report_policy()
        size = len(initial) if body.slot == 1 else caps["max_request_bytes"]
        bound = size + 1024 + 2 * body.slot * 64 + caps["parameters"]["max_tokens"]
        meter.reserve_deerflow(db, order, body.request_id, bound, preflight=body.preflight)
        if not body.preflight:
            db.insert("provider_events", {**binding, "provider_event_id": record_id, "dedupe_key": key})
    return {"decision": "CHECKED" if body.preflight else "ALLOW", **DEERFLOW_INFERENCE, "grant_id": grant_id,
            "attempt_id": attempt_id, "run_id": body.run_id, "request_id": body.request_id,
            "egress_policy_sha256": policy, "slot": body.slot, "purpose": body.purpose,
            "previous_delivery_sha256": body.previous_delivery_sha256, "delivery_sha256": delivered}


@router.post("/{attempt_id}/deerflow-container/inference-authorize")
def authorize_container_inference(attempt_id: str, body: ContainerInferenceAuthorization):
    if body.preflight and body.phase != "send":
        raise HTTPException(422, "preflight checks only a proposed send")
    db = Store()
    with db.transaction():
        locked(db)
        attempt, container = _owner(db, attempt_id, body)
        require_output_authority(db, attempt)
        grant_id = attempt["deerflow_grant_id"]
        deadline = attempt.get("dedicated_deadline")
        if (container["state"] != "RUNNING" or container["scope"] != "dedicated_linux_gateway_container"
                or container.get("grant_id") != grant_id or not deadline
                or container.get("deadline_at") != deadline["deadline_at"]):
            raise HTTPException(409, "inference requires the owned running container and original deadline")
        if not attempt.get("deerflow_run_id") or current_deerflow_run(attempt) != body.run_id:
            raise HTTPException(409, "inference requires the current Kernel-bound Run")
        model = DEERFLOW_INFERENCE["model"]
        if attempt.get("model") != model or attempt.get("deerflow_inference_approved") is not True:
            raise HTTPException(403, "inference requires the prepared model and explicit inference grant")
        declaration = registered(db, body.identity.model_dump())["declaration"]
        order = get(db, "host_work_orders", attempt_id)["order"]
        if LINUX_CONTAINER_TOOL not in declaration["tools"] or declaration.get("model") != model:
            raise HTTPException(403, "inference requires the claimed dedicated Linux model")
        try:
            release = execution_binding(order["task_input"], declaration)
        except ValueError as error:
            raise HTTPException(409, "inference requires the pinned execution manifest") from error
        if any(container.get(field) != value for field, value in release.items()):
            raise HTTPException(409, "inference container differs from the pinned execution manifest")
        policy_sha256 = order["task_input"]["deerflow_execution_manifest"]["snapshot"].get("egress_policy_sha256")
        if policy_sha256 not in (inference_policy_sha256(), report_policy_sha256()):
            raise HTTPException(403, "inference requires the supported pinned egress policy")
        params = deerflow_dispatch_params(order["task_input"], model, release)
        permission = deerflow_dispatch_permission(db, order, {**params, "deerflow_inference": DEERFLOW_INFERENCE},
                                                  exact_resource=True, bound_grant_id=grant_id)
        if permission["decision"] != "ALLOW":
            raise HTTPException(403, "inference requires the original exact grant")
        if policy_sha256 == report_policy_sha256():
            return _authorize_report_slot(db, attempt_id, order, grant_id, body, attempt, container)
        if any(value is not None for value in (body.slot, body.purpose, body.previous_delivery_sha256,
                                              body.delivery_sha256)):
            raise HTTPException(409, "text inference does not accept report slot fields")
        try:
            expected_body = build_inference_request(dispatch_prompt(order["task_input"], grant_id))
        except ValueError:
            raise HTTPException(403, "approved input is outside the pinned inference policy") from None
        expected_sha256 = hashlib.sha256(expected_body).hexdigest()
        if body.body_sha256 != expected_sha256 or body.turn_digest != inference_turn_digest(body.run_id, expected_sha256):
            raise HTTPException(409, "inference differs from the approved input or single-turn policy")

        binding = body.model_dump(include={"run_id", "request_id", "body_sha256", "turn_digest", "container_id"})
        binding.update(attempt_id=attempt_id, instance_id=str(body.instance_id), grant_id=grant_id,
                       egress_policy_sha256=policy_sha256)
        key = f"deerflow-inference-turn:{attempt_id}:{body.run_id}:{body.turn_digest}"
        record_id = digest(f"deerflow-inference-request:{body.request_id}")
        existing = db.list("provider_events", "dedupe_key", key)
        if existing:
            if body.preflight:
                raise HTTPException(409, "bound inference requires its original Broker reservation")
            if any(existing[0].get(field) != value for field, value in binding.items()):
                raise HTTPException(409, "inference turn already bound to another request")
        else:
            if body.phase == "deliver" or db.list("provider_events", "provider_event_id", record_id):
                raise HTTPException(409, "inference request has no matching send binding")
            bound = len(expected_body) + 1024 + 2 * 64 + inference_policy()["parameters"]["max_tokens"]
            meter.reserve_deerflow(db, order, body.request_id, bound, preflight=body.preflight)
            if not body.preflight:
                db.insert("provider_events", {**binding, "provider_event_id": record_id, "dedupe_key": key})
        return {"decision": "CHECKED" if body.preflight else "ALLOW", **DEERFLOW_INFERENCE, "grant_id": grant_id,
                "attempt_id": attempt_id, "run_id": body.run_id, "request_id": body.request_id,
                "egress_policy_sha256": policy_sha256}


@router.post("/{attempt_id}/deerflow-container")
def register_container(attempt_id: str, body: ContainerRegistration):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, previous = _owner(db, attempt_id, body, need_container=False)
        spec = body.model_dump(mode="json", exclude={"identity", "lease_id", "fencing_token"}, exclude_none=True)
        if previous:
            if previous["spec"] != spec:
                raise HTTPException(409, "different container intent already registered")
            return previous
        active_result(db, body, attempt_id)
        require_output_authority(db, attempt)
        declaration = registered(db, body.identity.model_dump())["declaration"]
        if LINUX_CONTAINER_TOOL not in declaration["tools"]:
            raise HTTPException(403, "dedicated Linux container capability required")
        order = get(db, "host_work_orders", attempt_id)["order"]
        try:
            release = execution_binding(order["task_input"], declaration)
        except ValueError as error:
            raise HTTPException(409, "Pinned DeerFlow execution manifest is required for registration") from error
        if any(spec.get(key) != value for key, value in release.items()):
            raise HTTPException(409, "Container registration differs from the pinned execution manifest")
        if (attempt.get("deerflow_run_id") or attempt.get("deerflow_job") or attempt.get("dedicated_deadline")
                or db.list("attempts", "deerflow_container.instance_id", str(body.instance_id))
                or db.list("attempts", "deerflow_checkpoint.target_instance_id", str(body.instance_id))):
            raise HTTPException(409, "container intent must precede the dedicated Run")
        start = now()
        deadline = {"armed_at": start.isoformat(), "limit_ms": body.limit_ms,
                    "deadline_at": (start + timedelta(milliseconds=body.limit_ms)).isoformat(),
                    "instance_id": str(body.instance_id)}
        record = {**spec, "spec": spec, "attempt_id": attempt_id, "state": "REGISTERED",
                  "scope": "dedicated_linux_gateway_container", "grant_id": attempt["deerflow_grant_id"],
                  "deadline_at": deadline["deadline_at"], "assurance": "host_reported",
                  "review_note": "未经人工抽验"}
        db.update("attempts", attempt_id, {"deerflow_container": record, "dedicated_deadline": deadline})
        emit(db, get(db, "tasks", attempt["task_id"])["project_id"], "DEERFLOW_CONTAINER_REGISTERED", record)
        return record


class ContainerObservation(ContainerOwner):
    image_id: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")
    profile_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    state: Literal["created", "running"]


@router.post("/{attempt_id}/deerflow-container/observe")
def observe_container(attempt_id: str, body: ContainerObservation):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, container = _owner(db, attempt_id, body, need_container=False)
        if (not container or container["instance_id"] != str(body.instance_id)
                or container["image_id"] != body.image_id or container["profile_sha256"] != body.profile_sha256
                or container.get("container_id", body.container_id) != body.container_id
                or (container["state"] == "RUNNING" and body.state != "running")
                or container["state"] not in ("REGISTERED", "CREATED", "RUNNING")):
            raise HTTPException(409, "container observation differs from its intent")
        require_output_authority(db, attempt)
        for other in db.list("attempts", "deerflow_container.container_id", body.container_id):
            if other["attempt_id"] != attempt_id:
                raise HTTPException(409, "container already belongs to another attempt")
        record = {**container, "container_id": body.container_id, "state": body.state.upper()}
        db.update("attempts", attempt_id, {"deerflow_container": record})
        return record


_ReportHash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
_ReportOutput = Annotated[str, StringConstraints(min_length=1, max_length=192)]


class ReportCheckpointSlot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(pattern=CANONICAL_UUID)
    delivery_sha256: _ReportHash
    host_receipt_sha256: _ReportHash
    tool_observation_sha256: _ReportHash | None


class ReportCheckpointSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slots: list[ReportCheckpointSlot] = Field(min_length=1, max_length=5)
    files: dict[_ReportOutput, _ReportHash] = Field(min_length=1, max_length=2)


class ContainerCheckpoint(ContainerOwner):
    parent_run_id: str = Field(pattern=CANONICAL_UUID)
    checkpoint_id: str = Field(pattern=CANONICAL_UUID)
    interrupt_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    journal_high_water: int = Field(strict=True, gt=0)
    target_instance_id: str = Field(pattern=CANONICAL_UUID)
    target_profile_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    report_source: ReportCheckpointSource | None = None


def _checkpoint_source(container):
    return {key: container[key] for key in ("instance_id", "container_id", "profile_sha256")}


def _checkpoint_pause(attempt, checkpoint):
    if (current_deerflow_run(attempt) != checkpoint["parent_run_id"]
            or attempt.get("deerflow_gateway_status") != "waiting_for_input"
            or not attempt.get("deerflow_terminal_event_seen")
            or attempt.get("deerflow_event_cursor") != checkpoint["journal_high_water"]
            or attempt.get("deerflow_resume_pending")):
        raise HTTPException(409, "checkpoint requires the current durable unconsumed pause")


def _report_checkpoint_prefix(db, attempt, checkpoint, order, *, exact):
    witness = checkpoint["report_source"]
    slots = witness["slots"]
    rows = report_slot_projection(db, attempt["attempt_id"])
    files = order["task_input"]["deerflow_context"]["snapshot"]["output_policy"]
    source = checkpoint["source"]
    if (len(rows) < len(slots) or (exact and len(rows) != len(slots))
            or set(witness["files"]) - files.keys()):
        raise HTTPException(409, "report checkpoint must cover the verified source prefix")
    for record, observed in zip(rows, slots):
        if (record["run_id"] != checkpoint["parent_run_id"]
                or record["grant_id"] != attempt["deerflow_grant_id"]
                or any(record[key] != source[key] for key in ("container_id", "instance_id"))
                or any(record[key] != observed[key] for key in ("request_id", "delivery_sha256"))
                or (record["purpose"] == "lead") != (observed["tool_observation_sha256"] is not None)):
            raise HTTPException(409, "report checkpoint differs from the original delivered slot")


def _report_source_seal(attempt, checkpoint):
    return report_source_seal(attempt["attempt_id"], attempt["deerflow_grant_id"],
                              attempt["dedicated_deadline"]["deadline_at"], checkpoint)


def _require_report_continuation(db, attempt, container, checkpoint, body, order):
    lineage = attempt.get("deerflow_continuations", [])
    step = lineage[-1] if len(lineage) == 1 else {}
    if (checkpoint.get("state") != "RESTORED" or not checkpoint.get("report_source")
            or step.get("run_id") != body.run_id or body.run_id == checkpoint["parent_run_id"]
            or any(step.get(key) != checkpoint[key] for key in ("parent_run_id", "checkpoint_id", "interrupt_id"))
            or container["instance_id"] != checkpoint["target_instance_id"]
            or container["profile_sha256"] != checkpoint["target_profile_sha256"]
            or checkpoint.get("replacement_proof", {}).get("target_container_id") != container["container_id"]
            or checkpoint.get("report_source_seal_sha256") != _report_source_seal(attempt, checkpoint)
            or body.slot <= len(checkpoint["report_source"]["slots"])):
        raise HTTPException(409, "report continuation requires the sealed original source")
    _report_checkpoint_prefix(db, attempt, checkpoint, order, exact=False)


@router.post("/{attempt_id}/deerflow-container/checkpoint")
def freeze_container_checkpoint(attempt_id: str, body: ContainerCheckpoint):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, container = _owner(db, attempt_id, body)
        require_output_authority(db, attempt, allow_checkpoint=True)
        values = body.model_dump(exclude={"identity", "lease_id", "fencing_token", "instance_id", "container_id"})
        if values["report_source"] is None:
            del values["report_source"]
        _checkpoint_pause(attempt, values)
        order = get(db, "host_work_orders", attempt_id)["order"]
        manifest = order["task_input"].get("deerflow_execution_manifest", {}).get("snapshot", {})
        report = manifest.get("egress_policy_sha256") == report_policy_sha256()
        if report != ("report_source" in values):
            raise HTTPException(409, "checkpoint requires the source proof appropriate for its policy")
        if report:
            _report_checkpoint_prefix(db, attempt, {**values, "source": _checkpoint_source(container)}, order, exact=True)
        previous = attempt.get("deerflow_checkpoint")
        if previous:
            if (previous["state"] != "FROZEN" or previous["source"] != _checkpoint_source(container)
                    or any(previous.get(field) != value for field, value in values.items())):
                raise HTTPException(409, "another checkpoint replacement is already recorded")
            return previous
        if (container["state"] != "RUNNING" or body.target_instance_id == container["instance_id"]
                or db.list("attempts", "deerflow_container.instance_id", body.target_instance_id)
                or db.list("attempts", "deerflow_checkpoint.target_instance_id", body.target_instance_id)):
            raise HTTPException(409, "checkpoint target must be a fresh owned generation")
        record = {**values, "state": "FROZEN", "source": _checkpoint_source(container),
                  "review_note": "未经人工抽验", "assurance": "host_reported_checkpoint"}
        db.update("attempts", attempt_id, {"deerflow_checkpoint": record,
                  "deerflow_container": {**container, "state": "CHECKPOINTING"}})
        return record


class ContainerCheckpointSeal(ContainerOwner):
    snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    snapshot_bytes: int = Field(strict=True, gt=0, le=4 * 1024 * 1024)
    gateway_shutdown: Literal[True]


@router.post("/{attempt_id}/deerflow-container/checkpoint-seal")
def seal_container_checkpoint(attempt_id: str, body: ContainerCheckpointSeal):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, container = _owner(db, attempt_id, body)
        require_output_authority(db, attempt, allow_checkpoint=True)
        previous = attempt.get("deerflow_checkpoint")
        if (not previous or container["state"] != "CHECKPOINTING"
                or previous["source"] != _checkpoint_source(container)):
            raise HTTPException(409, "owned frozen checkpoint required before sealing")
        _checkpoint_pause(attempt, previous)
        proof = body.model_dump(include={"snapshot_sha256", "snapshot_bytes", "gateway_shutdown"})
        if previous["state"] == "SEALED":
            if any(previous.get(field) != value for field, value in proof.items()):
                raise HTTPException(409, "conflicting sealed checkpoint proof")
            return previous
        if previous["state"] != "FROZEN":
            raise HTTPException(409, "checkpoint cannot be sealed in its current state")
        record = {**previous, **proof, "state": "SEALED"}
        if record.get("report_source"):
            order = get(db, "host_work_orders", attempt_id)["order"]
            _report_checkpoint_prefix(db, attempt, record, order, exact=True)
            record["report_source_seal_sha256"] = _report_source_seal(attempt, record)
        db.update("attempts", attempt_id, {"deerflow_checkpoint": record})
        return record


class ContainerReplacement(ContainerOwner):
    target_container_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_absent: Literal[True]
    restore_verified: Literal[True]


@router.post("/{attempt_id}/deerflow-container/replace")
def replace_container_checkpoint(attempt_id: str, body: ContainerReplacement):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, container = _owner(db, attempt_id, body, need_container=False)
        require_output_authority(db, attempt, allow_checkpoint=True)
        previous = attempt.get("deerflow_checkpoint")
        proof = body.model_dump(mode="json", exclude={"identity", "lease_id", "fencing_token"})
        if (not previous or previous["source"]["container_id"] != body.container_id
                or previous["source"]["instance_id"] != str(body.instance_id)):
            raise HTTPException(409, "replacement requires the frozen source identity")
        if previous["state"] == "RESTORED":
            if previous.get("replacement_proof") != proof:
                raise HTTPException(409, "conflicting container replacement proof")
            return previous
        if (previous["state"] != "SEALED" or container["state"] != "CHECKPOINTING"
                or previous["source"] != _checkpoint_source(container)
                or previous["snapshot_sha256"] != body.snapshot_sha256
                or body.target_container_id == body.container_id
                or db.list("attempts", "deerflow_container.container_id", body.target_container_id)
                or db.list("attempts", "deerflow_container.instance_id", previous["target_instance_id"])):
            raise HTTPException(409, "replacement differs from the sealed owned checkpoint")
        _checkpoint_pause(attempt, previous)
        if previous.get("report_source"):
            order = get(db, "host_work_orders", attempt_id)["order"]
            if previous.get("report_source_seal_sha256") != _report_source_seal(attempt, previous):
                raise HTTPException(409, "report source seal changed")
            _report_checkpoint_prefix(db, attempt, previous, order, exact=True)
        changed = {"instance_id": previous["target_instance_id"],
                   "profile_sha256": previous["target_profile_sha256"]}
        restored = {**container, **changed, "container_id": body.target_container_id, "state": "RUNNING",
                    "spec": {**container["spec"], **changed}}
        record = {**previous, "state": "RESTORED", "replacement_proof": proof}
        # The original absolute deadline, lease, fence and grants remain untouched.
        db.update("attempts", attempt_id, {"deerflow_checkpoint": record, "deerflow_container": restored})
        return record


class ContainerCleanup(ContainerOwner):
    reason: Literal["success", "error", "upstream_timeout", "interrupted", "cancel", "deadline", "worker_lost", "gateway_crash"]
    container_absent: Literal[True]
    container_exit_code: int | None = Field(default=None, strict=True)
    observed_image_id: str | None = Field(default=None, pattern=r"^sha256:[a-f0-9]{64}$")
    observed_profile_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def _grant_ids(attempt):
    values = [attempt.get("deerflow_grant_id")]
    values.extend(step.get("grant_id") for step in attempt.get("deerflow_continuations", []))
    values.append((attempt.get("deerflow_resume_pending") or {}).get("grant_id"))
    return {value for value in values if value}


def _revoke_owned_grants(db, attempt, task):
    result = {}
    for grant_id in _grant_ids(attempt):
        grant = get(db, "policy_grants", grant_id)
        shared = any(other["attempt_id"] != attempt["attempt_id"] and grant_id in _grant_ids(other)
                     for other in db.list("attempts") if other["status"] in ("RUNNING", "SUSPENDED"))
        scoped = (grant["project_id"] == task["project_id"] and grant["node_id"] == task["node_id"]
                  and grant["capability"] == "deerflow" and grant["environment"] == "local"
                  and grant["resource_root"] == "deerflow/" + task["task_id"]
                  and grant["actions"] in (["run"], ["resume"]))
        if not shared and scoped:
            db.update("policy_grants", grant_id, {"status": "REVOKED"})
            result[grant_id] = "REVOKED"
        else:
            result[grant_id] = "RETAINED_SHARED" if shared else "RETAINED_OUTSIDE_SCOPE"
    return result


@router.post("/{attempt_id}/deerflow-container/cleanup")
def cleanup_container(attempt_id: str, body: ContainerCleanup):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, container = _owner(db, attempt_id, body, need_container=False)
        if not container or container["instance_id"] != str(body.instance_id):
            raise HTTPException(409, "wrong owned container identity")
        if container.get("container_id"):
            if container["container_id"] != body.container_id:
                raise HTTPException(409, "wrong owned container identity")
        elif (container["state"] != "REGISTERED" or body.observed_image_id != container["image_id"]
              or body.observed_profile_sha256 != container["profile_sha256"]):
            raise HTTPException(409, "cleanup before observation requires the pinned image and profile")
        if ((body.observed_image_id and body.observed_image_id != container["image_id"])
                or (body.observed_profile_sha256 and body.observed_profile_sha256 != container["profile_sha256"])
                or any(other["attempt_id"] != attempt_id for other in
                       db.list("attempts", "deerflow_container.container_id", body.container_id))):
            raise HTTPException(409, "cleanup observation differs from its container intent")
        container = {**container, "container_id": body.container_id}
        proof = body.model_dump(mode="json", exclude={"identity", "lease_id", "fencing_token"})
        proof_hash = fingerprint(proof)
        previous = container.get("lifecycle_receipt")
        if previous:
            if previous["proof_sha256"] != proof_hash:
                raise HTTPException(409, "conflicting container cleanup proof")
            return previous
        task = get(db, "tasks", attempt["task_id"])
        run = current_deerflow_run(attempt)
        terminal = {"success": ("SUBMITTED", "success"), "error": ("FAILED", "error"),
                    "upstream_timeout": ("FAILED", "timeout"), "interrupted": ("FAILED", "interrupted")}
        if body.reason in terminal:
            status, native = terminal[body.reason]
            if (not run or attempt["status"] != status or attempt.get("deerflow_gateway_status") != native
                    or not attempt.get("deerflow_terminal_event_seen") or attempt.get("trace_id") != run):
                raise HTTPException(409, "saved terminal Run result must precede successful cleanup")
            saved = db.list("host_results", "dedupe_key", f"{attempt_id}:deerflow-run-{run}")
            if (len(saved) != 1 or saved[0]["result"]["trace_id"] != run
                    or saved[0]["result"]["status"] != status):
                raise HTTPException(409, "canonical saved Run result required for replay")
        elif body.reason == "cancel":
            if attempt["status"] != "CANCELLED":
                raise HTTPException(409, "local cancellation must precede container cleanup")
        else:
            if attempt["status"] != "RUNNING":
                raise HTTPException(409, "forced container cleanup requires an active attempt")
            if body.reason == "deadline" and now() < datetime.fromisoformat(container["deadline_at"]):
                raise HTTPException(409, "container deadline has not elapsed")
            if body.reason == "worker_lost" and now() < datetime.fromisoformat(attempt["lease_expires_at"]):
                raise HTTPException(409, "worker lease has not expired")
            if body.reason == "gateway_crash" and body.container_exit_code is None:
                raise HTTPException(409, "gateway crash requires an observed container exit")
            attempt = cancel_host_attempt(db, attempt, task)
            if body.reason == "deadline":
                db.update("attempts", attempt_id, {"dedicated_deadline": {
                    **attempt["dedicated_deadline"], "expired_at": now().isoformat()}})
        grants = _revoke_owned_grants(db, attempt, task)
        receipt = {"attempt_id": attempt_id, "instance_id": container["instance_id"],
                   "container_id": container["container_id"], "run_id": run, "reason": body.reason,
                   "process_cleanup_status": "CLEANED", "container_absent": True,
                   "kernel_lease": "CLOSED", "native_lease": "UNAVAILABLE", "grant_status": grants,
                   "ephemeral": "CONTAINER_REMOVED", "proof_sha256": proof_hash,
                   "assurance": "host_reported_container_observation", "review_note": "未经人工抽验"}
        db.update("attempts", attempt_id, {
            "deerflow_container": {**container, "state": "CLOSED", "lifecycle_receipt": receipt},
            "lease_expires_at": None, "execution_lease_closed": True})
        emit(db, task["project_id"], "DEERFLOW_CONTAINER_CLOSED", receipt)
        return receipt


class ContainerResultReplay(ContainerOwner):
    run_id: UUID
    marker_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/{attempt_id}/deerflow-container/result")
def replay_container_result(attempt_id: str, body: ContainerResultReplay):
    db = Store()
    with db.transaction():
        attempt, container = _owner(db, attempt_id, body)
        if not container.get("lifecycle_receipt") or attempt.get("trace_id") != str(body.run_id):
            raise HTTPException(409, "finalized container with a saved result required")
        rows = db.list("host_results", "dedupe_key", f"{attempt_id}:deerflow-run-{body.run_id}")
        if len(rows) != 1:
            raise HTTPException(409, "saved container result unavailable")
        result = rows[0]["result"]
        marker = next((a["content"] for a in result["artifacts"] if a["name"] == "deerflow-output.txt"), None)
        expected = hashlib.sha256(marker.encode()).hexdigest() if marker is not None else None
        if result["status"] == "SUBMITTED" and expected != body.marker_sha256:
            raise HTTPException(409, "saved result used a different acceptance marker")
        return rows[0]["response"]


class UncreatedContainer(DeerFlowLease):
    instance_id: UUID
    creation_outcome: Literal["NOT_SENT", "REJECTED"]
    name_absent: Literal[True]
    create_exit_code: int | None = Field(default=None, strict=True, gt=0)


@router.post("/{attempt_id}/deerflow-container/abandon")
def abandon_uncreated_container(attempt_id: str, body: UncreatedContainer):
    """An unknown create outcome is never evidence that no container exists."""
    db = Store()
    with db.transaction():
        locked(db)
        attempt, container = _owner(db, attempt_id, body, need_container=False)
        if not container or container["instance_id"] != str(body.instance_id):
            raise HTTPException(409, "wrong uncreated container intent")
        proof = body.model_dump(mode="json", exclude={"identity", "lease_id", "fencing_token"})
        proof_hash = fingerprint(proof)
        previous = container.get("lifecycle_receipt")
        if previous:
            if previous["proof_sha256"] != proof_hash:
                raise HTTPException(409, "conflicting uncreated container proof")
            return previous
        if (container["state"] != "REGISTERED" or container.get("container_id") or attempt.get("deerflow_run_id")
                or (body.creation_outcome == "REJECTED") != (body.create_exit_code is not None)):
            raise HTTPException(409, "certain uncreated container outcome required")
        if attempt["status"] not in ("RUNNING", "CANCELLED"):
            raise HTTPException(409, "inactive container creation intent")
        task = get(db, "tasks", attempt["task_id"])
        if attempt["status"] != "CANCELLED":
            attempt = cancel_host_attempt(db, attempt, task)
        receipt = {"attempt_id": attempt_id, "instance_id": container["instance_id"], "container_id": None,
                   "run_id": None, "reason": "not_created", "process_cleanup_status": "NOT_CREATED",
                   "creation_outcome": body.creation_outcome, "kernel_lease": "CLOSED",
                   "native_lease": "UNAVAILABLE", "grant_status": _revoke_owned_grants(db, attempt, task),
                   "proof_sha256": proof_hash, "assurance": "host_reported_no_creation",
                   "review_note": "未经人工抽验"}
        db.update("attempts", attempt_id, {
            "deerflow_container": {**container, "state": "CLOSED", "lifecycle_receipt": receipt},
            "lease_expires_at": None, "execution_lease_closed": True})
        emit(db, task["project_id"], "DEERFLOW_CONTAINER_NOT_CREATED", receipt)
        return receipt
