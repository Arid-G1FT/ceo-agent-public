"""Ordinary local L1 native activation. No private host admission or new runtime."""
import sys
from pathlib import Path
from typing import Literal
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field, UUID4
from packages.contracts.schemas import new_id
from packages.contracts.v2 import Contract, HostIdentity, Text
from services.control_plane import governance, handoff_scope, start_conditions
from services.control_plane.host_common import emit, fingerprint, get, locked, registered, reject_secret
from services.control_plane.store import Store
from services.coordinator.core import require_local


class ReworkInput(Contract):
    task_id: Text
    attempt_id: Text
    review_id: Text
    qa_attempt_id: Text
    qa_review_id: Text


class NativeRoute(Contract):
    provider: Text
    model: Text
    reasoning_effort: Text | None = None


class DispatchInput(Contract):
    identity: HostIdentity
    request_key: Text
    native_workspace: Text | None = None
    require_preflight: Literal[True] | None = None
    native_route: NativeRoute | None = None
    reconcile_dispatch_id: Text | None = None
    retry_task_id: Text | None = None
    retry_attempt_id: Text | None = None
    recover_reviewer_dispatch_id: Text | None = None
    recover_reviewer_child_id: Text | None = None
    recover_reviewer_attempt_id: Text | None = None
    rework: ReworkInput | None = None
    recheck: start_conditions.Recheck | None = None


class ReservationInput(Contract):
    identity: HostIdentity
    dispatch_id: Text
    child_id: Text


class NotStartedInput(ReservationInput):
    request_key: Text


class ModelSend(Contract):
    operation: Literal["begin", "finish"]
    generation: int = Field(strict=True, gt=0, le=2**53 - 1)
    send_id: UUID4
    host_pid: int = Field(strict=True, gt=0, le=2**32 - 1)
    host_started: int | None = Field(default=None, strict=True, gt=0)


class ActivationInput(ReservationInput):
    message_id: Text
    send: ModelSend | None = None


class FileCheckInput(Contract):
    identity: HostIdentity
    dispatch_id: Text
    native_workspace: Text
    path: Text
    operation: Literal["read", "write"]
    attempt_id: Text | None = None
    lease_id: Text | None = None
    fencing_token: Text | None = None


def need(condition, detail, status=409):
    if not condition:
        raise HTTPException(status, detail)


def root_capability(db, cap_id):
    cap = get(db, "host_capabilities", cap_id)["declaration"]
    ident = cap["identity"]
    need(ident["harness"] == "dsh" and ident["agent_id"] == ident["provider_session_id"]
         and cap["subagents"] == "SUPPORTED", "expected declared native DSH root", 403)
    return cap


def _plan_key(pid):
    return "ordinary-dsh-dispatch:" + pid


def _scope(db, pid):
    project = get(db, "projects", pid)
    nodes = sorted(db.list("responsibility_nodes", "project_id", pid), key=lambda n: n["node_id"])
    ids = {n["node_id"] for n in nodes}
    contracts = sorted((c for c in db.list("responsibility_contracts") if c["node_id"] in ids), key=lambda c:c["contract_id"])
    tasks = sorted(db.list("tasks", "project_id", pid), key=lambda t:t["task_id"])
    static_tasks = [{k:v for k,v in t.items() if k not in {"status","attempt_ids","updated_at","version","recovery_key"}} for t in tasks]
    stamp = fingerprint([project["goal"], project["constraints"], project["expected_deliverables"],
                         (project.get("metadata",{}).get("kickoff_report") or {}).get("revision"), nodes, contracts, static_tasks])
    return stamp, nodes, contracts, tasks


def _worker_spec(task, node, root_id):
    if (node["status"] != "ACTIVE" or node["node_id"] == root_id
            or node["runtime_profile"] not in ("workflow_worker", "explore_worker", "project_manager", "router")):
        return None
    spec = governance.Charter.model_validate(task.get("charter_spec") or {})
    if (spec.harness not in (None, "dsh") or spec.require or spec.require_native_receipt or spec.network != "deny"
            or task.get("routing_policy") or task.get("deerflow_context") or task.get("deerflow_output_files")):
        return None
    return spec


def _reviewer(node, by_node, reviewer_id=None):
    ancestor = node["parent_node_id"]
    while ancestor is not None:
        reviewers = [n for n in by_node.values() if n["parent_node_id"] == ancestor and n["status"] == "ACTIVE"
                     and n["runtime_profile"] == "independent_reviewer" and n["node_id"] != node["node_id"]]
        if reviewers:
            if reviewer_id is not None:
                selected = next((n for n in reviewers if n["node_id"] == reviewer_id), None)
                need(selected is not None, "selected reviewer outside nearest eligible team", 422)
                return selected
            need(len(reviewers) == 1, "ambiguous independent reviewer; no automatic creation")
            return reviewers[0]
        ancestor = by_node[ancestor]["parent_node_id"]
    return None


def _activation_tools(phase, contract, spec, cap, workspace):
    permissions = set(contract["permissions"])
    available = set(cap["tools"])
    if phase == "reviewer":
        need(permissions <= {"text", "read", "review", "files"}, "reviewer must be read-only", 403)
        tools = {"text"}
        if spec.read and {"files", "read"} & permissions and "files" in available:
            tools.add("files")
    else:
        tools = set(spec.tools if spec.tools is not None else permissions) & permissions & {"text", "files"}
    need("text" in available, "native root needs text in its declared tools", 403)
    need("text" in permissions and "text" in tools,
         f"native {phase} needs text in role permissions and any explicit tool list", 403)
    need(tools <= available, "native root does not declare files required by this role", 403)
    need(not (spec.read or spec.write) or workspace is not None,
         "file scope requires an operator-bound dispatch_workspace", 403)
    return sorted(tools)


