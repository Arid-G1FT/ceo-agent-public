"""One role surface shared by the local owner and private native session broker.

Only the trusted broker may supply a native actor. No HTTP route takes a sender,
an authority assertion or a lease from the browser.
"""
from services.control_plane.native_admission import original_binding

from contextvars import ContextVar
from datetime import datetime
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field, StringConstraints

from packages.contracts.schemas import new_id, now
from packages.contracts.v2 import ExecutionResult, ReviewSubmission
from services.control_plane import governance, native_reconnect, planning
from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from services.control_plane.planning import delegation, participant, persist, require
from services.control_plane.planning.contracts import Form, Key
from services.control_plane.store import Store
from services.coordinator.core import require_local

OWNER = "OWNER"
_channel = ContextVar("engineering_actor", default=None)


def require_channel(db, task, actor, *, review=False, closing=False):
    state = planning.case_for(db, task["project_id"])
    if not state or "engineering" not in state:
        return
    tid = task["task_id"]
    require(_channel.get() == (task["project_id"], tid, actor), "live workbench channel required", 403)
    if review:
        require(actor == native_reconnect.roles(state)["reviewer"], "independent reviewer required", 403)
    if closing:
        require(not _pending(state, tid), "resolve open questions before delivery")
        if review:
            require(task["attempt_ids"][-1] not in state["engineering"].get("returns", {}),
                    "owner requested rework, review must return it")


def roster(state):
    spec = native_reconnect.roles(state)
    if not spec:
        return {OWNER: "机主"}
    if state.get("engineering", {}).get("iteration"):
        from .planning.delegation import names
        return {OWNER: "机主", spec["lead"]: "根协调者", spec["reviewer"]: "独立复核", **names(state)}
    from .planning.staffing import solo
    if solo(spec):
        return {OWNER: "机主", spec["lead"]: "根协调者", spec["reviewer"]: "独立复核",
                spec["executors"][0]: "执行者 1"}
    manager, *workers = spec["executors"]
    return {OWNER: "机主", **{e["actor"]: e["role"] for e in spec["experts"]},
            spec["lead"]: "根协调者", spec["reviewer"]: "独立复核",
            manager: "负责人", **{k: f"执行者 {i}" for i, k in enumerate(workers, 1)}}


def _pending(state, tid):
    return [m for m in state["engineering"].get("messages", {}).values()
            if m["task_id"] == tid and m["status"] != "CLOSED"]


def _order(db, state, task):
    tid = task["task_id"]
    blocked = [k for k in task["dependencies"] if get(db, "tasks", k)["status"] != "DONE"]
    aid = task["attempt_ids"][-1] if task["attempt_ids"] else None
    work = state["engineering"]
    change = work.get("execution_link", {}).get("correction")
    history = {}
    if change and change["task"] == tid:
        original = get(db, "attempts", change["attempt"])
        history["correction_origin"] = dict(path=change["path"], receiver=original["capability_id"],
                                            attempt_id=change["attempt"], deliveries=original["artifact_ids"],
                                            review_id=change["prior_review"])
        if aid == change["attempt"] and task["status"] == "READY":
            aid = None
    last = get(db, "attempts", aid) if aid else {}
    feedback = state["engineering"].get("returns", {}).get(aid)
    phase = "DEPENDENCY" if blocked else "DISPATCHED"
    if task["status"] == "CANCELLED":
        phase = "CANCELLED"
    elif task["status"] == "DONE":
        phase = "DONE"
    elif last.get("review_id"):
        phase = "RETURNED"
    elif last.get("status") == "CANCELLED" and task["status"] == "READY" and aid in (
            state["engineering"].get("execution_link", {}).get("expired", {})):
        phase = "DISPATCHED"
    elif feedback:
        phase = "REWORK_REQUESTED"
    elif last.get("status") == "SUBMITTED":
        phase = "SUBMITTED"
    elif last.get("status") == "RUNNING":
        phase = "RUNNING" if aid in state["engineering"].get("started", {}) else "CLAIMED"
        if datetime.fromisoformat(last["lease_expires_at"]) <= now():
            phase = "EXPIRED"
    elif last:
        phase = last["status"]
    binding = state["bindings"][tid]["handoff"]
    return {**history, **delegation.assignment(state, tid), "directions": binding["directions"],
            "task_id": tid, "title": task["title"], "receiver": binding["receiver"], "attempt_id": aid,
            "version": binding["version"], "phase": phase, "waiting_for": blocked, "rework": feedback,
            "questions": len(_pending(state, tid)), "hold": state["holds"].get(tid),
            "review_id": last.get("review_id"), "deliveries": last.get("artifact_ids", [])}


