"""Host-owned inference, Kernel-owned leases, artifacts and acceptance (WP2-03)."""
import hashlib
import os
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import Field, model_validator

from packages.contracts.schemas import (
    Artifact, Attempt, Evidence, ResponsibilityContract, ResponsibilityNode, Task, new_id, now,
)
from packages.contracts.v2 import (
    CapabilityDeclaration, Contract, ExecutionResult, HostIdentity, ReviewSubmission,
    TeamManifest, Text, WorkOrder,
)
from services.control_plane.host_common import emit, fingerprint, get, locked, registered, reject_secret
from packages.contracts.deerflow import DeerFlowEvent, EVENT_PAGE_SIZE, OutputByteLimits, OutputFiles, current_deerflow_run, writer_files
from packages.contracts.deerflow_context import (
    LINUX_CONTAINER_TOOL, WINDOWS_JOB_TOOL, ContextVersion, digest, dispatch_prompt,
    execution_binding, freeze_context, freeze_execution_manifest,
)
from packages.contracts.deerflow_report import retained_report_outputs
from services.control_plane.foundation import PermissionInput, evaluate_permission
from services.control_plane.store import Store
from services.control_plane import governance, kickoff_report, planning, routing, host_dispatch, host_final, handoff_scope, start_conditions

router = APIRouter(prefix="/api/v2/host")


@router.get("/engineering-seat-providers")
def engineering_seat_providers():
    from .native_admission import catalog
    return catalog()


@router.post("/capabilities", status_code=201)
def register_capabilities(body: CapabilityDeclaration):
    return register_capabilities_in(Store(), body)


def register_capabilities_in(db, body: CapabilityDeclaration):
    """Same validation and operation, on an explicitly selected local service store."""
    data = body.model_dump(mode="json")
    reject_secret(data)
    if body.permission_coverage == 'KERNEL_GATEWAY':
        raise HTTPException(422, 'Native host tools are NATIVE_UNGOVERNED; declare PARTIAL or NONE')
    key = fingerprint(data["identity"])
    with db.transaction():
        locked(db)
        old = db.list("host_capabilities", "capability_id", key)
        if old:
            if old[0]["declaration"] != data:
                raise HTTPException(409, "identity already has another capability declaration")
            return old[0]
        linux = LINUX_CONTAINER_TOOL in body.tools
        if linux and WINDOWS_JOB_TOOL in body.tools:
            raise HTTPException(422, "Declare Linux container and Windows Job capabilities separately")
        if linux != (body.execution_manifest is not None):
            raise HTTPException(422, "An execution manifest is required for a Linux container declaration")
        return db.insert("host_capabilities", {"capability_id": key, "declaration": data,
            "identity_attestation": "host_declared; real probe evidence required for acceptance"})


@router.get("/projects/{project_id}/team")
def team_manifest(project_id: str, capability_id: str):
    db = Store()
    get(db, "projects", project_id)
    capability = get(db, "host_capabilities", capability_id)["declaration"]
    nodes = db.list("responsibility_nodes", "project_id", project_id)
    node_ids = {node["node_id"] for node in nodes}
    return TeamManifest(project_id=project_id, nodes=nodes,
        tasks=db.list("tasks", "project_id", project_id),
        contracts=[item for item in db.list("responsibility_contracts") if item["node_id"] in node_ids],
        capability=capability).model_dump(mode="json")


class NodeProposal(Contract):
    key: Text
    parent: str | None = None
    title: Text
    profile: str
    mission: Text
    reason: Text
    permissions: list[str] = []
    non_goals: list[str] = []
    acceptance: list[str] = ["Artifact and Evidence traceable to Attempt", "Independent Review recorded"]
    budget: dict = {}


class TaskProposal(Contract):
    key: Text
    node: Text
    title: Text
    description: Text
    dependencies: list[str] = []
    charter: governance.Charter | None = None
    routing_policy: routing.Policy | None = None
    deerflow_output_files: OutputFiles = []
    deerflow_context: ContextVersion | None = None
    deerflow_output_limits: OutputByteLimits = {}

    @model_validator(mode="after")
    def validate_outputs(self):
        writer_files(self.deerflow_output_files, self.deerflow_output_limits, self.deerflow_context)
        return self


class PlanProposal(Contract):
    nodes: list[NodeProposal] = Field(min_length=1, max_length=50)
    tasks: list[TaskProposal] = Field(min_length=1, max_length=200)
    root_capability_id: Text | None = Field(default=None, exclude_if=lambda value: value is None)
    dispatch_workspace: Text | None = Field(default=None, exclude_if=lambda value: value is None)


class TaskExcerpts(Contract):
    excerpts: list[Text] = Field(min_length=1, max_length=50)


class HostTaskRequest(TaskProposal):
    description: Text | TaskExcerpts
    start_conditions: dict[Text, Text] | None = Field(default=None, min_length=1, exclude_if=lambda value: value is None)
    reviewed_inputs: dict[Text, Text] | None = Field(default=None, min_length=1, exclude_if=lambda value: value is None)
    reviewer: Text | None = Field(default=None, exclude_if=lambda value: value is None)


class HostPlanRequest(PlanProposal):
    # Keep the protected planning and continuation schemas unchanged.
    tasks: list[HostTaskRequest] = Field(min_length=1, max_length=200)


@router.post("/projects/{project_id}/plan", status_code=201)
def host_plan(project_id: str, body: HostPlanRequest):
    return apply_plan(Store(), project_id, body)


@router.post("/projects/{project_id}/dispatch-next")
def dispatch_next(project_id: str, body: host_dispatch.DispatchInput):
    return host_dispatch.dispatch_next(project_id, body)


@router.post("/projects/{project_id}/chat-final")
def chat_final(project_id: UUID, body: host_final.ChatFinal, request: Request, response: Response):
    if "origin" in request.headers or "sec-fetch-site" in request.headers:
        raise HTTPException(403, "请从原负责人所在的聊天中打开")
    response.headers["Cache-Control"] = "no-store"
    return host_final.deliver(str(project_id), body, getattr(request.app.state, "chat_consent_sha", None))


@router.post("/projects/{project_id}/dispatch-ready")
def dispatch_ready(project_id: str, body: host_dispatch.ReservationInput):
    return host_dispatch.check_activation(project_id, body)


@router.post("/projects/{project_id}/dispatch-not-started")
def dispatch_not_started(project_id: str, body: host_dispatch.NotStartedInput):
    return host_dispatch.not_started(project_id, body)


@router.post("/projects/{project_id}/dispatch-observed")
def dispatch_observed(project_id: str, body: host_dispatch.ActivationInput):
    return host_dispatch.observe_activation(project_id, body)


@router.post("/projects/{project_id}/dispatch-file-check")
def dispatch_file_check(project_id: str, body: host_dispatch.FileCheckInput):
    return host_dispatch.file_check(project_id, body)


@router.get("/projects/{project_id}/kickoff-report", response_class=HTMLResponse)
def read_kickoff_report(project_id: str, view: Literal["html", "metadata"] = "html"):
    db = Store()
    project = get(db, "projects", project_id)
    current = (project.get("metadata", {}).get("kickoff_report") or {}).get("revision")
    cursor = 0
    while True:
        page = db.events(project_id, after=cursor)
        for event in page["items"]:
            payload = event["payload"]
            if event["event_type"] == "HOST_PLAN_VALIDATED" and "kickoff" in payload:
                snap = payload["kickoff"]
                revision = fingerprint(snap)
                if current is not None and revision != current:
                    continue
                if view == "metadata":
                    from fastapi.responses import JSONResponse
                    return JSONResponse({"template": snap["template"], "revision": revision,
                                         "url": kickoff_report.report_url(project_id),
                                         "title": snap["title"]}, headers={"Cache-Control": "no-store"})
                return HTMLResponse(kickoff_report.render(snap, revision), headers={"Cache-Control": "no-store"})
        cursor = page["next_cursor"]
        if cursor >= page["latest_cursor"] or not page["items"]:
            raise HTTPException(404, "Project has no saved kickoff report")


def validate_plan(body):
    reject_secret(body.model_dump())
    nodes = {node.key: node for node in body.nodes}
    tasks = {task.key: task for task in body.tasks}
    if len(nodes) != len(body.nodes) or len(tasks) != len(body.tasks):
        raise HTTPException(422, "duplicate plan key")
    profiles = {"router", "workflow_worker", "explore_worker", "project_manager", "independent_reviewer"}
    if any(node.parent is not None and node.parent not in nodes for node in body.nodes):
        raise HTTPException(422, "unknown parent")
    for node in body.nodes:
        if node.profile not in profiles or (node.parent is not None and node.parent not in nodes):
            raise HTTPException(422, "invalid node profile or parent")
        seen = {node.key}
        parent = node.parent
        while parent:
            if parent in seen or len(seen) >= 6:
                raise HTTPException(422, "responsibility cycle or depth exceeded")
            seen.add(parent)
            parent = nodes[parent].parent
        if node.parent and not set(node.permissions) <= set(nodes[node.parent].permissions):
            raise HTTPException(422, "child permissions exceed parent")
    visiting, visited = set(), set()
    def visit(key):
        if key not in tasks or key in visiting:
            raise HTTPException(422, "DAG cycle or unknown dependency")
        if key in visited:
            return
        visiting.add(key)
        if tasks[key].node not in nodes:
            raise HTTPException(422, "unknown accountable node")
        reviewer = getattr(tasks[key], "reviewer", None)
        if reviewer is not None and (body.root_capability_id is None or reviewer not in nodes
                                     or nodes[reviewer].profile != "independent_reviewer"):
            raise HTTPException(422, "select an independent reviewer from this bound plan")
        for dependency in tasks[key].dependencies:
            visit(dependency)
        visiting.remove(key)
        visited.add(key)
    for key in tasks:
        visit(key)
    return nodes, tasks