def bind_plan(db, pid, cap_id, workspace):
    # Existing local kickoff operator selects the observed root once. Not an authenticated owner digest.
    need(db.backend=="sqlite","ordinary native dispatch requires the local Kernel",403)
    require_local(db,pid)
    cap = root_capability(db, cap_id)
    if workspace is not None:
        path=Path(workspace)
        need(path.is_absolute() and not path.drive.startswith("\\\\") and path.is_dir() and str(path.resolve(strict=True))==workspace,
             "select the original absolute native project workspace",403)
    stamp, nodes, contracts, tasks = _scope(db,pid)
    roots = [n for n in nodes if n["parent_node_id"] is None]
    need(len(roots) == 1 and roots[0]["runtime_profile"] in ("router", "project_manager"), "one logical coordinating root required")
    # A bound project requires a native seat for every claim. Reject an impossible
    # graph inside the planning transaction, before the kickoff becomes visible.
    by_node = {n["node_id"]: n for n in nodes}
    rights = {c["node_id"]: c for c in contracts}
    for task in tasks:
        node = by_node[task["node_id"]]
        spec = _worker_spec(task, node, roots[0]["node_id"])
        need(spec is not None, "ordinary DSH tasks need an eligible non-root worker and a local charter", 422)
        tools = _activation_tools("worker", rights[node["node_id"]], spec, cap, workspace)
        need(not (spec.read or spec.write) or "files" in tools, "worker file paths require files in effective tools", 403)
        reviewer = _reviewer(node, by_node, task.get("reviewer_node_id"))
        need(reviewer is not None, "add one independent_reviewer under the worker's parent or an ancestor", 422)
        _activation_tools("reviewer", rights[reviewer["node_id"]], spec, cap, workspace)
    row = {"setting_id":_plan_key(pid), "root_capability_id":cap_id, "root_node_id":roots[0]["node_id"], "scope_ref":stamp,"workspace":workspace}
    db.insert("settings",row)
    emit(db,pid,"HOST_NATIVE_DISPATCH_BOUND",row)


def _bound(db, pid):
    rows = db.list("settings", "setting_id", _plan_key(pid))
    return rows[0] if rows else None


def _current(db, pid, bound, *, allow_completed=False, recording_start=False):
    require_local(db,pid)
    statuses = ("ACTIVE", "COMPLETED") if allow_completed else ("ACTIVE",)
    if recording_start:
        statuses += ("PAUSED",)
    need(get(db, "projects", pid)["status"] in statuses and
         (recording_start or not any(not s["enabled"] for s in db.list("settings", "setting_id", "execution"))),
         "project or execution inactive")
    stamp, nodes, contracts, tasks = _scope(db,pid)
    need(stamp == bound["scope_ref"], "dispatch scope changed; no automatic creation", 403)
    return nodes, contracts, tasks


def _root(db,pid,identity):
    bound = _bound(db,pid)
    need(bound is not None, "native dispatch was not bound at ordinary kickoff", 403)
    cap = root_capability(db,bound["root_capability_id"])
    need(cap["identity"] == identity.model_dump(), "not the bound native root", 403)
    return bound, cap


def _slots(db,pid):
    return db.list("settings", "native_dispatch_project", pid)


def _select(db,pid,bound,current,retry_task_id=None,retry_attempt_id=None,recover=None,*,resuming=None,recheck=None):
    nodes, contracts, tasks = current
    by_node = {n["node_id"]:n for n in nodes}
    by_task = {t["task_id"]:t for t in tasks}
    rights = {n["node_id"]:[c for c in contracts if c["node_id"]==n["node_id"]][-1] for n in nodes}
    existing = {(s["phase"],s["task_id"],s["attempt_id"]) for s in _slots(db,pid)
                if start_conditions.occupies_seat(s, recheck) and s["dispatch_id"]!=resuming
                and (recover is None or s["dispatch_id"]!=recover["dispatch_id"])}
    for task in tasks:
        if (retry_task_id is not None and task["task_id"] != retry_task_id or
                recover is not None and task["task_id"] != recover["task_id"]):
            continue
        node = by_node[task["node_id"]]
        spec = _worker_spec(task, node, bound["root_node_id"])
        if spec is None:
            continue
        upstream_ready = all(by_task[d]["status"] == "DONE" for d in task["dependencies"])
        opening = retry_task_id is not None or task["status"] == "READY"
        if opening and task.get("start_conditions") and (not upstream_ready or start_conditions.binding(db, task, by_task) is None):
            continue
        if retry_task_id is not None:
            if (task["status"] not in ("READY","UNVERIFIED") or not task["attempt_ids"] or
                    task["attempt_ids"][-1] != retry_attempt_id or task.get("recovery_key") or not upstream_ready or
                    ("worker",task["task_id"],retry_attempt_id) in existing):
                continue
            attempts = [get(db,"attempts",aid) for aid in task["attempt_ids"]]
            if any(a["status"] in ("RUNNING","SUSPENDED") or (a["status"]=="SUBMITTED" and not a.get("review_id")) for a in attempts):
                continue
            return task,node,rights[node["node_id"]],"worker",attempts[-1],spec
        if (recover is None and task["status"] == "READY" and not task["attempt_ids"] and upstream_ready and
                ("worker",task["task_id"],None) not in existing):
            return task,node,rights[node["node_id"]],"worker",None,spec
        if task["status"] != "UNVERIFIED" or not task["attempt_ids"]:
            continue
        attempt = get(db,"attempts",task["attempt_ids"][-1])
        if (attempt["status"] != "SUBMITTED" or attempt.get("review_id") or
                recover is not None and (attempt["attempt_id"]!=recover["attempt_id"] or db.list("reviews","attempt_id",attempt["attempt_id"])) or
                ("reviewer",task["task_id"],attempt["attempt_id"]) in existing):
            continue
        reviewer = _reviewer(node, by_node, task.get("reviewer_node_id"))
        if reviewer is not None:
            return task,reviewer,rights[reviewer["node_id"]],"reviewer",attempt,spec
    return None


def _retained_review(db, task, attempt, rid, expected):
    review=get(db,"reviews",rid)
    receipt=get(db,"host_reviews",rid)
    need(attempt.get("review_id")==rid and review["attempt_id"]==attempt["attempt_id"] and
         review["reviewer_type"]=="HOST_INDEPENDENT" and review["conclusion"]==expected and receipt["response"]==review
         and set(review["evidence_refs"])==set(attempt["evidence_ids"]),"rework review is not the retained independent decision")
    governance.check_proof(db,get(db,"host_work_orders",attempt["attempt_id"])["order"])
    # Reuse the original review's complete evidence and original-byte checks.
    evidence=[get(db,"evidence",eid) for eid in review["evidence_refs"]]
    need({e["artifact_id"] for e in evidence}==set(attempt["artifact_ids"]) and
         all(e["task_id"]==task["task_id"] and e["attempt_id"]==attempt["attempt_id"] for e in evidence) and
         receipt["evidence_stamps"]=={e["evidence_id"]:fingerprint(e) for e in evidence},"rework evidence changed")
    for aid in attempt["artifact_ids"]:
        artifact=get(db,"artifacts",aid)
        need(receipt["artifact_stamps"].get(aid)==governance.artifact_stamp(artifact),"rework artifact changed")
        governance.host_artifact_bytes(artifact,attempt,task,max_bytes=800_000)
    return review


