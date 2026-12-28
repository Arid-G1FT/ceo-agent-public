"""Ordinary local L1 native activation. No private host admission or new runtime."""
from pathlib import Path
from typing import Literal
from fastapi import HTTPException
from packages.contracts.schemas import new_id
from packages.contracts.v2 import Contract, HostIdentity, Text
from services.control_plane import governance
from services.control_plane.host_common import emit, fingerprint, get, locked, registered, reject_secret
from services.control_plane.store import Store
from services.coordinator.core import require_local


class ReworkInput(Contract):
    task_id: Text
    attempt_id: Text
    review_id: Text
    qa_attempt_id: Text
    qa_review_id: Text


class DispatchInput(Contract):
    identity: HostIdentity
    request_key: Text
    native_workspace: Text | None = None
    retry_task_id: Text | None = None
    retry_attempt_id: Text | None = None
    recover_reviewer_dispatch_id: Text | None = None
    recover_reviewer_child_id: Text | None = None
    recover_reviewer_attempt_id: Text | None = None
    rework: ReworkInput | None = None


class ActivationInput(Contract):
    identity: HostIdentity
    dispatch_id: Text
    child_id: Text
    message_id: Text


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


def _current(db, pid, bound, *, allow_completed=False):
    require_local(db,pid)
    statuses = ("ACTIVE", "COMPLETED") if allow_completed else ("ACTIVE",)
    need(get(db,"projects",pid)["status"] in statuses and
         not any(not s["enabled"] for s in db.list("settings","setting_id","execution")), "project or execution inactive")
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


def _select(db,pid,bound,current,retry_task_id=None,retry_attempt_id=None,recover=None):
    nodes, contracts, tasks = current
    by_node = {n["node_id"]:n for n in nodes}
    by_task = {t["task_id"]:t for t in tasks}
    rights = {n["node_id"]:[c for c in contracts if c["node_id"]==n["node_id"]][-1] for n in nodes}
    existing = {(s["phase"],s["task_id"],s["attempt_id"]) for s in _slots(db,pid)
                if s["status"]!="SUPERSEDED" and (recover is None or s["dispatch_id"]!=recover["dispatch_id"])}
    for task in tasks:
        if (retry_task_id is not None and task["task_id"] != retry_task_id or
                recover is not None and task["task_id"] != recover["task_id"]):
            continue
        node = by_node[task["node_id"]]
        spec = _worker_spec(task, node, bound["root_node_id"])
        if spec is None:
            continue
        upstream_ready = all(by_task[d]["status"] == "DONE" for d in task["dependencies"])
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


def _rework(db,pid,current,body):
    """Only a failed, settled leaf review may reopen its sole-consumer predecessor."""
    _, _, tasks=current
    target=get(db,"tasks",body.task_id)
    qa_attempt=get(db,"attempts",body.qa_attempt_id)
    qa=get(db,"tasks",qa_attempt["task_id"])
    prior=get(db,"attempts",body.attempt_id)
    need(target["project_id"]==qa["project_id"]==pid and target["task_id"]!=qa["task_id"] and
         prior["task_id"]==target["task_id"] and target["attempt_ids"][-1:]==[body.attempt_id] and
         qa["attempt_ids"][-1:]==[body.qa_attempt_id] and target["status"]=="DONE" and qa["status"]=="UNVERIFIED"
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
                     (s["status"]=="RESERVED" or s["phase"]=="worker" and s["attempt_id"]==latest) for s in _slots(db,pid)),
             "rework has pending native activation")
    for attempt,rid,task,expected in ((prior,body.review_id,target,"PASSED"),(qa_attempt,body.qa_review_id,qa,"UNVERIFIED")):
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
        reviewed_text(db, qa, qa_work)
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
    return target,facts


MAX_REVIEW_BYTES = 64_000