def _handoff_names(orders):
    names = {}
    for task in orders:
        if isinstance(task, HostTaskRequest) and task.reviewed_inputs:
            for key, name in task.reviewed_inputs.items():
                names.setdefault(key, set()).add(name)
    return {key: sorted(values) for key, values in names.items()}


def _materialize(db, project_id, definitions, orders, nodes, node_ids, task_ids, *, limits=None, held=()):
    """Called inside an approved activation or an independently accepted split transaction."""
    saved_nodes, contracts, saved_tasks = [], [], []
    for node in definitions:
        saved_nodes.append(db.insert("responsibility_nodes", {
            **ResponsibilityNode(node_id=node_ids[node.key], project_id=project_id,
                parent_node_id=node_ids.get(node.parent), title=node.title, description=node.mission,
                accountable_owner=node_ids[node.key], status="ACTIVE", runtime_profile=node.profile).model_dump(mode="json"),
            "reason_for_existence": node.reason, "split_benefit": node.reason}))
        contracts.append(db.insert("responsibility_contracts", ResponsibilityContract(
            node_id=node_ids[node.key], scope=node.mission, non_goals=node.non_goals,
            acceptance_criteria=node.acceptance, permissions=node.permissions, budget_limit=node.budget)))
    outputs = _handoff_names(orders)
    for task in orders:
        record = Task(task_id=task_ids[task.key], project_id=project_id,
            node_id=node_ids[task.node], title=task.title, description=task.description,
            dependencies=[task_ids[key] for key in task.dependencies], status="READY").model_dump(mode="json")
        if task.key in outputs:
            record["handoff_names"] = outputs[task.key]
        if limits and task.key in limits:
            record["exclusive_outputs"] = {name: task_ids[key] if key is not None else None
                                           for name, key in limits[task.key].items()}
        if task.key in held:
            record["held_inputs"] = True
        if isinstance(task, HostTaskRequest) and task.reviewed_inputs:
            record["reviewed_inputs"] = {task_ids[key]: name for key, name in task.reviewed_inputs.items()}
        if isinstance(task, HostTaskRequest) and task.start_conditions:
            record["start_conditions"] = {task_ids[key]: rule for key, rule in task.start_conditions.items()}
        if isinstance(task, HostTaskRequest) and task.reviewer is not None:
            record["reviewer_node_id"] = node_ids[task.reviewer]
        if task.deerflow_output_files:
            record["deerflow_output_files"] = task.deerflow_output_files
        if task.charter:
            governance.validate_tools(task.charter, {"permissions": nodes[task.node].permissions})
            record["charter_spec"] = task.charter.model_dump()
        if task.routing_policy:
            record["routing_policy"] = task.routing_policy.model_dump()
        if task.deerflow_context:
            record["deerflow_context"] = task.deerflow_context
        if task.deerflow_output_limits:
            record["deerflow_output_limits"] = task.deerflow_output_limits
        saved_tasks.append(db.insert("tasks", record))
    return saved_nodes, contracts, saved_tasks


def _source_message(db, project, *, require_corrections=False):
    from services.coordinator.core import OWNER, digest as message_digest

    # Metadata locates the registration. Verify both ends of the original exchange.
    failure = HTTPException(422, "invalid source excerpt for this project")
    command = project.get("metadata", {}).get("coordinator_command")
    if not isinstance(command, str) or not command.startswith("coordinator:"):
        raise failure
    mid = command.removeprefix("coordinator:")
    try:
        registration = db.get("coordinator_commands", "kernel:" + command)["result"]
        original = db.get("coordinator_messages", mid)
        if require_corrections:
            session = db.get("coordinator_sessions", original["session_id"])
            if session["harness"].lower() != "dsh":
                raise HTTPException(422, "start conditions need a DSH thread that can receive new evidence")
        reply = original["response"]
        data = {k: original[k] for k in ("session_id", "thread_id", "content")}
        data["dedupe_key"] = original["dedupe_key"].removeprefix("message:")
        if (registration["project_id"] != project["project_id"] or original["owner_id"] != OWNER
                or original["role"] != "user" or original["status"] != "RESPONDED"
                or original["message_id"] != mid or reply["message_id"] != mid
                or reply["route"] != "project" or reply["effect"]["project_id"] != project["project_id"]
                or message_digest(data) != original["input_hash"]):
            raise failure
    except (KeyError, TypeError, AttributeError):
        raise failure from None
    return data["content"]


def _passages(original, title, lines):
    # Match original spans, never guess which occurrence an excerpt refers to.
    invalid = HTTPException(422, "invalid source excerpt for this project")
    remaining = list(original)
    intervals = []
    for fragment in (title, *lines):
        start = original.find(fragment)
        if start < 0 or not fragment.strip():
            raise invalid
        if start != original.rfind(fragment):
            raise HTTPException(422, "ambiguous source excerpt for this project")
        end = start + len(fragment)
        remaining[start:end] = " " * len(fragment)
        intervals.append((start, end))
    if len(set(lines)) != len(lines) or not "".join(remaining).strip():
        raise invalid
    # The first interval is the title. Combine overlapping facts in source order,
    # keeping separate excerpts separate even when they are adjacent.
    passages = []
    for start, end in sorted(intervals[1:]):
        if passages and start < passages[-1][1]:
            passages[-1] = (passages[-1][0], max(end, passages[-1][1]))
        else:
            passages.append((start, end))
    return [original[start:end] for start, end in passages]


def _handoff_name(name):
    return (name == name.strip() and name not in (".", "..") and len(name) <= 120
            and name.isprintable() and not any(c in name for c in ("/", "\\", ":")))

def _render_excerpts(db, project, body, nodes):
    orders = {task.key: task for task in body.tasks}
    conditional = {key for task in body.tasks for key in (task.start_conditions or {})}
    original = _source_message(db, project, require_corrections=bool(conditional))
    proposed = _handoff_names(body.tasks)
    for task in body.tasks:
        if task.start_conditions:
            start_conditions.validate_source(original, task, orders)
        selected = task.reviewed_inputs
        charter = task.charter or governance.Charter()
        tools = charter.tools if charter.tools is not None else nodes[task.node].permissions
        text_only = body.root_capability_id is not None and not (charter.read or charter.write or "files" in tools)
        if (task.start_conditions or task.key in conditional) and not text_only:
            raise HTTPException(422, "start conditions require ordinary native text tasks")
        if (selected or task.key in proposed) and not text_only:
            raise HTTPException(422, "reviewed inputs require native text tasks")
        quoted = isinstance(task.description, TaskExcerpts)
        if quoted and (not text_only or (task.dependencies and not (task.start_conditions or selected))):
            raise HTTPException(422, "source excerpts require an independent native text task")
        if selected:
            dependencies = set(task.dependencies)
            if (not quoted or not selected.keys() <= dependencies or len(task.dependencies) != len(dependencies)
                    or (not task.start_conditions and set(selected) != dependencies)
                    or len(set(selected.values())) != len(selected) or any(not _handoff_name(name) for name in selected.values())):
                raise HTTPException(422, "reviewed inputs require excerpts and one name per selected dependency")

    start_conditions.require_bindings(original, orders)
    allowed, limits, conflicts = handoff_scope.named_inputs(original, orders, nodes)
    for task in body.tasks:
        if task.reviewed_inputs:
            orders[task.key] = task.model_copy(update={"reviewed_inputs": allowed.get(task.key)})

    # Source assignments, the frozen plan and all subsequent reads use the same names.
    outputs = _handoff_names(orders.values())
    tasks = []
    for task in orders.values():
        selected = task.reviewed_inputs
        outgoing = outputs.get(task.key, [])
        description = task.description
        quoted = isinstance(description, TaskExcerpts)
        if selected:
            planned = "、".join(selected[key] for key in task.dependencies if key in selected)
            description = (f"请完成《{task.title}》。等待独立复核通过的前置原件：{planned}。"
                           "领取后逐份读取工单列出的原件，以实际内容为准，不得预填结论。用户原话：")
        elif quoted:
            description = f"请起草《{task.title}》。仅根据以下原话写作，保留适用条件和待核状态。"
        if quoted:
            passages = _passages(original, task.title, task.description.excerpts)
            description += "\n" + "\n".join(f"• {line}" for line in passages)
        if outgoing:
            description += (f"\n供下游读取的文字原件：{'、'.join(outgoing)}。每个名称单独提交一份，"
                            "只放允许转交的内容。内部核对过程留在证据里。"
                            f"交接原件和后续成果合计不得超过 {host_dispatch.MAX_REVIEW_BYTES} 字节，请为后续成果留足空间。")
        tasks.append(task.model_copy(update={"description": description}))
    return body.model_copy(update={"tasks": tasks}), limits, conflicts