def _rework(db, pid, tasks, body, *, reservation=None, feedback_for=None):
    """Only a failed, settled leaf review may reopen its sole-consumer predecessor."""
    target=get(db,"tasks",body.task_id)
    qa_attempt=get(db,"attempts",body.qa_attempt_id)
    qa=get(db,"tasks",qa_attempt["task_id"])
    prior=get(db,"attempts",body.attempt_id)
    slots = _slots(db, pid)
    interrupted = reservation or start_conditions.resumable_order(target, slots)
    preserved = (interrupted or {}).get("rework")
    if reservation:
        need(target["status"] == "UNVERIFIED" and reservation["task_id"] == body.task_id
             and reservation["attempt_id"] == body.attempt_id, "stale rework reservation")
        slots = [s for s in slots if s["dispatch_id"] != reservation["dispatch_id"]]
    # A retry of a claimed rework can read the old findings. Its predecessor
    # is the interrupted worker, not the earlier accepted version QA consumed.
    latest_attempt = body.attempt_id
    if feedback_for:
        need(preserved and feedback_for["task_id"] == body.task_id, "different QA feedback recipient")
        latest_attempt = feedback_for["attempt_id"]
        slots = [s for s in slots if s["dispatch_id"] != feedback_for["dispatch_id"]]
    need(target["project_id"]==qa["project_id"]==pid and target["task_id"]!=qa["task_id"] and
         prior["task_id"]==target["task_id"] and target["attempt_ids"][-1:]==[latest_attempt] and
         qa["attempt_ids"][-1:]==[body.qa_attempt_id] and (target["status"]=="DONE" or preserved)
         and qa["status"]=="UNVERIFIED"
         and prior["status"]==qa_attempt["status"]=="SUBMITTED" and not target.get("recovery_key") and not qa.get("recovery_key"),
         "rework requires the current accepted prerequisite and failed leaf",409)
    need([t["task_id"] for t in tasks if target["task_id"] in t["dependencies"]]==[qa["task_id"]] and
         not any(qa["task_id"] in t["dependencies"] for t in tasks),"rework would affect another consumer")
    for task in (target,qa):
        attempts=[get(db,"attempts",aid) for aid in task["attempt_ids"]]
        need(not any(a["status"] in ("RUNNING","SUSPENDED") or a["status"]=="SUBMITTED" and not a.get("review_id") for a in attempts),
             "rework has unsettled attempts")
        latest=task["attempt_ids"][-1]
        need(not any(s["task_id"]==task["task_id"] and s["status"] in ("RESERVED","STARTED") and
                     (s["status"]=="RESERVED" or s["phase"]=="worker" and s["attempt_id"]==latest) for s in slots),
             "rework has pending native activation")
    for attempt,rid,task,expected in ((prior,body.review_id,target,"PASSED"),(qa_attempt,body.qa_review_id,qa,"UNVERIFIED")):
        review = _retained_review(db, task, attempt, rid, expected)
    # Do not silently revoke or overwrite an existing owner release decision or delivery.
    decisions=db.list("decisions","project_id",pid)
    for aid in prior["artifact_ids"]:
        item=get(db,"artifacts",aid)
        action=governance.release_action(item)
        need(not db.list("settings","setting_id","isolated-release:"+aid) and
             not any(d["status"] in ("PENDING","APPROVED") and
                     (d.get("requested_action")==action or d.get("approved_action")==action) for d in decisions),
             "reconcile existing release decision or delivery before rework")
    qa_work=get(db,"host_work_orders",body.qa_attempt_id)
    if qa.get("reviewed_inputs"):
        # The consumer is only allowed the selected original, never its siblings.
        need(target["task_id"] in qa["reviewed_inputs"], "rework target is not a selected prerequisite")
        resumed = (target["task_id"], body.attempt_id) if preserved else None
        reviewed_text(db, qa, qa_work, resumed=resumed)
        need(any(item["artifact_id"] in prior["artifact_ids"] and item["attempt_id"] == body.attempt_id
                 and item["review_id"] == body.review_id for item in qa_work.get("inputs", [])),
             "failed leaf did not consume this accepted version")
    else:
        upstream={a["artifact_id"]:a for a in qa_work["order"]["upstream_artifacts"]}
        for aid in prior["artifact_ids"]:
            a=get(db,"artifacts",aid)
            need(upstream.get(aid)=={k:a[k] for k in ("artifact_id","version","sha256","name")},
                 "failed leaf did not test the current accepted prerequisite")
    need(any(f.get("severity") in ("high","blocker","critical","major") for f in review["findings"]),
         "leaf has no material defect finding")
    facts={**body.model_dump(),"qa_task_id":qa["task_id"],"findings":review["findings"],"evidence_refs":review["evidence_refs"]}
    reject_secret(facts)
    need(not preserved or preserved == facts, "interrupted QA requires the same review and findings")
    return target,facts