def board(db, pid, actor):
    state = get(db, "planning_cases", pid)
    require("engineering" in state and actor in roster(state), "not a project participant", 403)
    work = state["engineering"]
    spec = native_reconnect.roles(state)
    managers = [] if delegation.branches(state) else spec.get("executors", [])[:1]
    wide = actor in (OWNER, spec.get("lead"), spec.get("reviewer"), *managers)
    orders = [_order(db, state, get(db, "tasks", tid)) for tid, binding in state["bindings"].items()
              if wide or binding["handoff"]["receiver"] == actor
              or delegation.assignment(state, tid).get("manager") == actor]
    messages = [m for m in work.get("messages", {}).values()
                if actor in (m["sender"], m["target"]) or actor == OWNER]
    archived = []
    archives = list(work.get("previous_planning", []))
    if work.get("retired_messages"):
        archives.append({"spec": state["spec"], "engineering": {"iteration": work.get("iteration")},
                         "messages": work["retired_messages"]})
    earlier = work.get("development_history", {}).get("prior_stage", {})
    for history in (work.get("dispatch_history"), earlier.get("development_history"),
                    work.get("development_history"), work.get("acceptance_history"), work.get("correction_history")):
        if not history:
            continue
        prior = {"iteration": work["iteration"], "succession": original_binding(work)}
        if history["link"]:
            prior["execution_link"] = history["link"]
        archives.append({"spec": state["spec"], "engineering": prior, "messages": history["messages"]})
    outgoing = work.get("execution_link")
    for renewal in work.get("seat_links", []):
        prior = {"iteration": work["iteration"], "succession": original_binding(work), "execution_link": outgoing}
        archives.append({"spec": state["spec"], "engineering": prior, "messages": renewal["messages"]})
        outgoing = renewal
    for previous in archives:
        names = roster(previous)
        archived.extend(dict(m, from_role=names[m["sender"]], to_role=names[m["target"]])
                        for m in previous["messages"] if actor in (OWNER, m["sender"], m["target"]))
    status = get(db, "projects", pid)["status"]
    from services.control_plane.native_execution import progress
    return {"project_status": status, "orders": orders,
            "execution": progress(db, state, orders, status == "ACTIVE") if wide else None,
            "roles": roster(state), "messages": messages, "archived_messages": archived,
            "actor": actor, "stage": state["stage"],
            "requests": [r for r in work.get("requests", {}).values() if actor in (r["sender"], r["target"])],
            "notice": planning.NOTICE}


class Message(Form):
    action: Literal["ask", "ack", "answer", "close", "request_claim", "return_order"]
    task_id: Key | None = None
    key: Key | None = None
    target: Key | None = None
    # Private channel fingerprints cover the exact text, including trailing newlines.
    text: Annotated[str, StringConstraints(strip_whitespace=False, max_length=2000)] = ""
    message_id: Key | None = None
    attempt_id: Key | None = None


