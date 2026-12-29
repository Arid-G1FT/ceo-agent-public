"""Lease-bound peer communication and immutable input receipts for host attempts."""
from __future__ import annotations

import hashlib
import json
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import Field

from packages.contracts.schemas import Decision, new_id, now
from packages.contracts.v2 import Text
from services.control_plane import governance, host, host_dispatch, handoff_scope, start_conditions
from services.control_plane.store import Store

router = APIRouter(prefix="/api/v2/host")


class Directory(governance.Lease):
    responsibility: str = ""


class Send(governance.Lease):
    recipient_task_id: Text
    client_message_id: Text
    topic: Text | None = None
    collaboration_id: Text | None = None
    content: str = Field(min_length=1, max_length=10000)
    artifact_id: Text | None = None


class Ack(governance.Lease):
    message_id: Text


class Resolution(governance.Lease):
    collaboration_id: Text
    adoption: Annotated[Text, Field(max_length=1500)] | dict[str, Text]


class Consume(governance.Lease):
    artifact_id: Text


def interactive(db, task):
    rules = task.get("charter_spec", {})
    if task["status"] == "IN_PROGRESS" and task["attempt_ids"]:
        work = db.list("host_work_orders", "order.attempt_id", task["attempt_ids"][-1])
        if work:
            rules = work[0]["order"]["charter"]["rules"]
    return not (task.get("deerflow_context") or task.get("deerflow_output_files")
                or rules.get("tools") == ["deerflow"] or rules.get("native_json_file"))


def _reopened_parent(db, task):
    # An ordinary sibling can share an inspection with a gated recipient.
    pending = {key for key in task["dependencies"] if host.get(db, "tasks", key)["status"] != "DONE"}
    return bool(pending) and any(slot["task_id"] in pending and slot.get("recheck")
                                 for slot in db.list("settings", "native_dispatch_project", task["project_id"]))


def _peer_wait(db, task):
    if task["status"] not in ("READY", "UNVERIFIED"):
        return None
    retry = task["status"] == "UNVERIFIED" and task["attempt_ids"]
    if not retry and not task.get("start_conditions") and not _reopened_parent(db, task):
        return None
    upstream = {key: host.get(db, "tasks", key) for key in task["dependencies"]}
    if any(t["status"] == "CANCELLED" for t in upstream.values()):
        return "UNAVAILABLE"
    if retry or task.get("start_conditions"):
        previous = task["attempt_ids"][-1] if task["attempt_ids"] else None
        seats = [slot for slot in db.list("settings", "native_dispatch_project", task["project_id"])
                 if slot["phase"] == "worker" and slot["task_id"] == task["task_id"] and slot["attempt_id"] == previous]
        if retry and seats and seats[-1]["status"] in ("RESERVED", "STARTED"):
            seat = seats[-1]
            if not host_dispatch.current_rework(db, task["project_id"], seat):
                return "STALE_REWORK"
            # A definite pre-start stop leaves a valid retry RESERVED for
            # dispatch_next. Its replacement can still answer the question.
            return "RETRY"
        retired = [slot for slot in seats if slot["status"] == "SUPERSEDED"
                   and (start_conditions.occupies_seat(slot, None)
                        or previous and task["status"] == "UNVERIFIED" and slot.get("inspection_changed"))]
        if retired:
            # A pending launch check still holds its seat. The unanswered
            # question needs follow-up, not a new owner approval.
            return "UNAVAILABLE" if any(slot.get("message_id") for slot in retired) else "RECONCILING"
    if task["status"] != "READY":
        return None
    if (any(t["status"] != "DONE" for t in upstream.values())
            or start_conditions.binding(db, task, upstream) is None):
        return "EVIDENCE"
    return None


def waiting_for_prerequisites(db, task):
    return _peer_wait(db, task) is not None