def apply_plan(db, project_id, body, *, decision=None, continuation_digest=None):
    nodes, tasks = validate_plan(body)
    if body.dispatch_workspace is not None and body.root_capability_id is None:
        raise HTTPException(422, "native workspace requires a bound dispatch root")
    if body.root_capability_id is not None and (decision is not None or continuation_digest is not None):
        raise HTTPException(403, "ordinary native dispatch does not replace protected planning")
    with db.transaction():
        locked(db)
        project = get(db, "projects", project_id)
        if continuation_digest is not None:
            planning.continuation.confirm_plan(db, project_id, body, continuation_digest)
            if project["status"] != "COMPLETED":
                raise HTTPException(409, "accepted design completion required")
        elif decision is None:
            planning.protect(db, project_id)
        else:
            planning.delivery.confirm_plan(db, project_id, body, decision)
        current = planning.case_for(db, project_id) if decision is not None else None
        if current and current.get("engineering", {}).get("iteration"):
            from .planning.iteration import check_history
            check_history(db, current)
            if project["status"] != "DRAFT":
                raise HTTPException(409, "not a draft iteration")
        elif continuation_digest is None and (
                db.list("tasks", "project_id", project_id) or project["status"] != "DRAFT"):
            raise HTTPException(409, "project already planned or inactive")
        limits, conflicts = {}, {}
        if any(isinstance(task, HostTaskRequest) and (isinstance(task.description, TaskExcerpts)
                                                    or task.reviewed_inputs or task.start_conditions) for task in body.tasks):
            body, limits, conflicts = _render_excerpts(db, project, body, nodes)
        elif (isinstance(body, HostPlanRequest) and body.root_capability_id
              and project.get("metadata", {}).get("coordinator_command")):
            # Plain task descriptions cannot discard original prerequisites or recipient limits.
            original = _source_message(db, project)
            start_conditions.require_bindings(original, tasks)
            _, limits, conflicts = handoff_scope.named_inputs(original, tasks, nodes)
        held = {t.key for t in body.tasks if isinstance(t, HostTaskRequest) and not t.start_conditions
                and tasks[t.key].reviewed_inputs and not t.reviewed_inputs}
        node_ids = {key: new_id() for key in nodes}
        task_ids = {key: new_id() for key in tasks}
        saved_nodes, contracts, saved_tasks = _materialize(
            db, project_id, body.nodes, body.tasks, nodes, node_ids, task_ids, limits=limits, held=held)
        kickoff = kickoff_report.snapshot(project, body)
        for entry in kickoff["tasks"]:
            if entry["key"] in limits:
                entry["exclusive_outputs"] = limits[entry["key"]]
            if entry["key"] in conflicts:
                entry["handoff_conflicts"] = conflicts[entry["key"]]
            if entry["key"] in held:
                entry["held_inputs"] = True
        if body.root_capability_id and any(t.start_conditions for t in body.tasks):
            # Show the same nearest independent reviewer the dispatcher will use,
            # including when the editor did not have to specify their key.
            by_id = {n["node_id"]: n for n in saved_nodes}
            keys = {value: key for key, value in node_ids.items()}
            # Report the resolved assignment without rewriting the stored plan.
            saved_tasks = [dict(task) for task in saved_tasks]
            for entry, task in zip(kickoff["tasks"], saved_tasks, strict=True):
                reviewer = host_dispatch._reviewer(by_id[task["node_id"]], by_id, task.get("reviewer_node_id"))
                if reviewer:
                    entry["reviewer"] = keys[reviewer["node_id"]]
                    task["reviewer_node_id"] = reviewer["node_id"]
        report = {"template": kickoff_report.TEMPLATE, "revision": fingerprint(kickoff),
                  "url": kickoff_report.report_url(project_id)}
        db.update("projects", project_id, {"status": "ACTIVE", "metadata": {
            **project.get("metadata", {}), "execution_mode": "host", "contract": "v2.1", "kickoff_report": report}})
        emit(db, project_id, "HOST_PLAN_VALIDATED", {"node_ids": list(node_ids.values()), "task_ids": list(task_ids.values()),
                                                    "kickoff": kickoff})
        if body.root_capability_id is not None:
            host_dispatch.bind_plan(db, project_id, body.root_capability_id, body.dispatch_workspace)
        return {"nodes": saved_nodes, "contracts": contracts, "tasks": saved_tasks, "kickoff_report": report}


class ClaimInput(Contract):
    capability_id: Text
    identity: HostIdentity
    idempotency_key: Text
    managed_route: routing.Route | None = None
    adapter_mode: Literal["METERED", "OFFLINE"] | None = None
    lease_seconds: int = Field(default=1800, ge=10, le=3600)


@router.post("/tasks/{task_id}/claim", status_code=201)
def claim(task_id: str, body: ClaimInput):
    from .workbench_roles import require_channel
    identity = body.identity.model_dump()
    db = Store()
    with db.transaction():
        locked(db)
        cap = registered(db, identity)
        if cap["capability_id"] != body.capability_id:
            raise HTTPException(403, "capability identity mismatch")
        cap = cap["declaration"]
        task = get(db, "tasks", task_id)
        require_channel(db, task, body.capability_id)
        seat = host_dispatch.require_seat(db, task, identity, body.idempotency_key, "worker", cap)
        binding = planning.delivery.authority(db, task, body.capability_id)
        if body.managed_route and (body.managed_route.model_dump() not in task.get("routing_policy", {}).get("routes", [])
                                   or body.managed_route.model != cap["model"]):
            raise HTTPException(403, "managed child requires a matching initial route")
        project = get(db, "projects", task["project_id"])
        if body.adapter_mode and (not body.managed_route or
                body.adapter_mode != routing.grant(db, task["project_id"])["mode"]):
            raise HTTPException(403, "registered adapter mode differs from owner route authorization")
        settings = db.list("settings", "setting_id", "execution")
        if project["status"] != "ACTIVE" or (settings and not settings[0]["enabled"]):
            raise HTTPException(409, "execution paused or project inactive")
        for old in db.list("host_work_orders", "task_id", task_id):
            if old["claim_key"] == body.idempotency_key:
                if old["order"]["identity"] != identity:
                    raise HTTPException(409, "claim key owner mismatch")
                initial = old["order"]["task_input"].get("initial_route")
                if initial != (body.managed_route.model_dump() if body.managed_route else None):
                    raise HTTPException(409, "initial route differs from original claim")
                active = get(db, "attempts", old["attempt_id"])
                if binding:
                    planning.delivery.verify_order(old["order"], binding)
                if active["status"] != "RUNNING" or datetime.fromisoformat(active["lease_expires_at"]) <= now():
                    raise HTTPException(409, "claim lease is no longer active")
                if get(db, "responsibility_nodes", old["order"]["node_id"])["status"] != "ACTIVE":
                    raise HTTPException(403, "responsibility revoked")
                governance.check_proof(db, old["order"])
                return old["order"]
        if task.get("routing_policy"):
            sid = identity["provider_session_id"]
            if any(saved["order"]["identity"]["harness"] == "dsh" and
                   saved["order"]["identity"]["provider_session_id"] == sid
                   for saved in db.list("host_work_orders")):
                raise HTTPException(409, "DSH child session already bound, resume its original order")
        execution_manifest = None
        if LINUX_CONTAINER_TOOL in cap["tools"]:
            if WINDOWS_JOB_TOOL in cap["tools"] or not cap.get("execution_manifest"):
                raise HTTPException(409, "A dedicated Linux declaration with a pinned execution manifest is required")
            try:
                execution_manifest = freeze_execution_manifest(cap["execution_manifest"])
            except ValueError as error:
                raise HTTPException(409, "Invalid declared DeerFlow execution manifest") from error
        if task["status"] not in ("READY", "UNVERIFIED"):
            raise HTTPException(409, "task already owned or terminal")
        if task.get("recovery_key") and body.idempotency_key != task["recovery_key"]:
            raise HTTPException(409, "recovery already assigned")
        for attempt_id in task["attempt_ids"]:
            previous = get(db, "attempts", attempt_id)
            if previous["status"] in ("RUNNING", "SUSPENDED") or (previous["status"] == "SUBMITTED" and not previous["review_id"]):
                raise HTTPException(409, "attempt already owns task")
        upstream, upstream_context = [], []
        review_space = host_dispatch.MAX_REVIEW_BYTES
        for dependency in task["dependencies"]:
            parent = get(db, "tasks", dependency)
            if parent["status"] != "DONE" or not parent["attempt_ids"]:
                raise HTTPException(409, "join barrier: upstream not independently accepted")
            source = get(db, "attempts", parent["attempt_ids"][-1])
            if parent["project_id"] != task["project_id"] or source["task_id"] != dependency:
                raise HTTPException(409, "upstream work belongs to a different project or task")
            parent_refs = []
            selected = task.get("reviewed_inputs", {}).get(dependency)
            if not selected and handoff_scope.selection_only(task):
                # Readiness or a held selection never authorizes extra attachments.
                continue
            for artifact_id in source["artifact_ids"]:
                artifact = get(db, "artifacts", artifact_id)
                if selected and artifact["name"] != selected:
                    continue
                if (artifact["attempt_id"] != source["attempt_id"]
                        or artifact.get("project_id", task["project_id"]) != task["project_id"]):
                    raise HTTPException(409, "upstream artifact has a different owner")
                if not handoff_scope.permits(parent, artifact["name"], task["task_id"]):
                    continue
                if source.get("provider") == "host":
                    _, _, data = governance.reviewed(db, artifact_id, task["project_id"])
                    if selected:
                        review_space -= len(data)
                parent_refs.append({key: artifact[key] for key in ("artifact_id", "version", "sha256", "name")})
            if selected and (len(parent_refs) != 1 or source.get("provider") != "host"):
                raise HTTPException(409, "expected one reviewed original for this dependency")
            upstream.extend(parent_refs)
            if task.get("deerflow_context"):
                evidence_ids = source.get("evidence_ids", [])
                excerpt = None
                if evidence_ids:
                    evidence = get(db, "evidence", evidence_ids[0])
                    if (evidence["attempt_id"] != source["attempt_id"] or evidence["task_id"] != dependency
                            or evidence["artifact_id"] not in source["artifact_ids"]):
                        raise HTTPException(409, "upstream evidence has a different owner")
                    statement = evidence["statement"]
                    excerpt = {"evidence_id": evidence["evidence_id"], "artifact_id": evidence["artifact_id"],
                               "text": statement[:384], "statement_sha256": digest(statement), "truncated": len(statement) > 384}
                upstream_context.append({"task_id": dependency, "source_attempt_id": source["attempt_id"],
                    "review_id": source.get("review_id"), "artifacts": parent_refs, "evidence_excerpt": excerpt})
        node = get(db, "responsibility_nodes", task["node_id"])
        if node["status"] != "ACTIVE":
            raise HTTPException(403, "responsibility revoked")
        contract = db.list("responsibility_contracts", "node_id", node["node_id"])[-1]
        expires = now() + timedelta(seconds=body.lease_seconds)
        attempt = Attempt(task_id=task_id, provider="host", model=cap["model"], status="RUNNING",
            session_id=identity["provider_session_id"], lease_expires_at=expires,
            execution_round_seq=len(task["attempt_ids"]) + 1)
        lease_id = new_id()
        from services.control_plane.learning import pin_playbook
        playbook = pin_playbook(db, project)
        task_input = {"title": task["title"], "description": task["description"], "constraints": project["constraints"]}
        if task.get("start_conditions"):
            if not seat or not seat.get("condition_proofs"):
                raise HTTPException(409, "missing independently confirmed start conditions")
            task_input["start_conditions_met"] = True
        extra = start_conditions.supplement(db, seat)
        if extra:
            task_input["supplement"] = extra
        if host_dispatch.requires_text_review(db, task):
            task_input["review_output_max_bytes"] = review_space
        if binding:
            task_input["planning"] = binding["handoff"]
        if cap["workspace"] == "native-text-job":
            task_input["native_booking"] = True
        if task["attempt_ids"]:
            task_input["previous_attempt_id"] = task["attempt_ids"][-1]
            previous = get(db, "attempts", task_input["previous_attempt_id"])
            if previous.get("review_id"):
                review = get(db, "reviews", previous["review_id"])
                if previous["task_id"] != task_id or review["attempt_id"] != previous["attempt_id"]:
                    raise HTTPException(409, "previous review does not belong to this task")
                task_input["prior_review"] = {key: review[key] for key in
                    ("review_id", "conclusion", "findings", "unverified", "evidence_refs") if key in review}
            task_input.update(host_dispatch.retry_feedback(db, task, seat))
        if task.get("routing_policy"):
            task_input["routing_policy"] = routing.freeze(db, task, contract, cap)
            if body.managed_route:
                task_input["initial_route"] = body.managed_route.model_dump()
        if execution_manifest is not None:
            task_input["deerflow_execution_manifest"] = execution_manifest
        if task.get("deerflow_output_files"):
            task_input["deerflow_output_files"] = task["deerflow_output_files"]
        if task.get("deerflow_output_limits"):
            task_input["deerflow_output_limits"] = task["deerflow_output_limits"]
        order = WorkOrder(attempt_id=attempt.attempt_id, project_id=project["project_id"], task_id=task_id,
            node_id=node["node_id"], identity=body.identity, lease_id=lease_id, fencing_token=attempt.fencing_token,
            lease_expires_at=expires, responsibility=contract,
            task_input=task_input,
            upstream_artifacts=upstream, playbook=playbook, permission_gaps=cap["permission_gaps"]).model_dump(mode="json")
        order["charter"] = governance.freeze(db, task, contract, cap, order)
        if task.get("deerflow_context"):
            if "deerflow" not in contract["permissions"]:
                raise HTTPException(403, "DeerFlow context is outside the task authority")
            try:
                order["task_input"]["deerflow_context"] = freeze_context(order, cap, upstream_context)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
        saved_attempt = {**attempt.model_dump(mode="json"), "host_identity": identity,
            "lease_id": lease_id, "capability_id": body.capability_id, "usage": {"status": "UNAVAILABLE"}, "playbook": playbook}
        if task.get("deerflow_output_files"):
            saved_attempt["deerflow_output_files"] = task["deerflow_output_files"]
        if task.get("deerflow_output_limits"):
            saved_attempt["deerflow_output_policy"] = order["task_input"]["deerflow_context"]["snapshot"]["output_policy"]
        db.insert("attempts", saved_attempt)
        db.insert("host_work_orders", {"attempt_id": attempt.attempt_id, "task_id": task_id,
            "claim_key": body.idempotency_key, "order": order})
        db.update("tasks", task_id, {"status": "IN_PROGRESS", "attempt_ids": task["attempt_ids"] + [attempt.attempt_id],
                                     **({"recovery_key": None} if task.get("recovery_key") else {})})
        emit(db, project["project_id"], "HOST_ATTEMPT_CLAIMED", {"attempt_id": attempt.attempt_id,
            "identity": identity, "permission_gaps": cap["permission_gaps"]})
        return order