def message(db, pid, sender, command):
    reject_secret(command.model_dump())
    with db.transaction():
        locked(db)
        require_local(db, pid)
        state = get(db, "planning_cases", pid)
        require("engineering" in state and sender in roster(state), "not assigned", 403)
        action, tid = command.action, command.task_id
        spec = native_reconnect.roles(state)
        responding = action in ("ack", "answer", "close")
        completed = get(db, "projects", pid)["status"] == "COMPLETED"
        if responding and completed and not state["revoked"] and not tid:
            require(datetime.fromisoformat(state["spec"]["expires_at"]) > now(), "conversation expired", 403)
        else:
            planning.live(db, state)
        work = state["engineering"]
        ids = work.setdefault("message_keys", {})
        entries = work.setdefault("messages", {})
        if tid and not responding:
            require(tid in state["bindings"], "not a project task", 403)
            receiver = state["bindings"][tid]["handoff"]["receiver"]
            manager = delegation.assignment(state, tid).get("manager", spec["executors"][0])
            allowed = (OWNER, spec["lead"], spec["reviewer"], manager, receiver)
            require(sender in allowed, "not assigned to this task", 403)
        if action in ("ask", "return_order", "request_claim"):
            require(command.key, "idempotency key required", 422)
            key = fingerprint([sender, command.key])
            digest = fingerprint(command.model_dump())
            if key in ids:
                require(digest == ids[key]["digest"], "message key conflict")
                return ids[key]["receipt"]
            require(action == "request_claim" or command.text.strip(), "reason or question required", 422)
            target = command.target
            if action == "ask":
                require(target in roster(state) and target != sender, "unknown or self recipient", 403)
                if tid:
                    # The assignee may ask for advice without forwarding the order or its authority.
                    require(sender == receiver or target in allowed, "not assigned to this task", 403)
                    require(get(db, "tasks", tid)["status"] not in ("DONE", "CANCELLED"), "task already terminal")
                record = {"id": new_id(), "sender": sender, "target": target, "text": command.text,
                          "task_id": tid, "status": "RECORDED", "created_at": now().isoformat()}
                entries[record["id"]] = record
            else:
                require(tid and sender in (OWNER, state["spec"]["lead"]), "owner or coordinator required", 403)
                order = _order(db, state, get(db, "tasks", tid))
                record = {"id": new_id(), "task_id": tid, "sender": sender, "target": receiver,
                          "text": command.text, "created_at": now().isoformat()}
                if action == "request_claim":
                    require(order["phase"] in ("DISPATCHED", "RETURNED") and not order["hold"], "not claimable")
                    record["status"] = "CLAIM_REQUESTED"
                    work.setdefault("requests", {})[tid] = record
                else:
                    require(order["phase"] == "SUBMITTED" and order["attempt_id"] == command.attempt_id,
                            "only the current submitted order can be returned")
                    record.update(status="REWORK_REQUESTED", attempt_id=command.attempt_id)
                    work.setdefault("returns", {})[command.attempt_id] = record
            ids[key] = {"digest": digest, "receipt": dict(record)}
        else:
            record = entries.get(command.message_id)
            require(record and record["task_id"] == tid, "wrong question or task")
            expected, before, after = {
                "ack": ("target", "RECORDED", "DELIVERED"),
                "answer": ("target", "DELIVERED", "ANSWERED"),
                "close": ("sender", "ANSWERED", "CLOSED"),
            }[action]
            require(record[expected] == sender, "not your message action", 403)
            if record["status"] == after:
                require(action != "answer" or record["answer"] == command.text, "answer conflict")
                return record
            if action == "answer" and sender == OWNER and record["status"] == "RECORDED":
                # An explicit reply acknowledges this exact question. Both events commit or roll back together.
                require(command.text.strip(), "answer required", 422)
                record.update(status="DELIVERED", ack_at=now().isoformat())
                persist(db, state, "WORKBENCH_UPDATED", operation="ack", record=record["id"])
                state = get(db, "planning_cases", pid)
                record = state["engineering"]["messages"][command.message_id]
            require(record["status"] == before, "wrong message state")
            if action == "answer":
                require(command.text.strip(), "answer required", 422)
                record["answer"] = command.text
            record.update(status=after, **{action + "_at": now().isoformat()})
        persist(db, state, "WORKBENCH_UPDATED", operation=action, record=record["id"])
        return record

def inspect(db, task, attempt):
    require(attempt["status"] == "SUBMITTED", "submission required")
    planning.delivery.check_attempt(db, attempt)
    state = get(db, "planning_cases", task["project_id"])
    return _original_record(db, state, task, attempt)


def _original_record(db, state, task, attempt):
    """Read-only canonical original; called after live authority or authenticated checkpoint validation."""
    from services.control_plane import native_receipt
    items = []
    assets = [get(db, "artifacts", aid) for aid in attempt["artifact_ids"]]
    native_receipt.verify_revision_stamps(db, attempt, assets)
    for row in assets:
        aid = row["artifact_id"]
        content = governance.host_artifact_bytes(row, attempt, task).decode()
        item = {"id": aid, "name": row["name"], "sha256": row["sha256"], "content": content}
        if row.get("supersedes"):
            item.update({k: row[k] for k in ("supersedes", "logical_artifact_id", "version")})
        items.append(item)
    evidence = [get(db, "evidence", key) for key in attempt["evidence_ids"]]
    report = {"attempt_id": attempt["attempt_id"], "task": task["description"], "artifacts": items,
              "evidence": [{k: item[k] for k in ("evidence_id", "artifact_id", "statement")} for item in evidence]}
    if state["engineering"].get("execution") and task["charter_spec"]["write"]:
        from services.control_plane.native_files import verify_files
        _, page = verify_files(db, state, task["task_id"], attempt["attempt_id"])
        report.update(page)
    if original_binding(state["engineering"]):
        report = native_receipt.verified_record(db, state, task, attempt, report)
        from services.control_plane import native_review_context
        if native_review_context.changed_original(state, native_reconnect.roles(state)["reviewer"],
                                                 task["task_id"], attempt["attempt_id"], report):
            report["review_restart"] = True
    return {**report, "digest": fingerprint(report)}