def reviewed_text(db, task, work, remaining=MAX_REVIEW_BYTES):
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
        need(sid in pending and source["status"] == "DONE" and item["name"] == expected[sid]
             and source["attempt_ids"] and source["attempt_ids"][-1] == item["attempt_id"] == receipt.get("attempt_id")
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


def check_text_handoff(db, task, work, artifacts):
    if not (task.get("handoff_names") or task.get("reviewed_inputs")):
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
        rework=None
        retry_task, retry_attempt=body.retry_task_id,body.retry_attempt_id
        if body.rework is not None:
            need(retry_task is None and recover is None,"rework cannot combine with retry or reviewer recovery",400)
            target,rework=_rework(db,pid,current,body.rework)
            retry_task,retry_attempt=target["task_id"],body.rework.attempt_id
            current=(*current[:2],[{**t,"status":"UNVERIFIED"} if t["task_id"]==retry_task else t for t in current[2]])
        selected=_select(db,pid,bound,current,retry_task,retry_attempt,recover)
        if not selected:
            return {"dispatch":False,"status":"NO_ELIGIBLE_ACTIVATION"}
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
            if task.get("reviewed_inputs"):
                work = get(db, "host_work_orders", attempt["attempt_id"])
                review["inputs"] = reviewed_text(db, task, work, remaining)
            reject_secret(review)
        dispatch_id=new_id(); child_id="ceo-l1-"+new_id()
        row={"setting_id":"ordinary-dsh-activation:"+dispatch_id,"native_dispatch_project":pid,"dispatch_id":dispatch_id,
             "request_key":body.request_key,"scope_ref":bound["scope_ref"],"phase":phase,"task_id":task["task_id"],
             "node_id":node["node_id"],"role_profile":node["runtime_profile"],"contract_id":contract["contract_id"],"attempt_id":attempt["attempt_id"] if attempt else None,
             "child_id":child_id,"tools":tools,"status":"RESERVED"}
        if recover is not None:
            db.update("settings",recover["setting_id"],{"status":"SUPERSEDED","replacement_dispatch_id":dispatch_id})
            emit(db,pid,"HOST_NATIVE_REVIEWER_SUPERSEDED",{"dispatch_id":recover["dispatch_id"],"child_id":recover["child_id"],
                 "attempt_id":attempt["attempt_id"],"replacement_dispatch_id":dispatch_id,
                 "source":"LOCAL_NATIVE_REGISTRY_ABSENCE_REPORTED"})
        if rework is not None:
            row["rework"]=rework
            db.update("tasks",task["task_id"],{"status":"UNVERIFIED"})
            emit(db,pid,"HOST_NATIVE_QA_REWORK_RESERVED",{"dispatch_id":dispatch_id,**rework})
        db.insert("settings",row);emit(db,pid,"HOST_NATIVE_ACTIVATION_RESERVED",row)
        return {**row,"dispatch":True,"project_id":pid,"model":cap["model"],"title":task["title"],
                "description":task["description"],"responsibility":contract,
                "charter":spec.model_dump() if phase=="worker" else {**spec.model_dump(),"write":[],"tools":tools},
                "workspace":bound["workspace"],"review":review}


def observe_activation(pid,body):
    db=Store()
    with db.transaction():
        locked(db);bound,_=_root(db,pid,body.identity)
        row=get(db,"settings","ordinary-dsh-activation:"+body.dispatch_id)
        need((row["native_dispatch_project"],row["scope_ref"],row["child_id"])==(pid,bound["scope_ref"],body.child_id),"activation does not match reservation",403)
        if row["status"]=="STARTED":
            need(row["message_id"]==body.message_id,"changed activation observation")
        else:
            need(row["status"]=="RESERVED","activation is no longer reserved",409)
            db.update("settings",row["setting_id"],{"status":"STARTED","message_id":body.message_id})
            emit(db,pid,"HOST_NATIVE_ACTIVATION_OBSERVED",{"dispatch_id":body.dispatch_id,"child_id":body.child_id,"message_id":body.message_id})
        return {"status":"STARTED","dispatch_id":body.dispatch_id,"child_id":body.child_id,"identity_assurance":"HOST_RUNTIME_OBSERVED_NOT_CRYPTOGRAPHIC"}


def require_seat(db, task, identity, key, phase, cap, attempt_id=None):
    pid=task["project_id"];bound=_bound(db,pid)
    if not bound:return
    _current(db,pid,bound)
    matches=[s for s in _slots(db,pid) if (s["phase"],s["task_id"],s["dispatch_id"])==(phase,task["task_id"],key)]
    if phase=="reviewer":
        matches=[s for s in matches if s["attempt_id"]==attempt_id]
    need(len(matches)==1,"no matching Kernel native activation",403)
    row=matches[0];sid=row["child_id"]
    if phase=="worker":
        # A retry reservation names its predecessor, not its as-yet-uncreated claim.
        # For subsequent calls, only the latest actual order may use this seat.
        attempts=task["attempt_ids"]
        latest=attempts[-1] if attempts else None
        claimed=any(o["attempt_id"]==latest and o["claim_key"]==key for o in db.list("host_work_orders","task_id",task["task_id"]))
        predecessor=attempts[-2] if claimed and len(attempts)>1 else (None if claimed else latest)
        need(row["attempt_id"]==predecessor,"native retry predecessor is no longer current",403)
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