def retry_feedback(db, task, seat):
    """Only walk the failed attempts since this task's last accepted version."""
    if not seat or not seat.get("attempt_id") or seat.get("rework"):
        return {}
    pid, tid = task["project_id"], task["task_id"]
    history, feedback = task["attempt_ids"], {}
    for index in reversed(range(len(history))):
        attempt = get(db, "attempts", history[index])
        need(attempt["task_id"] == tid, "retry attempt belongs to another task")
        if attempt["status"] == "SUBMITTED" and attempt.get("review_id"):
            rid = attempt["review_id"]
            if get(db, "reviews", rid)["conclusion"] == "PASSED":
                break
            if "prior_review" not in feedback:
                review = _retained_review(db, task, attempt, rid, "UNVERIFIED")
                feedback["prior_review"] = {k: review[k] for k in
                    ("review_id", "conclusion", "findings", "unverified", "evidence_refs") if k in review}
        elif attempt["status"] not in ("BLOCKED", "FAILED"):
            break
        work = get(db, "host_work_orders", history[index])
        old = get(db, "settings", "ordinary-dsh-activation:" + work["claim_key"])
        if "rework" not in old:
            continue
        # Only the original worker's claim may carry QA feedback across a retry.
        # Never copy the old rework grant onto the new reservation.
        need(index and isinstance(old["rework"], dict) and old["status"] == "STARTED" and old["phase"] == "worker"
             and old["native_dispatch_project"] == pid and old["task_id"] == old["rework"].get("task_id") == tid
             and old["attempt_id"] == history[index - 1] and old["child_id"] == attempt["session_id"]
             and old["scope_ref"] == seat["scope_ref"] and old["contract_id"] == seat["contract_id"],
             "QA feedback does not belong to this retry")
        body = ReworkInput(**{k: old["rework"][k] for k in ReworkInput.model_fields})
        _, feedback["prior_qa_review"] = _rework(db, pid, db.list("tasks", "project_id", pid), body,
                                                 reservation=old, feedback_for=seat)
        break
    return feedback


def current_rework(db, pid, row, *, tasks=None):
    """Check the retained QA basis for rework or retry feedback without changing the seat."""
    if "rework" not in row and "retry_feedback_ref" not in row:
        return True
    if row["status"] == "STARTED" and any(
            work["claim_key"] == row["dispatch_id"]
            for work in db.list("host_work_orders", "task_id", row["task_id"])):
        return True
    try:
        if "retry_feedback_ref" in row:
            task = get(db, "tasks", row["task_id"])
            return fingerprint(retry_feedback(db, task, row)) == row["retry_feedback_ref"]
        request = ReworkInput(**{k: row["rework"][k] for k in ReworkInput.model_fields})
        if tasks is None:
            tasks = db.list("tasks", "project_id", pid)
        _rework(db, pid, tasks, request, reservation=row)
        return True
    except (HTTPException, KeyError, TypeError, ValueError, OSError):
        return False


MAX_REVIEW_BYTES = 64_000


def reviewed_text(db, task, work, remaining=MAX_REVIEW_BYTES, *, resumed=None):
    """Use only versions pinned by this worker. Do not project other messages or sibling files."""
    expected = task["reviewed_inputs"]
    pending = set(expected)
    reads = {item["artifact_id"]: item for item in work.get("inputs", [])}
    verified = []
    for ref in work["order"]["upstream_artifacts"]:
        aid = ref["artifact_id"]
        receipt = reads.get(aid)
        need(receipt and all(receipt.get(k) == v for k, v in ref.items()),
             "consume each required reviewed input before submitting")
        source, item, data = governance.reviewed(db, aid, task["project_id"], max_bytes=remaining)
        sid = source["task_id"]
        current = source["status"] == "DONE" and source["attempt_ids"][-1:] == [item["attempt_id"]]
        need(sid in pending and handoff_scope.permits(source, item["name"], task["task_id"])
             and item["name"] == expected[sid] and item["attempt_id"] == receipt.get("attempt_id")
             and (current or resumed == (sid, item["attempt_id"])
                  or start_conditions.pinned_before_recheck(db, source, item, work))
             and all(item[k] == v for k, v in ref.items())
             and get(db, "attempts", item["attempt_id"])["review_id"] == receipt.get("review_id"),
             "reviewed input no longer matches this order")
        pending.remove(sid)
        remaining -= len(data)
        verified.append({**ref, "review_id": receipt["review_id"], "content": data.decode("utf-8")})
    need(not pending, "missing required reviewed input")
    return verified


def check_downstream_room(db, task, sizes):
    """Account for pending submissions under the same result transaction, without sharing their contents."""
    tasks = {t["task_id"]: t for t in db.list("tasks", "project_id", task["project_id"])}
    origin = task["task_id"]
    for consumer in tasks.values():
        selected = consumer.get("reviewed_inputs") or {}
        if consumer["status"] == "CANCELLED" or origin not in selected:
            continue
        # A legal submission needs at least one byte per required output, or one nonempty result.
        needed = max(1, len(consumer.get("handoff_names", []))) + sizes[selected[origin]]
        for key, name in selected.items():
            if key == origin:
                continue
            peer = tasks[key]
            attempts = peer["attempt_ids"]
            attempt = get(db, "attempts", attempts[-1]) if attempts else None
            if (attempt and attempt["status"] == "SUBMITTED"
                    and (not attempt.get("review_id") or peer["status"] == "DONE")):
                other = get(db, "host_work_orders", attempt["attempt_id"]).get("handoff_sizes", {})
                need(name in other, "missing submitted handoff size")
                needed += other[name]
            else:
                needed += 1
        need(needed <= MAX_REVIEW_BYTES, "shorten the original to leave downstream review space", 422)


def requires_text_review(db, task):
    return bool(task.get("reviewed_inputs") or task.get("handoff_names") or task.get("start_conditions")
            or any(task["task_id"] in target.get("start_conditions", {})
                   for target in db.list("tasks", "project_id", task["project_id"])))


def check_text_handoff(db, task, work, artifacts):
    # An ordinary dependency can have an exclusive recipient without requiring a named input.
    if exclusive := task.get("exclusive_outputs"):
        seen = set()
        for index, item in enumerate(artifacts):
            if exclusive.get(item.name) is not None:
                need(item.name not in seen,
                     f"duplicate exclusive handoff at artifact_index {index}. Submit only one original under this name", 422)
                seen.add(item.name)
    if not requires_text_review(db, task):
        return
    sizes = {}
    for name in task.get("handoff_names", []):
        matches = [a for a in artifacts if a.name == name]
        need(len(matches) == 1 and matches[0].content_type in ("text/plain", "text/markdown"),
             "submit one text original under each agreed handoff name", 422)
        sizes[name] = len(matches[0].content.encode("utf-8"))
    remaining = MAX_REVIEW_BYTES - sum(len(a.content.encode("utf-8")) for a in artifacts)
    need(remaining >= 0, "text handoff exceeds review size", 422)
    if task.get("reviewed_inputs"):
        reviewed_text(db, task, work, remaining)
    if sizes:
        check_downstream_room(db, task, sizes)
        db.update("host_work_orders", work["order"]["attempt_id"], {"handoff_sizes": sizes})