def _submission_artifact(item):
    """Forward the explicit revision only; a name never implies a predecessor."""
    artifact = {"name": item["name"], "content": item["content"]}
    if "supersedes" in item:
        ref = item["supersedes"]
        require(isinstance(ref, str) and ref.strip() and ref == ref.strip(),
                "supersedes must name an exact predecessor", 422)
        artifact["supersedes"] = ref
    return artifact


def dispatch(pid, actor, action, data):
    """Called by the live broker on the actor's own private transport only."""
    from services.control_plane import host
    db = Store()
    if action in ("ask", "ack", "answer", "close", "request_claim", "return_order"):
        return message(db, pid, actor, Message(action=action, **data))
    if action == "board":
        return board(db, pid, actor)
    state = get(db, "planning_cases", pid)
    require_local(db, pid)
    require("engineering" in state and actor != OWNER and actor in roster(state), "native participant required", 403)
    tid = data.get("task_id")
    require(tid in state["bindings"], "not an assigned task", 403)
    task = get(db, "tasks", tid)
    require(task["project_id"] == pid, "wrong project", 403)
    identity = participant(db, actor)["identity"]
    audience = _channel.set((pid, tid, actor))
    try:
        if action == "claim":
            order = host.claim(tid, host.ClaimInput(capability_id=actor, identity=identity,
                                                   idempotency_key=data["key"]))
            return {k: order[k] for k in ("attempt_id", "task_id", "lease_expires_at", "task_input")}
        require(task["attempt_ids"], "no claim")
        aid = task["attempt_ids"][-1]
        require(data.get("attempt_id") == aid, "missing or stale attempt, use the current claim receipt")
        attempt = get(db, "attempts", aid)
        if action in ("inspect", "review"):
            require(actor == native_reconnect.roles(state)["reviewer"], "not the independent reviewer", 403)
            report = inspect(db, task, attempt)
            if action == "inspect":
                return report
            require(not report.get("review_restart"), "review original changed; reread the current version")
            require(not report.get("more") or data.get("conclusion") != "PASSED", "unread delivery pages")
            require(data.get("digest") == report["digest"] and data.get("reason", "").strip(),
                    "inspect the exact original and provide a reason")
            result = host.review(aid, ReviewSubmission(identity=identity, idempotency_key=data["key"],
                evidence_refs=attempt["evidence_ids"], trace_id=data["key"], conclusion=data["conclusion"],
                findings=[{"severity": "info" if data["conclusion"] == "PASSED" else "major",
                           "reason": data["reason"]}]))
            return {k: result[k] for k in ("review_id", "conclusion", "review_note")}
        require(state["bindings"][tid]["handoff"]["receiver"] == actor, "not the assigned receiver", 403)
        order = get(db, "host_work_orders", aid)["order"]
        lease = {k: order[k] for k in ("lease_id", "fencing_token", "identity")}
        require(lease["identity"] == identity, "incorrect lease owner", 403)
        if action == "start":
            with db.transaction():
                locked(db)
                governance.active(db, aid, governance.Lease(**lease))
                state = get(db, "planning_cases", pid)
                started = state["engineering"].setdefault("started", {})
                if aid not in started:
                    started[aid] = now().isoformat()
                    state["engineering"].get("requests", {}).pop(tid, None)
                    persist(db, state, "WORKBENCH_UPDATED", operation="start", attempt_id=aid)
                return {"attempt_id": aid, "started_at": started[aid]}
        require(aid in state["engineering"].get("started", {}), "start the claimed order first")
        if action == "copy":
            from services.control_plane.native_files import materialize
            return materialize(db, task, aid, lease)
        if action in ("read", "write"):
            result = governance.workspace(aid, governance.FileAction(**lease, operation=action, path=data["path"],
                                                                   content=data.get("content")))
            return result
        if action == "heartbeat":
            seconds = min(1800, int((datetime.fromisoformat(state["spec"]["expires_at"]) - now()).total_seconds()) - 1)
            require(seconds >= 10, "project authorization expiring", 403)
            host.heartbeat(aid, host.HeartbeatInput(**lease, source_ref=data["key"], lease_seconds=seconds))
            return {"attempt_id": aid, "renewed": True}
        if action == "submit":
            artifacts = data["artifacts"]
            result = host.submit_result(ExecutionResult(**lease, attempt_id=aid,
                usage=data.get("usage", {}),
                idempotency_key=data["key"], trace_id=data["key"], summary=data["summary"], status="SUBMITTED",
                artifacts=[_submission_artifact(item) for item in artifacts],
                evidence=[{"artifact_index": i, "statement": item["statement"]} for i, item in enumerate(artifacts)]))
            return {k: result[k] for k in ("attempt_id", "artifact_ids", "evidence_ids")}
        raise HTTPException(422, "unsupported action")
    finally:
        _channel.reset(audience)