def owned_attempt(db, body, attempt_id=None):
    from .workbench_roles import require_channel
    attempt = get(db, "attempts", attempt_id or body.attempt_id)
    require_channel(db, get(db, "tasks", attempt["task_id"]), fingerprint(body.identity.model_dump()))
    if attempt.get("host_identity") != body.identity.model_dump():
        raise HTTPException(403, "execution owner mismatch")
    if attempt["status"] == "CANCELLED":
        raise HTTPException(409, "cancelled; late result rejected")
    if attempt["fencing_token"] != body.fencing_token or attempt.get("lease_id") != body.lease_id:
        raise HTTPException(409, "stale lease or fencing token")
    planning.delivery.check_attempt(db, attempt)
    return attempt


def active_result(db, body, attempt_id=None):
    attempt = owned_attempt(db, body, attempt_id)
    governance.check_proof(db, get(db, "host_work_orders", attempt["attempt_id"])["order"])
    return attempt


def require_unfrozen_container(attempt):
    if (attempt.get("deerflow_container") or {}).get("state") == "CHECKPOINTING":
        raise HTTPException(409, "container checkpoint replacement is in progress")


def require_output_authority(db, attempt, *, allow_checkpoint=False):
    require_execution_deadline(attempt)
    if not allow_checkpoint:
        require_unfrozen_container(attempt)
    if not attempt.get("deerflow_grant_id"):
        raise HTTPException(403, "No approved DeerFlow dispatch")
    grant_ids = [attempt["deerflow_grant_id"], *(step["grant_id"] for step in attempt.get("deerflow_continuations", []))]
    for grant_id in grant_ids:
        grant = get(db, "policy_grants", grant_id)
        if grant["status"] != "ACTIVE" or datetime.fromisoformat(grant["expires_at"]) <= now():
            raise HTTPException(403, "DeerFlow grant expired or revoked")
    task = get(db, "tasks", attempt["task_id"])
    if (task["status"] != "IN_PROGRESS" or get(db, "projects", task["project_id"])["status"] != "ACTIVE"
            or get(db, "responsibility_nodes", task["node_id"])["status"] != "ACTIVE"
            or attempt["status"] != "RUNNING" or datetime.fromisoformat(attempt["lease_expires_at"]) <= now()):
        raise HTTPException(403, "DeerFlow output authority is no longer active")
    settings = db.list("settings", "setting_id", "execution")
    if settings and not settings[0]["enabled"]:
        raise HTTPException(403, "execution paused")


def require_execution_deadline(attempt):
    deadline = attempt.get("dedicated_deadline")
    if deadline and now() >= datetime.fromisoformat(deadline["deadline_at"]):
        raise HTTPException(409, "dedicated execution deadline elapsed")


class HeartbeatInput(Contract):
    identity: HostIdentity
    lease_id: Text
    fencing_token: Text
    source_ref: Text
    lease_seconds: int = Field(default=1800, ge=10, le=3600)


def costs_pending(work):
    return any(call["cost_status"] == "PENDING" for call in
               [*work.get("native_runs", []), *work.get("calls", [])])


@router.post('/attempts/{attempt_id}/heartbeat')
def heartbeat(attempt_id: str, body: HeartbeatInput):
    reject_secret(body.model_dump())
    db = Store()
    with db.transaction():
        locked(db)
        attempt = active_result(db, body, attempt_id)
        require_unfrozen_container(attempt)
        if attempt['status'] != 'RUNNING' or datetime.fromisoformat(attempt['lease_expires_at']) <= now():
            raise HTTPException(409, 'Expired or inactive attempt cannot renew its lease')
        task = get(db, 'tasks', attempt['task_id'])
        if task['status'] != 'IN_PROGRESS' or get(db, 'projects', task['project_id'])['status'] != 'ACTIVE':
            raise HTTPException(409, 'Execution context is no longer active')
        if get(db, 'responsibility_nodes', task['node_id'])['status'] != 'ACTIVE':
            raise HTTPException(403, 'Responsibility revoked')
        expires = (now() + timedelta(seconds=body.lease_seconds)).isoformat()
        record = get(db, 'host_work_orders', attempt_id)
        host_dispatch.require_claimed_seat(db, task, body.identity.model_dump(), record)
        db.update('attempts', attempt_id, {'lease_expires_at': expires, 'heartbeat_at': now().isoformat(),
            'heartbeat_source': body.source_ref, 'reconciliation_status': 'PENDING' if costs_pending(record) else 'RECONCILED'})
        order = {**record['order'], 'lease_expires_at': expires}
        db.update('host_work_orders', attempt_id, {'order': order})
        emit(db, task['project_id'], 'HOST_HEARTBEAT_OBSERVED', {'attempt_id': attempt_id,
            'identity': body.identity.model_dump(), 'source_ref': body.source_ref,
            'identity_assurance': 'LOCAL_MAPPING_NOT_AUTHENTICATED'})
        return order