def _reply_to_open_question(db, order, task, reply_to):
    # An active recipient with frozen evidence may finish its existing text question.
    # Do not open new topics or give it new files while the prerequisite is under review.
    if (not reply_to or task["status"] != "IN_PROGRESS" or not task["attempt_ids"]
            or not (task.get("start_conditions") or _reopened_parent(db, task))):
        return False
    return any(thread["collaboration_id"] == reply_to and thread["status"] == "OPEN"
               and thread["initiator_task_id"] == task["task_id"]
               # A blocked attempt can leave its question with the same responsibility.
               and thread["origin_attempt_id"] in task["attempt_ids"]
               and order["task_id"] in thread["participant_task_ids"]
               for thread in db.list("collaborations", "project_id", order["project_id"]))


def directory(db, order, *, reply_to=None):
    from services.control_plane.planning import case_for
    if not interactive(db, host.get(db, "tasks", order["task_id"])):
        return
    case = case_for(db, order["project_id"])
    for task in db.list("tasks", "project_id", order["project_id"]):
        if case and task["task_id"] in case["holds"]:
            continue
        if task["task_id"] == order["task_id"] or task["status"] not in ("READY", "IN_PROGRESS"):
            continue
        if waiting_for_prerequisites(db, task):
            continue
        if (any(host.get(db, "tasks", tid)["status"] != "DONE" for tid in task["dependencies"])
                and not _reply_to_open_question(db, order, task, reply_to)):
            continue
        if not interactive(db, task):
            continue
        node = host.get(db, "responsibility_nodes", task["node_id"])
        if node["status"] == "ACTIVE":
            yield {"task_id": task["task_id"], "node_id": task["node_id"], "title": task["title"],
                   "mission": node["description"], "status": task["status"]}


def escalate(db, thread, kind, reason):
    cid, pid = thread["collaboration_id"], thread["project_id"]
    decision = db.insert("decisions", Decision(project_id=pid, decision_type="APPROVAL",
        requested_action={"type": kind, "collaboration_id": cid}, reason=reason))
    change = {"status": "ESCALATED", "decision_id": decision["decision_id"]}
    db.update("collaborations", cid, change)
    host.emit(db, pid, "COLLABORATION_ESCALATED", {"collaboration_id": cid, **change})
    return {"collaboration_id": cid, **change}


def refresh_threads(db, task):
    """Leave recovered work open. Escalate a lost peer once, without inferring adoption."""
    pending = False
    for thread in db.list("collaborations", "project_id", task["project_id"]):
        if thread["status"] == "OPEN" and task["task_id"] in thread.get("participant_task_ids", []):
            peers = [host.get(db, "tasks", tid) for tid in thread["participant_task_ids"] if tid != task["task_id"]]
            waits = [_peer_wait(db, t) for t in peers]
            unanswered = ("EVIDENCE", "RECONCILING", "STALE_REWORK")
            if "UNAVAILABLE" in waits or any(
                    (t["status"] not in ("READY", "IN_PROGRESS") and wait not in unanswered and wait != "RETRY")
                    or not interactive(db, t) or host.get(db, "responsibility_nodes", t["node_id"])["status"] != "ACTIVE"
                    for t, wait in zip(peers, waits)):
                escalate(db, thread, "COLLABORATION_PEER_UNAVAILABLE", "Direct clarification lost a participant")
            elif any(wait in unanswered for wait in waits):
                # An unanswered question is neither a decision nor agreement.
                cid = thread["collaboration_id"]
                db.update("collaborations", cid, {"status": "UNANSWERED"})
                host.emit(db, task["project_id"], "COLLABORATION_UNANSWERED", {"collaboration_id": cid})
            else:
                pending = True
    return pending


def require_closed_threads(db, task):
    if refresh_threads(db, task):
        raise HTTPException(409, "direct clarification still open")


@router.post("/attempts/{attempt_id}/peers")
def peers(attempt_id: str, body: Directory):
    db = Store()
    with db.transaction():
        host.locked(db)
        order = governance.active(db, attempt_id, body)["order"]
        return {"items": [item for item in directory(db, order) if body.responsibility.casefold()
                          in (item["title"] + " " + item["mission"]).casefold()]}