def _follow_up(db, pid):
    """Only the bound project root receives this reminder, not the child prompt."""
    reminders = []
    for thread in db.list("collaborations", "project_id", pid):
        if thread["status"] != "UNANSWERED":
            continue
        sender, receiver = thread["participant_task_ids"]
        reminders.append({"status": "UNANSWERED", "collaboration_id": thread["collaboration_id"],
                          "from_task": get(db, "tasks", sender)["title"],
                          "to_task": get(db, "tasks", receiver)["title"]})
    return {"follow_up": reminders} if reminders else {}


def dispatch_next(pid,body):
    db=Store()
    reject_secret(body.model_dump())
    with db.transaction():
        locked(db)
        bound,cap=_root(db,pid,body.identity)
        current=_current(db,pid,bound)
        if bound["workspace"] is not None:
            path=Path(bound["workspace"])
            need(path.is_dir() and str(path.resolve(strict=True))==bound["workspace"]==body.native_workspace,
                 "native root workspace differs from operator-bound path",403)
        if any(s["request_key"]==body.request_key for s in _slots(db,pid)):
            return {"dispatch":False,"status":"ALREADY_RESERVED"}
        if body.reconcile_dispatch_id is not None:
            need(body.require_preflight and not any((body.retry_task_id, body.retry_attempt_id, body.recheck,
                 body.rework, body.recover_reviewer_dispatch_id, body.recover_reviewer_attempt_id,
                 body.recover_reviewer_child_id)), "reconcile only one preflight", 400)
            row = get(db, "settings", "ordinary-dsh-activation:" + body.reconcile_dispatch_id)
            need((row["native_dispatch_project"], row["scope_ref"], row["dispatch_id"]) ==
                 (pid, bound["scope_ref"], body.reconcile_dispatch_id), "different dispatch binding", 403)
            # Only the new protocol requires a committed READY before a child can be started.
            # This transaction races against that grant. Caller input is never proof of non-start.
            need(row.get("preflight_required") is True
                 and (row.get("start_checked") is False or row.get("stopped_before_start") is True)
                 and not any(w["claim_key"] == row["dispatch_id"]
                             for w in db.list("host_work_orders", "task_id", row["task_id"])),
                 "cannot establish non-start for this reservation")
            return {"dispatch": False, "retry": False, **_record_not_started(db, pid, row)}
        need((body.retry_task_id is None)==(body.retry_attempt_id is None),"retry requires exact task and latest ended attempt",400)
        recovery=(body.recover_reviewer_dispatch_id,body.recover_reviewer_child_id,body.recover_reviewer_attempt_id)
        need(not any(recovery) or all(recovery) and body.retry_task_id is None,
             "review recovery requires the exact prior activation, child and attempt, never a worker retry",400)
        recover=None
        if all(recovery):
            recover=get(db,"settings","ordinary-dsh-activation:"+recovery[0])
            need((recover.get("native_dispatch_project"),recover.get("scope_ref"),recover.get("phase"),
                  recover.get("child_id"),recover.get("attempt_id"))==(pid,bound["scope_ref"],"reviewer",recovery[1],recovery[2]),
                 "review recovery does not match original activation",403)
            if recover["status"]=="SUPERSEDED":
                return {"dispatch":False,"status":"ALREADY_RESERVED"}
            need(recover["status"]=="STARTED","review recovery requires an observed prior reviewer")
            _require_idle_send(db, recover)
        rework=None
        retry_task, retry_attempt=body.retry_task_id,body.retry_attempt_id
        if retry_task:
            retry_target = next((t for t in current[2] if t["task_id"] == retry_task), None)
            need(not retry_target or not start_conditions.interrupted_order(retry_target, _slots(db, pid)),
                 "resume the interrupted inspection or QA rework explicitly")
        if body.recheck is not None:
            need(retry_task is None and recover is None and body.rework is None,
                 "recheck is independent of retry, recovery and QA rework", 400)
            target = start_conditions.reopen(db, pid, current[2], _slots(db, pid), body.recheck)
            interrupted = start_conditions.resumable_order(target, _slots(db, pid))
            if interrupted and interrupted.get("rework"):
                request = ReworkInput(**{k: interrupted["rework"][k] for k in ReworkInput.model_fields})
                _, rework = _rework(db, pid, current[2], request)
            retry_task, retry_attempt = target["task_id"], target["attempt_ids"][-1]
            current = (*current[:2], [target if t["task_id"] == retry_task else t for t in current[2]])
        if body.rework is not None:
            need(retry_task is None and recover is None,"rework cannot combine with retry or reviewer recovery",400)
            target,rework=_rework(db,pid,current[2],body.rework)
            retry_task,retry_attempt=target["task_id"],body.rework.attempt_id
            current=(*current[:2],[{**t,"status":"UNVERIFIED"} if t["task_id"]==retry_task else t for t in current[2]])
        stopped = None
        selected = None
        if not retry_task and not recover:
            for slot in _slots(db, pid):
                if (slot["status"] != "RESERVED" or not slot.get("stopped_before_start")
                        or slot["scope_ref"] != bound["scope_ref"]):
                    continue
                if slot["phase"] == "worker" and slot.get("attempt_id"):
                    if not current_rework(db, pid, slot, tasks=current[2]):
                        continue
                    # A prerequisite can be under review again. Keep the retry parked until eligible.
                    selected = _select(db, pid, bound, current, slot["task_id"], slot["attempt_id"],
                                       resuming=slot["dispatch_id"], recheck=slot.get("recheck"))
                    if selected is None:
                        continue
                    stopped = slot
                db.update("settings", slot["setting_id"], {"status": "SUPERSEDED"})
                if stopped:
                    break
        if selected is None:
            recheck = body.recheck.model_dump(exclude={"content"}) if body.recheck else None
            selected = _select(db, pid, bound, current, retry_task, retry_attempt, recover, recheck=recheck)
        if not selected:
            need(body.recheck is None, "superseded or ineligible inspection")
            if recover is None:
                waiting = start_conditions.waiting(db, current, _reviewer, retry_task)
                if waiting:
                    return {"dispatch": False, "status": "WAITING_FOR_EVIDENCE", "waiting": waiting,
                            **_follow_up(db, pid)}
            return {"dispatch": False, "status": "NO_ELIGIBLE_ACTIVATION", **_follow_up(db, pid)}
        task,node,contract,phase,attempt,spec=selected
        tools = _activation_tools(phase, contract, spec, cap, bound["workspace"])
        if recover is not None:
            need(phase=="reviewer" and (node["node_id"],contract["contract_id"],tools)==
                 (recover["node_id"],recover["contract_id"],recover["tools"]), "review recovery role differs from original",403)
            governance.check_proof(db,get(db,"host_work_orders",attempt["attempt_id"])["order"])
        review=None
        if phase=="reviewer":
            from services.control_plane.exchange import reference
            artifacts=[]; remaining=MAX_REVIEW_BYTES
            for aid in attempt["artifact_ids"]:
                a=get(db,"artifacts",aid); data=governance.host_artifact_bytes(a,attempt,task,max_bytes=remaining)
                remaining-=len(data)
                artifacts.append({**reference(a),"content":data.decode("utf-8")})
            evidence=[get(db,"evidence",eid) for eid in attempt["evidence_ids"]]
            need(evidence and {e["artifact_id"] for e in evidence}==set(attempt["artifact_ids"]),"incomplete independent review input")
            review={"attempt_id":attempt["attempt_id"],"evidence":[{k:e[k] for k in ("evidence_id","artifact_id","statement")} for e in evidence],"artifacts":artifacts}
            conditions = start_conditions.for_review(current[2], attempt)
            if conditions:
                review["start_conditions"] = conditions
            work = get(db, "host_work_orders", attempt["attempt_id"])
            extra = work["order"]["task_input"].get("supplement")
            if extra:
                review["supplement"] = extra
            if task.get("reviewed_inputs"):
                review["inputs"] = reviewed_text(db, task, work, remaining)
            reject_secret(review)
        dispatch_id=new_id(); child_id="ceo-l1-"+new_id()
        row={"setting_id":"ordinary-dsh-activation:"+dispatch_id,"native_dispatch_project":pid,"dispatch_id":dispatch_id,
             "request_key":body.request_key,"scope_ref":bound["scope_ref"],"phase":phase,"task_id":task["task_id"],
             "node_id":node["node_id"],"role_profile":node["runtime_profile"],"contract_id":contract["contract_id"],"attempt_id":attempt["attempt_id"] if attempt else None,
             "child_id":child_id,"tools":tools,"status":"RESERVED"}
        if body.require_preflight:
            row.update(preflight_required=True, start_checked=False)
        # Preserve the original native selection across a stopped launch, an
        # explicit worker retry or recovery of the same independent review.
        route = body.native_route.model_dump(exclude_none=True) if body.native_route else None
        prior_route = next((s["native_route"] for s in _slots(db, pid)
                            if s.get("native_route") and s["task_id"] == row["task_id"] and s["phase"] == phase
                            and (phase == "worker" or s["attempt_id"] == row["attempt_id"])), None)
        need(not prior_route or prior_route == route, "restore the original native route before retry", 403)
        if route:
            need(body.require_preflight and route["model"] == cap["model"], "native route differs from root", 403)
            row["native_route"] = route
        if phase == "worker" and task.get("start_conditions"):
            proofs = start_conditions.binding(db, task, {t["task_id"]: t for t in current[2]})
            need(proofs, "condition changed before reservation")
            row["condition_proofs"] = proofs
        if stopped:
            for key in ("supplement_id", "supplement_fingerprint", "recheck", "rework"):
                if key in stopped:
                    row[key] = stopped[key]
            start_conditions.supplement(db, row)
        elif body.recheck is not None:
            row["supplement_id"] = body.recheck.message_id
            row["supplement_fingerprint"] = fingerprint(body.recheck.content)
            row["recheck"] = body.recheck.model_dump(exclude={"content"})
        elif phase == "worker" and attempt:
            need(start_conditions.current_input(db, task, attempt), "newer material requires a fresh inspection")
            previous = get(db, "host_work_orders", attempt["attempt_id"])
            prior = previous["order"]["task_input"].get("supplement")
            if prior:
                row["supplement_id"] = prior["message_id"]
                row["supplement_fingerprint"] = fingerprint(prior["content"])
        if recover is not None:
            db.update("settings",recover["setting_id"],{"status":"SUPERSEDED","replacement_dispatch_id":dispatch_id})
            emit(db,pid,"HOST_NATIVE_REVIEWER_SUPERSEDED",{"dispatch_id":recover["dispatch_id"],"child_id":recover["child_id"],
                 "attempt_id":attempt["attempt_id"],"replacement_dispatch_id":dispatch_id,
                 "source":"LOCAL_NATIVE_REGISTRY_ABSENCE_REPORTED"})
        if rework is not None:
            row["rework"]=rework
            db.update("tasks",task["task_id"],{"status":"UNVERIFIED"})
            emit(db,pid,"HOST_NATIVE_QA_REWORK_RESERVED",{"dispatch_id":dispatch_id,**rework})
        if phase == "worker" and attempt and "rework" not in row:
            # Pin only a digest until the new worker proves its identity at claim.
            try:
                feedback = retry_feedback(db, task, row)
            except (KeyError, TypeError, ValueError, OSError):
                raise HTTPException(409, "cannot verify the prior retry feedback") from None
            if feedback:
                row["retry_feedback_ref"] = fingerprint(feedback)
        db.insert("settings",row);emit(db,pid,"HOST_NATIVE_ACTIVATION_RESERVED",row)
        return {**row,"dispatch":True,"check_before_start":True,"project_id":pid,"model":cap["model"],"title":task["title"],
                "description":task["description"],"responsibility":contract,
                "charter":spec.model_dump() if phase=="worker" else {**spec.model_dump(),"write":[],"tools":tools},
                "workspace":bound["workspace"],"review":review}