@router.post("/results", status_code=201)
def submit_result(body: ExecutionResult):
    data = body.model_dump(mode="json")
    reject_secret(data)
    for item in body.artifacts:
        path = PurePosixPath(item.name.replace("\\", "/"))
        if path.is_absolute() or len(path.parts) != 1 or ":" in item.name or item.name in (".", ".."):
            raise HTTPException(422, "artifact name must be a plain filename")
    if any(item.artifact_index >= len(body.artifacts) for item in body.evidence):
        raise HTTPException(422, "evidence artifact index out of range")
    if body.status == "SUBMITTED" and (not body.artifacts or not body.evidence):
        raise HTTPException(422, "submitted result requires artifacts and evidence")
    missing = set(range(len(body.artifacts))) - {item.artifact_index for item in body.evidence}
    if any(a.supersedes for a in body.artifacts) and (body.status != "SUBMITTED" or missing):
        raise HTTPException(422, "a revision requires a submitted result with complete evidence")
    db = Store()
    key = f"{body.attempt_id}:{body.idempotency_key}"
    with db.transaction():
        locked(db)
        attempt = owned_attempt(db, body)
        previous = db.list("host_results", "dedupe_key", key)
        if previous:
            if previous[0]["fingerprint"] != fingerprint(data):
                raise HTTPException(409, "result idempotency conflict")
            return previous[0]["response"]
        # A reviewer cannot accept a missing link. Leave the original lease open for correction.
        if body.status == "SUBMITTED" and missing:
            raise HTTPException(422, f"each artifact requires evidence. Missing evidence for artifact_index {min(missing)}")
        case = planning.case_for(db, get(db, "tasks", attempt["task_id"])["project_id"])
        if case and "engineering" in case and body.status == "SUBMITTED":
            from .workbench_roles import require_channel
            require_channel(db, get(db, "tasks", attempt["task_id"]), attempt["capability_id"], closing=True)
        if case and "direct" in case and any(
                not a.name.lower().endswith((".txt", ".md")) or a.content_type not in ("text/plain", "text/markdown")
                or a.supersedes for a in body.artifacts):
            raise HTTPException(422, "Local drafts only accept new plain text or Markdown artifacts")
        governance.check_proof(db, get(db, "host_work_orders", body.attempt_id)["order"])
        deadline = attempt.get("dedicated_deadline")
        if deadline and now() >= datetime.fromisoformat(deadline["deadline_at"]):
            raise HTTPException(409, "dedicated execution deadline elapsed")
        if attempt.get("deerflow_resume_pending"):
            raise HTTPException(409, "checkpoint continuation has not reconciled its Run")
        if attempt.get("deerflow_container"):
            require_output_authority(db, attempt)
            native = attempt.get("deerflow_gateway_status")
            expected_status = "SUBMITTED" if native == "success" else "FAILED"
            if (not current_deerflow_run(attempt) or body.trace_id != current_deerflow_run(attempt)
                    or native not in ("success", "error", "timeout", "interrupted")
                    or not attempt.get("deerflow_terminal_event_seen") or body.status != expected_status
                    or body.idempotency_key != "deerflow-run-" + body.trace_id):
                raise HTTPException(409, "expected the canonical terminal container Run result")
        if attempt.get("deerflow_continuations"):
            require_output_authority(db, attempt)
            if (body.trace_id != current_deerflow_run(attempt) or not attempt.get("deerflow_terminal_event_seen")
                    or body.idempotency_key != "deerflow-run-" + body.trace_id):
                raise HTTPException(409, "expected the current checkpoint continuation Run")
        if attempt.get("deerflow_output_files"):
            if body.status == "SUBMITTED":
                require_output_authority(db, attempt)
                if (current_deerflow_run(attempt) != body.trace_id or attempt.get("deerflow_gateway_status") != "success"
                        or not attempt.get("deerflow_terminal_event_seen") or body.idempotency_key != "deerflow-run-" + body.trace_id):
                    raise HTTPException(409, "Expected the authorized, successful terminal Run")
                if ([item.name for item in body.artifacts] != ["deerflow-run.json", *attempt["deerflow_output_files"]]
                        or {item.artifact_index for item in body.evidence} != set(range(len(body.artifacts)))):
                    raise HTTPException(422, "DeerFlow output manifest does not match approved work order")
                policy = attempt.get("deerflow_output_policy", {})
                try:
                    work = get(db, "host_work_orders", attempt["attempt_id"])["order"]
                    retained = retained_report_outputs(work["task_input"], attempt, body.trace_id)
                except (KeyError, TypeError, ValueError):
                    raise HTTPException(409, "invalid sealed report source for result") from None
                for item in body.artifacts[1:]:
                    if item.name in retained and hashlib.sha256(item.content.encode("utf8")).hexdigest() != retained[item.name]:
                        raise HTTPException(409, "retained report output differs from the sealed source")
                    if policy and (item.content_type != policy[item.name]["content_type"]
                                   or len(item.content.encode("utf8")) > policy[item.name]["max_bytes"]):
                        raise HTTPException(422, "DeerFlow output exceeds its approved type or byte limit")
            elif body.artifacts or body.evidence:
                raise HTTPException(422, "Only successful DeerFlow runs may deliver these output files")
        if attempt["status"] != "RUNNING" or datetime.fromisoformat(attempt["lease_expires_at"]) <= now():
            raise HTTPException(409, "attempt not active or lease expired")
        task = get(db, "tasks", attempt["task_id"])
        if task["status"] != "IN_PROGRESS" or get(db, "projects", task["project_id"])["status"] != "ACTIVE":
            raise HTTPException(409, "task or project is no longer active")
        if get(db, "responsibility_nodes", task["node_id"])["status"] != "ACTIVE":
            raise HTTPException(403, "responsibility revoked")
        from services.control_plane.exchange import require_closed_threads, revisions
        if body.status == "SUBMITTED":
            require_closed_threads(db, task)
        work = get(db, "host_work_orders", body.attempt_id)
        host_dispatch.require_claimed_seat(db, task, data["identity"], work)
        order = work["order"]
        if task["attempt_ids"][-1] != body.attempt_id or any(
                not row["enabled"] for row in db.list("settings", "setting_id", "execution")):
            raise HTTPException(409, "execution paused or attempt superseded")
        if order["task_input"].get("native_booking") or work.get("native_runs"):
            runs = work.get("native_runs", [])
            if (work.get("native_active") or not runs or runs[-1]["status"] != "RETURNED"
                    or runs[-1]["run_id"] != body.trace_id or work.get("native_submission_hash") != fingerprint(data)):
                raise HTTPException(409, "native supervision and matching provider receipt required")
        if body.status == "SUBMITTED":
            host_dispatch.check_text_handoff(db, task, work, body.artifacts)
        model_report = routing.result(db, order, body.status) if order["task_input"].get("routing_policy") else {}
        changes = revisions(db, order, body.artifacts)
        root = Path(os.environ.get("CEO_AGENT_ARTIFACTS", "data/artifacts")).resolve()
        root.mkdir(parents=True, exist_ok=True)
        artifacts, evidence = [], []
        for item, revision in zip(body.artifacts, changes):
            artifact_id = new_id()
            path = root / f"{artifact_id}.txt"
            content = item.content.encode("utf-8")
            with path.open("xb") as output:
                output.write(content)
            artifact = db.insert("artifacts", {**Artifact(artifact_id=artifact_id,
                attempt_id=body.attempt_id, name=item.name, content_type=item.content_type,
                sha256=hashlib.sha256(content).hexdigest(), storage_path=str(path)).model_dump(mode="json"),
                "project_id": task["project_id"], "host_identity": data["identity"], **revision})
            artifacts.append(artifact)
        for item in body.evidence:
            evidence.append(db.insert("evidence", Evidence(task_id=task["task_id"], attempt_id=body.attempt_id,
                artifact_id=artifacts[item.artifact_index]["artifact_id"], statement=item.statement)))
        response = {"attempt_id": body.attempt_id, "status": body.status,
            "artifact_ids": [item["artifact_id"] for item in artifacts],
            "evidence_ids": [item["evidence_id"] for item in evidence], "usage": data["usage"],
            "review_note": "未经人工抽验"}
        inputs = get(db, "host_work_orders", body.attempt_id).get("inputs")
        if inputs:
            response["inputs"] = inputs
        response.update(model_report)
        if work.get("native_runs"):
            response["native_receipts"] = work["native_runs"]
        result_ref = fingerprint(data)
        submitted = db.insert("host_results", {"dedupe_key": key, "fingerprint": result_ref, "result": data,
                                               "response": response})
        original_ref = {}
        if case and "engineering" in case and body.status == "SUBMITTED":
            from .submission_originals import stamp
            original = stamp(task, attempt, artifacts, evidence, submitted["result_id"], result_ref)
            db.update("host_work_orders", body.attempt_id, {"submission_originals": original})
            original_ref["submission_originals_ref"] = fingerprint(original)
        db.update("attempts", body.attempt_id, {**response, **original_ref, "cleanup_status": body.cleanup_status,
            "reconciliation_status": "PENDING" if costs_pending(work) else "RECONCILED",
            "trace_id": body.trace_id, "updated_at": now().isoformat()})
        db.update("tasks", task["task_id"], {"status": "UNVERIFIED" if body.status != "CANCELLED" else "CANCELLED"})
        for event in body.events:
            emit(db, task["project_id"], "HOST_EVENT", {"attempt_id": body.attempt_id, "event": event.model_dump(mode="json")})
        emit(db, task["project_id"], "HOST_RESULT_SUBMITTED", {"attempt_id": body.attempt_id,
            "identity": data["identity"], "usage": data["usage"], "trace_id": body.trace_id,
            "artifact_ids": response["artifact_ids"], "evidence_ids": response["evidence_ids"]})
        return response


class HostReview(ReviewSubmission):
    confirmed_conditions: dict[Text, start_conditions.Confirmation] | None = Field(
        default=None, min_length=1, exclude_if=lambda value: value is None)