def authorized_version(db, order, artifact_id):
    refs = list(order["upstream_artifacts"])
    recipient = host.get(db, "tasks", order["task_id"])
    if not handoff_scope.selection_only(recipient):
        refs.extend(m["attachment"] for m in db.list("collaboration_messages", "recipient_task_id", order["task_id"])
                    if m.get("attachment") and m["project_id"] == order["project_id"])
    ref = next((r for r in refs if r["artifact_id"] == artifact_id), None)
    if not ref:
        raise HTTPException(403, "no authorized handoff to this task")
    source, item, data = governance.reviewed(db, artifact_id, order["project_id"])
    # A previous conversation cannot add an older version of a designated original.
    if (not handoff_scope.permits(source, item["name"], order["task_id"])
            or item["name"] in source.get("exclusive_outputs", {}) and ref not in order["upstream_artifacts"]):
        raise HTTPException(403, "no authorized handoff to this task")
    if any(item[key] != ref[key] for key in ("name", "sha256", "version")):
        raise HTTPException(409, "handoff changed")
    return item, data


def reference(item):
    return {k: item[k] for k in ("artifact_id", "logical_artifact_id", "name", "sha256", "version",
                                  "supersedes", "attempt_id") if k in item}


def pin(db, order, item):
    record = db.get("host_work_orders", order["attempt_id"])
    inputs = record.get("inputs", [])
    family = item.get("logical_artifact_id", item["artifact_id"])
    for old in inputs:
        if old["logical_artifact_id"] == family:
            if old["artifact_id"] != item["artifact_id"]:
                raise HTTPException(409, "this attempt already consumed another version")
            return old
    receipt = {**reference(item), "logical_artifact_id": family, "consumed_at": now().isoformat(),
               "review_id": db.get("attempts", item["attempt_id"])["review_id"]}
    db.update("host_work_orders", order["attempt_id"], {"inputs": [*inputs, receipt]})
    host.emit(db, order["project_id"], "ARTIFACT_CONSUMED", {"consumer": order["attempt_id"], **receipt})
    return receipt


@router.post("/attempts/{attempt_id}/consume")
def consume(attempt_id: str, body: Consume):
    db = Store()
    with db.transaction():
        host.locked(db)
        record = governance.active(db, attempt_id, body)
        order = record["order"]
        host_dispatch.require_claimed_seat(db, host.get(db, "tasks", order["task_id"]),
                                          body.identity.model_dump(mode="json"), record)
        item, data = authorized_version(db, order, body.artifact_id)
        return {**pin(db, order, item), "content": data.decode("utf-8")}


def revisions(db, order, submissions):
    """Allocate only after validating the complete batch, before writing any files."""
    changes, seen = [], set()
    for submission in submissions:
        if not submission.supersedes:
            changes.append({})
            continue
        old, _ = authorized_version(db, order, submission.supersedes)
        family = old.get("logical_artifact_id", old["artifact_id"])
        if (family in seen or submission.name != old["name"]
                or hashlib.sha256(submission.content.encode()).hexdigest() == old["sha256"]):
            raise HTTPException(409, "revision must retain its name and change content exactly once")
        seen.add(family)
        versions = db.list("artifacts", "logical_artifact_id", family)
        for item in versions:
            if item.get("supersedes") != submission.supersedes:
                continue
            attempt = db.get("attempts", item["attempt_id"])
            if attempt["status"] != "SUBMITTED":
                continue
            review = attempt.get("review_id")
            if not review or db.get("reviews", review)["conclusion"] == "PASSED":
                raise HTTPException(409, "predecessor already has a pending or accepted successor")
        pin(db, order, old)
        version = 1 + max([int(old["version"]), *(int(item["version"]) for item in versions)])
        changes.append({"logical_artifact_id": family, "version": str(version), "supersedes": submission.supersedes})
    return changes


def public_message(message):
    return {key: value for key, value in message.items() if key not in ("dedupe_key", "fingerprint")}