def _matching_reservation(db, pid, body):
    locked(db)
    bound, _ = _root(db, pid, body.identity)
    row = get(db, "settings", "ordinary-dsh-activation:" + body.dispatch_id)
    need((row["native_dispatch_project"], row["scope_ref"], row["child_id"]) ==
         (pid, bound["scope_ref"], body.child_id), "activation does not match reservation", 403)
    return bound, row


def not_started(pid, body):
    """The bound host reports that it never called native start for this exact request."""
    db = Store()
    with db.transaction():
        _, row = _matching_reservation(db, pid, body)
        need(row["request_key"] == body.request_key, "wrong native request", 403)
        return {**_record_not_started(db, pid, row), "child_id": body.child_id}


def _record_not_started(db, pid, row):
    need(row["status"] in ("RESERVED", "SUPERSEDED") and not row.get("message_id"),
         "an observed launch cannot be undone")
    if not row.get("stopped_before_start"):
        db.update("settings", row["setting_id"], {"stopped_before_start": True})
        emit(db, pid, "HOST_NATIVE_ACTIVATION_NOT_STARTED", {"dispatch_id": row["dispatch_id"]})
    result = {"status": "NOT_STARTED", "dispatch_id": row["dispatch_id"]}
    if row.get("inspection_changed") and row.get("attempt_id"):
        task = get(db, "tasks", row["task_id"])
        same_attempt = task["status"] in ("UNVERIFIED", "DONE") and task["attempt_ids"][-1:] == [row["attempt_id"]]
        # A historical receipt is not an instruction to retry an already replaced seat.
        peers = [s for s in _slots(db, pid) if s["task_id"] == row["task_id"] and s["phase"] == "worker"
                 and s["attempt_id"] == row["attempt_id"]]
        if same_attempt and peers and peers[-1]["dispatch_id"] == row["dispatch_id"]:
            if row.get("recheck"):
                result["continuation"] = "RECHECK"
            elif row.get("rework") or task["status"] == "UNVERIFIED":
                attempt = get(db, "attempts", row["attempt_id"])
                # A new note for this task must travel with its existing QA findings.
                route = "REWORK" if row.get("rework") else "RETRY"
                result["continuation"] = route if start_conditions.current_input(db, task, attempt) else "RECHECK"
    return result