@router.post("/attempts/{attempt_id}/review", status_code=201)
def review(attempt_id: str, body: HostReview):
    data = body.model_dump(mode="json")
    reject_secret(data)
    db = Store()
    with db.transaction():
        locked(db)
        reviewer_cap = registered(db, data["identity"])["declaration"]
        attempt = get(db, "attempts", attempt_id)
        if attempt.get("provider") != "host" or attempt["status"] != "SUBMITTED":
            raise HTTPException(409, "host review requires a submitted host attempt")
        planning.delivery.check_attempt(db, attempt)
        task = get(db, "tasks", attempt["task_id"])
        from .workbench_roles import require_channel
        require_channel(db, task, fingerprint(data["identity"]), review=True, closing=body.conclusion == "PASSED")
        key = f"{attempt_id}:{body.idempotency_key}"
        prior = db.list("host_reviews", "dedupe_key", key)
        if prior:
            if prior[0]["fingerprint"] != fingerprint(data):
                raise HTTPException(409, "review idempotency conflict")
            return prior[0]["response"]
        host_dispatch.require_seat(db, task, data["identity"], body.idempotency_key, "reviewer", reviewer_cap, attempt_id)
        if get(db, 'projects', task['project_id'])['status'] != 'ACTIVE' or task['status'] != 'UNVERIFIED' or task['attempt_ids'][-1] != attempt_id:
            raise HTTPException(409, 'Review context is no longer active')
        if get(db, 'responsibility_nodes', task['node_id'])['status'] != 'ACTIVE':
            raise HTTPException(403, 'Responsibility revoked')
        if attempt["review_id"]:
            raise HTTPException(409, "final review already exists; remediate in new attempt")
        if set(body.evidence_refs) != set(attempt["evidence_ids"]):
            raise HTTPException(409, "review must cover this attempt's full evidence set")
        stamps, evidence_stamps = {}, {}
        for evidence_id in body.evidence_refs:
            evidence = get(db, "evidence", evidence_id)
            if evidence["attempt_id"] != attempt_id or evidence["task_id"] != task["task_id"]:
                raise HTTPException(409, "evidence belongs to another attempt")
            artifact = get(db, "artifacts", evidence["artifact_id"])
            governance.host_artifact_bytes(artifact, attempt, task)
            stamps[artifact["artifact_id"]] = governance.artifact_stamp(artifact)
            evidence_stamps[evidence_id] = fingerprint(evidence)
        if set(stamps) != set(attempt["artifact_ids"]):
            raise HTTPException(409, "not all artifacts have evidence")
        owner = attempt["host_identity"]
        sessions = {owner["provider_session_id"]}
        sessions.update(run.get("native_session_id") for run in
                        get(db, "host_work_orders", attempt_id).get("native_runs", []))
        self_review = (data["identity"]["provider_session_id"] in sessions or data["identity"]["agent_id"] == owner["agent_id"])
        blocking = body.conclusion != "PASSED" or bool(body.unverified) or any(
            str(item.get("severity", "")).lower() in ("high", "blocker", "critical", "major") for item in body.findings)
        accepted = not self_review and not blocking
        if accepted:
            if task.get("reviewed_inputs"):
                host_dispatch.reviewed_text(db, task, get(db, "host_work_orders", attempt_id))
            from services.control_plane.exchange import require_closed_threads
            require_closed_threads(db, task)
            planning.continuation.require_tests(db, task, attempt)
        confirmations = start_conditions.confirm(db, task, attempt, getattr(body, "confirmed_conditions", None), accepted)
        record = db.insert("reviews", {**confirmations, "attempt_id": attempt_id, "reviewer_type": "AGENT_SELF_REVIEW" if self_review else "HOST_INDEPENDENT",
            "reviewer_id": fingerprint(data["identity"]), "status": "AI_REVIEWED", "findings": body.findings,
            "evidence_refs": body.evidence_refs, "unverified": body.unverified, "host_identity": data["identity"],
            "conclusion": "PASSED" if accepted else "UNVERIFIED", "trace_id": body.trace_id, "review_note": "未经人工抽验"})
        if not self_review:
            db.update("attempts", attempt_id, {"review_id": record["review_id"]})
        db.update("tasks", task["task_id"], {"status": "DONE" if accepted else "UNVERIFIED"})
        db.insert("host_reviews", {"review_id": record["review_id"], "dedupe_key": key,
            "fingerprint": fingerprint(data), "response": record, "artifact_stamps": stamps,
            "evidence_stamps": evidence_stamps})
        emit(db, task["project_id"], "HOST_REVIEW_SUBMITTED", {"attempt_id": attempt_id,
            "review_id": record["review_id"], "independent": not self_review, "accepted": accepted})
        if accepted:
            emit(db, task["project_id"], "TASK_DONE", {"task_id": task["task_id"], "attempt_id": attempt_id})
            from .planning import delegation
            delegation.on_accepted(db, task, attempt, record)
            tasks = db.list("tasks", "project_id", task["project_id"])
            decisions = db.list("decisions", "project_id", task["project_id"])
            if all(item["status"] == "DONE" for item in tasks) and not any(item["status"] == "PENDING" for item in decisions):
                db.update("projects", task["project_id"], {"status": "COMPLETED", "updated_at": now().isoformat()})
                emit(db, task["project_id"], "PROJECT_COMPLETED", {"project_id": task["project_id"]})
        return record


class DeerFlowLease(Contract):
    identity: HostIdentity
    lease_id: Text
    fencing_token: Text


class DeerFlowDispatch(DeerFlowLease):
    model_name: Text
    phase: Literal["prepare", "execute"] = "execute"


DEERFLOW_INFERENCE = {"provider": "deepseek", "model": "deepseek-v4-pro",
                      "endpoint": "https://api.deepseek.com/chat/completions"}


def deerflow_dispatch_params(task_input, model, release):
    params = {"prompt_sha256": digest(task_input["description"]), "model_name": model}
    if release is not None:
        params["deerflow_execution_manifest_sha256"] = release["execution_manifest_sha256"]
    for field in ("deerflow_output_files", "deerflow_output_limits"):
        if task_input.get(field):
            params[field] = task_input[field]
    if context := task_input.get("deerflow_context"):
        params.update(deerflow_context_sha256=context["sha256"], deerflow_context_version=context["snapshot"]["version"])
    return params


def require_deerflow_tool(order):
    rules = (order.get("charter") or {}).get("rules", {})
    if rules.get("tool_allowlist") is not None and "deerflow" not in rules["tool_allowlist"]:
        raise HTTPException(403, "DeerFlow excluded by the frozen charter")


def deerflow_dispatch_permission(db, order, params, *, exact_resource, bound_grant_id=None):
    require_deerflow_tool(order)
    permission = PermissionInput(node_id=order["node_id"], capability="deerflow", action="run",
        resource=f"deerflow/{order['task_id']}", environment="local", params=params)
    if not bound_grant_id:
        return evaluate_permission(db, permission, exact_resource=exact_resource)
    try:
        grant = db.get("policy_grants", bound_grant_id)
    except KeyError:
        return {"decision": "DENY"}

    # Reuse the permission evaluator against the specific grant pinned at prepare.
    def list_bound(table, field, value):
        if table == "policy_grants":
            return [grant] if grant.get(field) == value else []
        return db.list(table, field, value)

    bound_store = SimpleNamespace(get=db.get, list=list_bound)
    return evaluate_permission(bound_store, permission, exact_resource=exact_resource)


@router.post("/attempts/{attempt_id}/deerflow-dispatch")
def authorize_deerflow_dispatch(attempt_id: str, body: DeerFlowDispatch):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = active_result(db, body, attempt_id)
        require_execution_deadline(attempt)
        if attempt["status"] != "RUNNING" or datetime.fromisoformat(attempt["lease_expires_at"]) <= now():
            raise HTTPException(409, "inactive DeerFlow dispatch lease")
        if body.model_name != attempt["model"]:
            raise HTTPException(403, "model differs from the claimed profile")
        container = attempt.get("deerflow_container")
        declared = registered(db, body.identity.model_dump())["declaration"]
        linux = LINUX_CONTAINER_TOOL in declared["tools"]
        if body.phase == "execute" and (
                (container and container["state"] != "RUNNING")
                or (linux and not container)):
            raise HTTPException(409, "owned running container must precede native dispatch")
        record = get(db, "host_work_orders", attempt_id)
        order = record["order"]
        release = None
        if linux or container:
            try:
                release = execution_binding(order["task_input"], declared)
            except ValueError as error:
                raise HTTPException(409, "Pinned DeerFlow execution manifest is required for dispatch") from error
            if container and any(container.get(key) != value for key, value in release.items()):
                raise HTTPException(409, "Container registration differs from the pinned execution manifest")
        settings = db.list("settings", "setting_id", "execution")
        if settings and not settings[0]["enabled"]:
            raise HTTPException(403, "execution paused")
        if (get(db, "projects", order["project_id"])["status"] != "ACTIVE"
                or get(db, "tasks", order["task_id"])["status"] != "IN_PROGRESS"):
            raise HTTPException(409, "DeerFlow work order no longer active")
        task_input = order["task_input"]
        context = task_input.get("deerflow_context")
        exact_resource = bool(task_input.get("deerflow_output_files") or context or release)
        previous = attempt.get("deerflow_grant_id")
        inferred = attempt.get("deerflow_inference_approved") is True
        inference_eligible = linux and body.model_name == DEERFLOW_INFERENCE["model"]
        if inferred and (not previous or not inference_eligible):
            raise HTTPException(403, "DeerFlow inference dispatch binding changed")
        params = deerflow_dispatch_params(task_input, body.model_name, release)
        if inferred or (not previous and inference_eligible):
            params["deerflow_inference"] = DEERFLOW_INFERENCE
        grant = deerflow_dispatch_permission(db, order, params, exact_resource=exact_resource, bound_grant_id=previous)
        if grant["decision"] != "ALLOW" and not previous and "deerflow_inference" in params:
            del params["deerflow_inference"]
            grant = deerflow_dispatch_permission(db, order, params, exact_resource=exact_resource)
        if grant["decision"] != "ALLOW":
            raise HTTPException(403, "DeerFlow run requires an active matching Kernel grant")
        binding = {"deerflow_grant_id": grant["grant_id"]}
        if "deerflow_inference" in params:
            binding["deerflow_inference_approved"] = True
        if context:
            try:
                sent_hash = digest(dispatch_prompt(order["task_input"], grant["grant_id"]))
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
            if previous and attempt.get("deerflow_input_sha256") != sent_hash:
                raise HTTPException(409, "DeerFlow dispatch differs from the pinned model input")
            binding.update(deerflow_context_sha256=context["sha256"], deerflow_input_sha256=sent_hash)
            grant = {**grant, "input_sha256": sent_hash}
        if not previous:
            db.update("attempts", attempt_id, binding)
            order = {**order, "grant_refs": [*order["grant_refs"], grant["grant_id"]]}
            db.update("host_work_orders", attempt_id, {"order": order})
            emit(db, order["project_id"], "DEERFLOW_DISPATCH_AUTHORIZED",
                 {"attempt_id": attempt_id, "grant_id": grant["grant_id"], **params,
                  **({"input_sha256": grant["input_sha256"]} if context else {})})
        return grant