@router.post("/attempts/{attempt_id}/send")
def send(attempt_id: str, body: Send):
    db = Store()
    with db.transaction():
        host.locked(db)
        order = governance.active(db, attempt_id, body)["order"]
        sender, pid = order["task_id"], order["project_id"]
        payload = body.model_dump(exclude=set(governance.Lease.model_fields))
        host.reject_secret(payload)
        key = "direct:" + host.fingerprint([attempt_id, body.client_message_id])
        existing = db.list("collaboration_messages", "dedupe_key", key)
        if existing:
            if existing[0]["fingerprint"] != host.fingerprint(payload):
                raise HTTPException(409, "message key conflict")
            return public_message(existing[0])
        reply_to = body.collaboration_id if not body.topic and body.artifact_id is None else None
        peer = next((p for p in directory(db, order, reply_to=reply_to)
                     if p["task_id"] == body.recipient_task_id), None)
        if not peer:
            raise HTTPException(403, "not an active project peer")
        if bool(body.topic) == bool(body.collaboration_id):
            raise HTTPException(422, "supply either a new topic or a previous collaboration")
        attachment = None
        if body.artifact_id:
            item, _ = authorized_version(db, order, body.artifact_id)
            recipient = host.get(db, "tasks", peer["task_id"])
            source = host.get(db, "attempts", item["attempt_id"])
            parent = host.get(db, "tasks", source["task_id"])
            selected = recipient.get("reviewed_inputs") or {}
            # A named conditional input is not permission to create a new recipient.
            # Existing ordinary dependencies and unrelated files retain their rights.
            if (not handoff_scope.permits(parent, item["name"], peer["task_id"])
                    or (host.get(db, "tasks", sender).get("start_conditions")
                        and source["task_id"] not in recipient["dependencies"])):
                raise HTTPException(403, "attachment is outside the recipient's reviewed inputs")
            if handoff_scope.selection_only(recipient):
                if (selected.get(source["task_id"]) != item["name"] or parent["status"] != "DONE"
                        or not parent["attempt_ids"] or parent["attempt_ids"][-1] != item["attempt_id"]):
                    raise HTTPException(403, "attachment is outside the recipient's reviewed inputs")
            attachment = reference(item)
        pair = [sender, peer["task_id"]]
        if body.topic:
            thread = db.insert("collaborations", {
                "project_id": pid, "topic": body.topic, "status": "OPEN", "initiator_task_id": sender,
                "origin_attempt_id": attempt_id, "participant_task_ids": pair, "trace_id": new_id(),
                "participant_node_ids": [order["node_id"], peer["node_id"]], "common_owner_id": "project-root",
                "max_rounds": 4, "max_messages_per_participant": 2, "message_count": 0})
            host.emit(db, pid, "COLLABORATION_OPENED", {"collaboration_id": thread["collaboration_id"]})
        else:
            thread = host.get(db, "collaborations", body.collaboration_id)
            if thread["project_id"] != pid or set(thread.get("participant_task_ids", [])) != set(pair):
                raise HTTPException(403, "not a participant")
        if thread["status"] != "OPEN":
            raise HTTPException(409, "collaboration not open")
        cid = thread["collaboration_id"]
        sent = sum(m["sender_task_id"] == sender for m in db.list("collaboration_messages", "collaboration_id", cid))
        if sent >= thread["max_messages_per_participant"] or thread["message_count"] >= thread["max_rounds"]:
            return escalate(db, thread, "COLLABORATION_LIMIT", "Direct clarification reached its limit")
        message = db.insert("collaboration_messages", {
            "collaboration_id": cid, "trace_id": thread["trace_id"], "project_id": pid,
            "sender_node_id": order["node_id"], "sender_task_id": sender, "sender_attempt_id": attempt_id,
            "recipient_task_id": peer["task_id"], "read_at": None, "topic": thread["topic"],
            "client_message_id": body.client_message_id, "content": body.content, "attachment": attachment,
            "dedupe_key": key, "fingerprint": host.fingerprint(payload), "side_effects": False})
        db.update("collaborations", cid, {"message_count": thread["message_count"] + 1})
        host.emit(db, pid, "COLLABORATION_MESSAGE", {"collaboration_id": cid, "message_id": message["message_id"],
                                                    "recipient_task_id": peer["task_id"]})
        return public_message(message)


@router.post("/attempts/{attempt_id}/inbox")
def inbox(attempt_id: str, body: governance.Lease):
    db = Store()
    with db.transaction():
        host.locked(db)
        order = governance.active(db, attempt_id, body)["order"]
        return {key: [public_message(m) for m in db.list("collaboration_messages", field, order["task_id"])
                      if m["project_id"] == order["project_id"]]
                for key, field in (("received", "recipient_task_id"), ("sent", "sender_task_id"))}