def _paused(db, pid):
    return (get(db, "projects", pid)["status"] == "PAUSED"
            or any(not s["enabled"] for s in db.list("settings", "setting_id", "execution")))


def _reservation(db, pid, body, *, preflight=False):
    bound, row = _matching_reservation(db, pid, body)
    need(row["status"] != "SUPERSEDED" and not row.get("stopped_before_start"), "reservation retired")
    if preflight:
        need(row["status"] == "RESERVED" and not row.get("start_checked"), "start already checked")
        if _paused(db, pid):
            # Commit a definite refusal. A successful or unknown launch must never be retried here.
            db.update("settings", row["setting_id"], {"stopped_before_start": True})
            return None
    # A pause may race the host's receipt after READY. Retain the exact
    # launch for reconciliation. New starts, claims and reviews stay gated.
    _, _, tasks = _current(db, pid, bound, recording_start=not preflight and row.get("start_checked") is True)
    task = get(db, "tasks", row["task_id"])
    need(task["status"] != "CANCELLED", "task cancelled")
    need(current_rework(db, pid, row, tasks=tasks), "QA basis for rework is no longer current")
    start_conditions.require_current(db, task, row, tasks)
    if row["phase"] == "worker" and row.get("supplement_id"):
        # A retry reservation names the predecessor. Once claimed, DSH repeats
        # this observation before each step of the order with its frozen note.
        latest = task["attempt_ids"][-1] if task["attempt_ids"] else None
        if row["status"] == "STARTED" and latest and latest != row["attempt_id"]:
            work = get(db, "host_work_orders", latest)
            note = work["order"]["task_input"].get("supplement")
            need(work["claim_key"] == row["dispatch_id"] and work["task_id"] == row["task_id"]
                 and note and note.get("message_id") == row["supplement_id"]
                 and fingerprint(note.get("content")) == row["supplement_fingerprint"],
                 "inspection no longer matches the claimed supplement")
        else:
            start_conditions.supplement(db, row)
    return row


def check_activation(pid, body):
    db = Store()
    with db.transaction():
        row = _reservation(db, pid, body, preflight=True)
        if row is None:
            return JSONResponse(status_code=409, content={"detail": "project or execution paused before start"})
        db.update("settings", row["setting_id"], {"start_checked": True})
        response = {"status": "READY", "dispatch_id": body.dispatch_id, "child_id": body.child_id}
        if row.get("recheck"):
            response["attempt_id"] = row["attempt_id"]
        return response


# A restored database or another Kernel process cannot vouch for this OS process.
_KERNEL_INSTANCE = new_id()


def _host_exited(db, guard):
    if (sys.platform != "win32" or db.backend != "sqlite"
            or guard.get("kernel_instance") != _KERNEL_INSTANCE):
        return False
    import _winapi
    from services.control_plane.owner_runtime import _process_started

    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, guard["host_pid"])
    except OSError as error:
        return error.winerror == 87  # No such PID. Access denied is inconclusive.
    try:
        if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0:
            return True
        started = _process_started(guard["host_pid"])
        return started is not None and started != guard["host_started"]
    except OSError:
        return False
    finally:
        _winapi.CloseHandle(handle)


def _require_idle_send(db, row):
    guard = row.get("native_send")
    if not guard or guard["state"] != "HELD":
        return
    need(_host_exited(db, guard),
         f"native model send unresolved for dispatch {row['dispatch_id']}. Reconcile the original host and retry")
    # No future entry by that process. The outcome of any prior request stays unknown.
    db.update("settings", row["setting_id"], {"native_send": {**guard, "state": "CLOSED"}})
    emit(db, row["native_dispatch_project"], "HOST_NATIVE_SEND_HOST_EXITED",
         {"dispatch_id": row["dispatch_id"], "generation": guard["generation"]})


def require_idle_sends(db, pid=None):
    """Called under the same command lock as the project or system pause write."""
    for row in db.list("settings", "native_send.state", "HELD"):
        if pid is None or row["native_dispatch_project"] == pid:
            _require_idle_send(db, row)