class DeerFlowRunOwner(DeerFlowLease):
    run_id: UUID


class DeerFlowResume(DeerFlowRunOwner):
    checkpoint_id: UUID
    interrupt_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    reply_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    model_name: Text
    phase: Literal["check", "reserve"]
    instance_id: UUID | None = None
    container_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def require_resume_container(attempt, body):
    container = attempt.get("deerflow_container")
    if container and (container.get("state") != "RUNNING"
                      or container.get("instance_id") != str(body.instance_id)
                      or container.get("container_id") != body.container_id):
        raise HTTPException(409, "resume requires the current running container identity")
    if not container and (body.instance_id is not None or body.container_id is not None):
        raise HTTPException(409, "unexpected resume container identity")


@router.post("/attempts/{attempt_id}/deerflow-resume")
def reserve_deerflow_resume(attempt_id: str, body: DeerFlowResume):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = active_result(db, body, attempt_id)
        require_output_authority(db, attempt)
        require_resume_container(attempt, body)
        if body.model_name != attempt["model"]:
            raise HTTPException(403, "DeerFlow resume model differs from dispatch")
        params = body.model_dump(mode="json", include={"checkpoint_id", "interrupt_id", "reply_sha256", "model_name"})
        params["parent_run_id"] = str(body.run_id)
        restored = attempt.get("deerflow_checkpoint")
        if (restored and restored["state"] == "RESTORED"
                and current_deerflow_run(attempt) == restored["parent_run_id"]
                and any(params[key] != restored[key] for key in ("parent_run_id", "checkpoint_id", "interrupt_id"))):
            raise HTTPException(409, "first restored continuation must match the sealed pause")
        order = get(db, "host_work_orders", attempt_id)["order"]
        require_deerflow_tool(order)
        permission = evaluate_permission(db, PermissionInput(node_id=order["node_id"], capability="deerflow",
            action="resume", resource=f"deerflow/{order['task_id']}", environment="local", params=params),
            exact_resource=True)
        if permission["decision"] != "ALLOW":
            raise HTTPException(403, "exact approval for this checkpoint and response is required")
        key = str(uuid5(body.run_id, fingerprint(params)))
        active = current_deerflow_run(attempt)
        lineage = attempt.get("deerflow_continuations", [])
        if lineage and lineage[-1]["key"] == key and lineage[-1]["run_id"] == active:
            return {"status": "bound", "run_id": active}
        if active != str(body.run_id):
            raise HTTPException(409, "checkpoint parent differs from the active Run")
        pending = attempt.get("deerflow_resume_pending")
        reservation = {**params, "key": key, "grant_id": permission["grant_id"]}
        if pending:
            if pending != reservation:
                raise HTTPException(409, "another checkpoint response has been reserved")
            return {"status": "reserved", "key": key}
        if attempt.get("deerflow_gateway_status") != "waiting_for_input":
            raise HTTPException(409, "Run must be observed waiting for input")
        if body.phase == "check":
            return {"status": "unreserved"}
        if not attempt.get("deerflow_terminal_event_seen"):
            raise HTTPException(409, "persist the pause journal before continuing")
        db.update("attempts", attempt_id, {"deerflow_resume_pending": reservation})
        emit(db, order["project_id"], "DEERFLOW_CHECKPOINT_RESERVED", {"attempt_id": attempt_id, **reservation})
        return {"status": "reserved", "key": key}


class DeerFlowResumeBinding(DeerFlowRunOwner):
    child_run_id: UUID
    key: UUID
    instance_id: UUID | None = None
    container_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/attempts/{attempt_id}/deerflow-resume-binding")
def bind_deerflow_resume(attempt_id: str, body: DeerFlowResumeBinding):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = get(db, "attempts", attempt_id)
        parent, child, key = str(body.run_id), str(body.child_run_id), str(body.key)
        order = get(db, "host_work_orders", attempt_id)["order"]
        if (attempt.get("host_identity") != body.identity.model_dump() or order["lease_id"] != body.lease_id
                or order["fencing_token"] != body.fencing_token):
            raise HTTPException(403, "DeerFlow continuation owner mismatch")
        require_resume_container(attempt, body)
        lineage = attempt.get("deerflow_continuations", [])
        if (lineage and current_deerflow_run(attempt) == child and lineage[-1]["parent_run_id"] == parent
                and lineage[-1]["key"] == key):
            return {"status": attempt["status"], "run_id": child}
        deerflow_owner(db, attempt, body)
        pending = attempt.get("deerflow_resume_pending")
        if (not pending or pending["key"] != key or pending["parent_run_id"] != parent or child == parent
                or child == attempt["deerflow_run_id"] or any(step["run_id"] == child for step in lineage)):
            raise HTTPException(409, "resume response does not match the reserved checkpoint")
        step = {**pending, "run_id": child, "parent_event_cursor": attempt.get("deerflow_event_cursor", 0),
                "parent_gateway_status": attempt.get("deerflow_gateway_status"),
                "parent_terminal_event_seen": attempt.get("deerflow_terminal_event_seen", False)}
        db.update("attempts", attempt_id, {"deerflow_current_run_id": child, "deerflow_resume_pending": None,
                  "deerflow_continuations": [*lineage, step], "deerflow_event_cursor": 0,
                  "deerflow_terminal_event_seen": False, "deerflow_gateway_status": None})
        db.update("host_work_orders", attempt_id, {"order": {**order, "grant_refs": [*order["grant_refs"], step["grant_id"]]}})
        emit(db, order["project_id"], "DEERFLOW_CHECKPOINT_CONTINUED", {"attempt_id": attempt_id, **step})
        if attempt["status"] != "CANCELLED":
            try:
                require_output_authority(db, get(db, "attempts", attempt_id))
            except HTTPException:
                # A valid submission may race a pause, expiration or revocation. Retain the
                # observed child so cancellation reaches it, and refuse every result write.
                attempt = cancel_host_attempt(db, attempt, get(db, "tasks", order["task_id"]))
        return {"status": attempt["status"], "run_id": child}


class DeerFlowRecovery(Contract):
    identity: HostIdentity
    capability_id: Text
    idempotency_key: Text
    model_name: Text


@router.post("/tasks/{task_id}/deerflow-recovery")
def recover_deerflow_order(task_id: str, body: DeerFlowRecovery):
    """Resolve an existing claim only; a recovery request must never create a new attempt."""
    db = Store()
    with db.transaction():
        locked(db)
        identity = body.identity.model_dump()
        if registered(db, identity)["capability_id"] != body.capability_id:
            raise HTTPException(403, "capability identity mismatch")
        record = next((row for row in db.list("host_work_orders", "task_id", task_id)
                       if row["claim_key"] == body.idempotency_key and row["order"]["identity"] == identity), None)
        if record is None:
            raise HTTPException(404, "no matching host work order")
        order = record["order"]
        attempt = get(db, "attempts", record["attempt_id"])
        if (attempt.get("host_identity") != identity or attempt.get("capability_id") != body.capability_id
                or attempt["model"] != body.model_name):
            raise HTTPException(403, "DeerFlow recovery owner or model mismatch")
        if (not attempt.get("deerflow_run_id") or attempt["lease_id"] != order["lease_id"]
                or attempt["fencing_token"] != order["fencing_token"]):
            raise HTTPException(409, "no active bound DeerFlow Run for this fence")
        require_output_authority(db, attempt)
        if attempt.get("deerflow_resume_pending"):
            raise HTTPException(409, "retry the reserved checkpoint continuation")
        return {"order": order, "run_id": current_deerflow_run(attempt),
                "needs_heartbeat": attempt.get("reconciliation_status") == "PENDING"}


@router.post("/attempts/{attempt_id}/deerflow-outputs")
def deerflow_outputs(attempt_id: str, body: DeerFlowRunOwner):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = active_result(db, body, attempt_id)
        if not attempt.get("deerflow_output_files") or current_deerflow_run(attempt) != str(body.run_id):
            raise HTTPException(409, "no approved output manifest for this Run")
        prior = db.list("host_results", "dedupe_key", f"{attempt_id}:deerflow-run-{body.run_id}")
        if prior:
            return {"prior_receipt": prior[0]["response"]}
        require_output_authority(db, attempt)
        return {"files": attempt["deerflow_output_files"], "grant_id": attempt["deerflow_grant_id"],
                **({"output_policy": attempt["deerflow_output_policy"]} if attempt.get("deerflow_output_policy") else {})}