@router.post("/attempts/{attempt_id}/ack")
def acknowledge(attempt_id: str, body: Ack):
    db = Store()
    with db.transaction():
        host.locked(db)
        order = governance.active(db, attempt_id, body)["order"]
        m = host.get(db, "collaboration_messages", body.message_id)
        if m.get("recipient_task_id") != order["task_id"] or m["project_id"] != order["project_id"]:
            raise HTTPException(403, "not the recipient")
        if not m["read_at"]:
            m = db.update("collaboration_messages", body.message_id,
                          {"read_at": now().isoformat(), "read_by": attempt_id})
            host.emit(db, order["project_id"], "COLLABORATION_READ", {"message_id": body.message_id,
                                                                     "attempt_id": attempt_id})
        return public_message(m)


def adoption_reference(db, order, cid, ref):
    """Read receipts follow the task, but consumption must belong to this attempt."""
    if set(ref) != {"message_id", "artifact_id"} or not all(isinstance(v, str) and v for v in ref.values()):
        raise HTTPException(409, "expected one message and artifact reference")
    message = host.get(db, "collaboration_messages", ref["message_id"])
    inputs = host.get(db, "host_work_orders", order["attempt_id"]).get("inputs", [])
    if (message["collaboration_id"] != cid or message["recipient_task_id"] != order["task_id"]
            or message["project_id"] != order["project_id"] or not message.get("read_at")
            or host.get(db, "attempts", message["read_by"])["task_id"] != order["task_id"]
            or (message.get("attachment") or {}).get("artifact_id") != ref["artifact_id"]
            or not any(item["artifact_id"] == ref["artifact_id"] for item in inputs)):
        raise HTTPException(409, "adoption requires an acknowledged and consumed attachment")
    authorized_version(db, order, ref["artifact_id"])
    return json.dumps(ref, sort_keys=True, separators=(",", ":"))


@router.post("/attempts/{attempt_id}/resolve")
def resolve(attempt_id: str, body: Resolution):
    db = Store()
    with db.transaction():
        host.locked(db)
        order = governance.active(db, attempt_id, body)["order"]
        host.reject_secret(body.adoption)
        thread = host.get(db, "collaborations", body.collaboration_id)
        if thread.get("initiator_task_id") != order["task_id"] or thread["project_id"] != order["project_id"]:
            raise HTTPException(403, "only the initiating responsibility may close")
        if (thread["status"] == "RESOLVED" and "adoption_kind" not in thread
                and thread["adoption"] == body.adoption):
            return thread
        messages = db.list("collaboration_messages", "collaboration_id", body.collaboration_id)
        incoming = [m for m in messages if m["recipient_task_id"] == order["task_id"] and m["attachment"]]
        kind, adoption = "TEXT", body.adoption
        if isinstance(adoption, dict):
            if set(adoption) == {"decline_attachments"} and incoming:
                kind, adoption = "DECLINED", adoption["decline_attachments"]
            else:
                kind = "ATTACHMENT"
                adoption = adoption_reference(db, order, body.collaboration_id, adoption)
        elif incoming:
            raise HTTPException(409, "cite a consumed attachment or explicitly decline the attachments")
        if len(adoption) > 1500 or not adoption.strip():
            raise HTTPException(422, "expected a short adoption record")
        if (thread["status"] == "RESOLVED" and thread["adoption"] == adoption
                and thread.get("adoption_kind") == kind):
            return thread
        if thread["status"] != "OPEN":
            raise HTTPException(409, "collaboration not open")
        if not any(m["sender_task_id"] != order["task_id"] or m["read_at"] and m["attachment"] for m in messages):
            raise HTTPException(409, "awaiting a reply or acknowledged handoff")
        change = {"closed_by": attempt_id, "status": "RESOLVED", "adoption": adoption, "adoption_kind": kind,
                  "resolved_at": now().isoformat()}
        host.emit(db, order["project_id"], "COLLABORATION_RESOLVED",
                  {"collaboration_id": body.collaboration_id, "attempt_id": attempt_id})
        return db.update("collaborations", body.collaboration_id, change)