def _model_send(db, pid, body):
    send = body.send
    finish = send.operation == "finish"
    # Only a close may survive a later task cancellation or scope change.
    row = _matching_reservation(db, pid, body)[1] if finish else _reservation(db, pid, body)
    binding = send.model_dump(mode="json", exclude={"operation", "host_started"})
    previous = row.get("native_send", {})
    same_send = all(previous.get(k) == v for k, v in binding.items())
    # A withdrawn prerequisite retires the seat but leaves its send in place.
    retired_close = (finish and row["status"] == "SUPERSEDED" and row.get("inspection_changed") is True
                     and previous.get("state") in ("HELD", "CLOSED") and same_send)
    need(row.get("start_checked") is True and (row["status"] == "STARTED" or retired_close)
         and row.get("message_id") == body.message_id, "no matching observed native activation")
    fresh = (previous.get("state") != "HELD" and send.generation == previous.get("generation", 0) + 1
             and previous.get("send_id") != binding["send_id"])
    # A cancellation can arrive before its begin. Consume the generation even
    # then, so a delayed begin cannot open an orphan. Never grant a replay.
    need(fresh or finish and same_send, "stale or conflicting native model send")
    state = "CLOSED" if finish else "PAUSED" if _paused(db, pid) else "HELD"
    receipt = {**binding, "state": state}
    guard = dict(receipt)
    if state == "HELD" and send.host_started and db.backend == "sqlite" and sys.platform == "win32":
        from services.control_plane.owner_runtime import _process_started
        if _process_started(send.host_pid) == send.host_started:
            guard.update(kernel_instance=_KERNEL_INSTANCE, host_started=send.host_started)
    db.update("settings", row["setting_id"], {"native_send": guard})
    return {"status": "STARTED", "dispatch_id": body.dispatch_id, "child_id": body.child_id,
            "message_id": body.message_id, "send": receipt, "model_step": "READY" if state == "HELD" else state}


def observe_activation(pid,body):
    db=Store()
    with db.transaction():
        if body.send:
            return _model_send(db, pid, body)
        row = _reservation(db, pid, body)
        need(not row.get("preflight_required") or row.get("start_checked") is True,
             "missing native start check")
        if row["status"]=="STARTED":
            need(row["message_id"]==body.message_id,"changed activation observation")
        else:
            need(row["status"]=="RESERVED","activation is no longer reserved",409)
            db.update("settings",row["setting_id"],{"status":"STARTED","message_id":body.message_id})
            emit(db,pid,"HOST_NATIVE_ACTIVATION_OBSERVED",{"dispatch_id":body.dispatch_id,"child_id":body.child_id,"message_id":body.message_id})
        # STARTED records host observation. A paused host must retain its
        # original child and recheck this exact observation before inference.
        return {"status": "STARTED", "dispatch_id": body.dispatch_id, "child_id": body.child_id,
                "identity_assurance": "HOST_RUNTIME_OBSERVED_NOT_CRYPTOGRAPHIC",
                "model_step": "PAUSED" if _paused(db, pid) else "READY", **_follow_up(db, pid)}


def require_seat(db, task, identity, key, phase, cap, attempt_id=None):
    pid=task["project_id"];bound=_bound(db,pid)
    if not bound:return
    _, _, tasks = _current(db,pid,bound)
    matches=[s for s in _slots(db,pid) if (s["phase"],s["task_id"],s["dispatch_id"])==(phase,task["task_id"],key)]
    if phase=="reviewer":
        matches=[s for s in matches if s["attempt_id"]==attempt_id]
    need(len(matches)==1,"no matching Kernel native activation",403)
    row=matches[0];sid=row["child_id"]
    need(not row.get("inspection_changed"), "this inspection has newer material")
    start_conditions.require_current(db, task, row, tasks)
    if phase=="worker":
        # A retry reservation names its predecessor, not its as-yet-uncreated claim.
        # For subsequent calls, only the latest actual order may use this seat.
        attempts=task["attempt_ids"]
        latest=attempts[-1] if attempts else None
        claimed=any(o["attempt_id"]==latest and o["claim_key"]==key for o in db.list("host_work_orders","task_id",task["task_id"]))
        predecessor=attempts[-2] if claimed and len(attempts)>1 else (None if claimed else latest)
        need(row["attempt_id"]==predecessor,"native retry predecessor is no longer current",403)
        if not claimed:
            need(current_rework(db, pid, row, tasks=tasks), "QA basis for rework is no longer current")
    need(row["status"]=="STARTED" and identity=={"harness":"dsh","provider_session_id":sid,"agent_id":sid}
         and sorted(cap["tools"])==row["tools"] and cap["model"]==root_capability(db,bound["root_capability_id"])["model"],"native seat or declared scope mismatch",403)
    return row


def require_claimed_seat(db, task, identity, record):
    if _bound(db, task["project_id"]):
        require_seat(db, task, identity, record["claim_key"], "worker",
                     registered(db, identity)["declaration"])


def file_check(pid, body):
    """Check-only admission of a model-facing native file call; never read or write content."""
    db = Store()
    with db.transaction():
        locked(db)
        row = get(db, "settings", "ordinary-dsh-activation:" + body.dispatch_id)
        need(row["native_dispatch_project"] == pid, "activation belongs to another project", 403)
        bound = _bound(db, pid)
        need(bound and bound["workspace"] == body.native_workspace, "native workspace differs from binding", 403)
        path = Path(body.native_workspace)
        need(path.is_dir() and str(path.resolve(strict=True)) == body.native_workspace, "native workspace changed", 403)
        task = get(db, "tasks", row["task_id"])
        need(task["project_id"] == pid and task["attempt_ids"], "no current task attempt", 403)
        actor = body.identity.model_dump()
        cap = registered(db, actor)["declaration"]
        phase = row["phase"]
        attempt_id = task["attempt_ids"][-1]
        require_seat(db, task, actor, body.dispatch_id, phase, cap,
                     attempt_id if phase == "reviewer" else None)
        if phase == "worker":
            need(body.attempt_id == attempt_id and body.lease_id and body.fencing_token,
                 "native file check requires current lease", 403)
            order = governance.active(db, attempt_id, body)
            need(order["claim_key"] == body.dispatch_id, "native claim differs from reservation", 403)
            rules = order["order"]["charter"]["rules"]
        else:
            need(phase == "reviewer" and body.operation == "read" and
                 body.attempt_id is None and body.lease_id is None and body.fencing_token is None,
                 "independent reviewer is read-only", 403)
            attempt = get(db, "attempts", attempt_id)
            need(task["status"] == "UNVERIFIED" and attempt["status"] == "SUBMITTED"
                 and not attempt.get("review_id"), "review source is no longer current", 409)
            order = get(db, "host_work_orders", attempt_id)["order"]
            governance.check_proof(db, order)
            rules = {"tools": row["tools"], "read": order["charter"]["rules"]["read"], "write": []}
        governance.allowed_path(rules, body.operation, body.path)
        return {"status": "ALLOWED"}