class OwnedProcessExit(Contract):
    pid: int = Field(gt=0, strict=True)
    exit_code: int = Field(strict=True)
    released_udp_port: int | None = Field(default=None, ge=1, le=65535, strict=True)


DeerFlowStatus = Literal["pending", "running", "waiting_for_input", "interrupted", "success", "error", "timeout"]


class DeerFlowCancelObservation(DeerFlowRunOwner):
    gateway_status: DeerFlowStatus
    cancel_http: Literal[202, 204] | None = None
    process_exit: OwnedProcessExit | None = None


def deerflow_owner(db, attempt, body):
    if attempt.get("provider") != "host" or attempt.get("host_identity") != body.identity.model_dump():
        raise HTTPException(403, "DeerFlow work order owner mismatch")
    # Cancellation rotates the execution fence. The original order may still report
    # its own stop evidence, but cannot submit execution results with that fence.
    source = (get(db, "host_work_orders", attempt["attempt_id"])["order"]
              if attempt["status"] == "CANCELLED" else attempt)
    if source.get("lease_id") != body.lease_id or source.get("fencing_token") != body.fencing_token:
        raise HTTPException(409, "DeerFlow work order fence mismatch")
    bound = current_deerflow_run(attempt)
    if bound and bound != str(body.run_id):
        raise HTTPException(409, "another DeerFlow Run is bound to this attempt")


@router.post("/attempts/{attempt_id}/deerflow-run")
def bind_deerflow_run(attempt_id: str, body: DeerFlowRunOwner):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = get(db, "attempts", attempt_id)
        deerflow_owner(db, attempt, body)
        if attempt["status"] != "CANCELLED":
            require_unfrozen_container(attempt)
        if not attempt.get("deerflow_run_id"):
            container = attempt.get("deerflow_container")
            declared = registered(db, body.identity.model_dump())["declaration"]
            if ("deerflow.dedicated_linux_container" in declared["tools"]
                    and not container and not attempt.get("deerflow_job")):
                raise HTTPException(409, "container registration must precede its Run")
            if container and container["state"] != "RUNNING":
                raise HTTPException(409, "owned running container must precede its Run")
            if container and attempt["status"] != "CANCELLED":
                try:
                    require_output_authority(db, attempt)
                except HTTPException:
                    # Retain an already-started Run for cancellation after a deadline or revocation race.
                    attempt = cancel_host_attempt(db, attempt, get(db, "tasks", attempt["task_id"]))
            db.update("attempts", attempt_id, {"deerflow_run_id": str(body.run_id)})
        return {"attempt_id": attempt_id, "run_id": str(body.run_id), "status": attempt["status"],
                "deerflow_event_cursor": attempt.get("deerflow_event_cursor", 0),
                "deerflow_gateway_status": attempt.get("deerflow_gateway_status"),
                "deerflow_terminal_event_seen": attempt.get("deerflow_terminal_event_seen", False)}


class DeerFlowEventPage(DeerFlowRunOwner):
    after_seq: int = Field(ge=0, strict=True)
    events: list[DeerFlowEvent] = Field(max_length=EVENT_PAGE_SIZE)
    gateway_status: DeerFlowStatus | None = None


@router.post("/attempts/{attempt_id}/deerflow-events")
def observe_deerflow_events(attempt_id: str, body: DeerFlowEventPage):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = get(db, "attempts", attempt_id)
        deerflow_owner(db, attempt, body)
        if attempt["status"] != "CANCELLED":
            require_unfrozen_container(attempt)
        if current_deerflow_run(attempt) != str(body.run_id):
            raise HTTPException(409, "bind the owned Run before observing its journal")
        cursor = attempt.get("deerflow_event_cursor", 0)
        terminal_seen = attempt.get("deerflow_terminal_event_seen", False)
        if body.after_seq < cursor:
            return {"cursor": cursor, "accepted": False, "terminal_seen": terminal_seen}
        if body.after_seq > cursor:
            raise HTTPException(409, "Run event cursor exceeds the stored cursor")
        task = get(db, "tasks", attempt["task_id"])
        changes = {}
        status = body.gateway_status
        previous = attempt.get("deerflow_gateway_status")
        terminal = ("error", "interrupted", "success", "timeout")
        if previous in terminal and status in terminal and status != previous:
            raise HTTPException(409, "conflicting terminal Run status")
        if status and status != previous and previous not in terminal and (status != "pending" or previous is None):
            changes["deerflow_gateway_status"] = status
            emit(db, task["project_id"], "DEERFLOW_RUN_STATE",
                 {"attempt_id": attempt_id, "run_id": str(body.run_id), "status": status})
        for event in body.events:
            if event.seq <= cursor:
                raise HTTPException(422, "Run event sequence must strictly increase")
            cursor = event.seq
            if event.event_type == "run.terminal":
                terminal_seen = True
                changes["deerflow_terminal_event_seen"] = True
            event_id = str(uuid5(body.run_id, f"deerflow-event:{attempt_id}:{cursor}"))
            db.event(task["project_id"], "DEERFLOW_RUN_EVENT", {"attempt_id": attempt_id,
                     "run_id": str(body.run_id), **event.model_dump(mode="json")}, event_id)
        if body.events:
            changes["deerflow_event_cursor"] = cursor
        if changes:
            db.update("attempts", attempt_id, changes)
        return {"cursor": cursor, "accepted": True, "terminal_seen": terminal_seen}


@router.post("/attempts/{attempt_id}/deerflow-stop-observation")
def record_deerflow_stop(attempt_id: str, body: DeerFlowCancelObservation):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = get(db, "attempts", attempt_id)
        deerflow_owner(db, attempt, body)
        if attempt["status"] != "CANCELLED" or current_deerflow_run(attempt) != str(body.run_id):
            raise HTTPException(409, "only a cancelled bound Run can record a stop observation")
        previous = attempt.get("deerflow_cancellation", {})
        receipt = {**previous, "run_id": str(body.run_id)}
        terminal = ("interrupted", "success", "error", "timeout")
        prior = previous.get("gateway_status")
        if prior in terminal and body.gateway_status in terminal and prior != body.gateway_status:
            raise HTTPException(409, "conflicting terminal gateway state")
        if prior not in terminal:
            receipt["gateway_status"] = body.gateway_status
        if body.cancel_http and previous.get("cancel_http") != 204:
            receipt["cancel_http"] = body.cancel_http
        if body.process_exit:
            if body.gateway_status not in terminal:
                raise HTTPException(409, "observe a terminal Run before recording an exited process")
            observation = body.process_exit.model_dump(exclude_none=True)
            proof = {"scope": "one_worker_observed_process", "observation": observation,
                     "sha256": fingerprint({"attempt_id": attempt_id, "run_id": str(body.run_id), **observation})}
            old_exit = previous.get("process_exit")
            if old_exit and {k: old_exit.get(k) for k in proof} != proof:
                raise HTTPException(409, "conflicting process exit observation")
            receipt["process_exit"] = {**proof, "assurance": "host_reported"}
        if receipt != previous:
            db.update("attempts", attempt_id, {"deerflow_cancellation": receipt})
            task = get(db, "tasks", attempt["task_id"])
            emit(db, task["project_id"], "DEERFLOW_STOP_OBSERVED", {"attempt_id": attempt_id, **receipt})
        return receipt


def cancel_host_attempt(db, attempt, task):
    if task["status"] == "DONE":
        raise HTTPException(409, "accepted task is terminal")
    if attempt["status"] == "CANCELLED":
        return attempt
    attempt_id = attempt["attempt_id"]
    if not task["attempt_ids"] or attempt_id != task["attempt_ids"][-1]:
        raise HTTPException(409, "a superseded attempt cannot cancel the current work order")
    work = get(db, "host_work_orders", attempt_id)
    stop = {"cleanup_status": "UNAVAILABLE"}
    if work["order"]["task_input"].get("native_booking"):
        runs = work.get("native_runs", [])
        if not runs and not work.get("native_active"):
            stop["native_stop"] = "NOT_STARTED"
        elif runs and work.get("native_active") is False:
            cleanup = runs[-1].get("cleanup", {})
            if (cleanup.get("status") == "CLEANED" and cleanup.get("active") == 0
                    and cleanup.get("scratch_removed") is True):
                stop.update(cleanup_status="CLEANED", native_stop="ALREADY_EXITED")
    result = db.update("attempts", attempt_id, {"status": "CANCELLED", "fencing_token": new_id(),
        "lease_expires_at": None, **stop, "reconciliation_status": "PENDING"})
    db.update("tasks", task["task_id"], {"status": "CANCELLED"})
    emit(db, task["project_id"], "HOST_CANCEL_REQUESTED", {"attempt_id": attempt_id,
        "host_stop": "must be observed separately; Kernel rejects late writes"})
    return result


@router.post("/attempts/{attempt_id}/cancel")
def cancel(attempt_id: str, body: dict):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = get(db, "attempts", attempt_id)
        if attempt.get("provider") != "host":
            raise HTTPException(409, "not a host attempt")
        if "run_id" in body:
            try:
                request = DeerFlowRunOwner.model_validate(body)
            except ValueError:
                raise HTTPException(422, "invalid DeerFlow cancellation request")
            deerflow_owner(db, attempt, request)
            if attempt["status"] not in ("RUNNING", "CANCELLED"):
                raise HTTPException(409, "expected an active or cancelled work order")
        return cancel_host_attempt(db, attempt, get(db, "tasks", attempt["task_id"]))
