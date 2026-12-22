"""Project-local route, read view, and deduplicated worker receipts; never approves work."""
import re
from typing import Literal

from pydantic import Field

from services.control_plane.host_common import emit, fingerprint, get, reject_secret
from . import participant, require
from .contracts import Key, Text
from .drafts import Project

ID = re.compile(r"^[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}$")


class Note(Project):
    task_id: Key
    source_ref: Key
    kind: Literal["PROGRESS", "BLOCKER", "DELIVERY", "CHANGE_REQUEST"]
    summary: Text = Field(max_length=500)


def contact(db, actor):
    identity = participant(db, actor)["identity"]
    native_id = identity["provider_session_id"]
    if identity["harness"] == "codex" and ID.fullmatch(native_id):
        return "codex://threads/" + native_id + "?hostId=local"
    return None


def _bindings(state):
    return {**state["bindings"], **(state.get("continuation") or {}).get("bindings", {})}


def channel(db, state, actor):
    from .continuation import enabled
    enabled(db)
    participant(db, actor)
    lead = state["spec"]["lead"]
    allowed = {tid for tid, item in _bindings(state).items()
               if actor == lead or actor == item["handoff"]["receiver"]}
    require(allowed or actor == lead, "project channel is not assigned to this actor", 403)
    pid = state["project_id"]
    tasks = [t for t in db.list("tasks", "project_id", pid) if t["task_id"] in allowed]
    return {"project_id": pid, "lead_contact": contact(db, lead), "delivery": "PROJECT_RECORD_ONLY",
            "artifacts": [{"artifact_id": row["artifact_id"], "task_id": row["task_id"], "name": row["name"],
                           "sha256": row["sha256"]}
                          for row in db.list("artifacts", "project_id", pid) if row.get("task_id") in allowed],
            "orders": [{"task_id": t["task_id"], "title": t["title"], "status": t["status"],
                        "worker_contact": contact(db, _bindings(state)[t["task_id"]]["handoff"]["receiver"])}
                       for t in tasks],
            "notes": [n for n in state.get("channel_notes", {}).values() if n["task_id"] in allowed]}


def note(db, state, actor, item):
    from . import persist
    from .continuation import enabled
    enabled(db)
    participant(db, actor)
    task_id, pid = item.task_id, state["project_id"]
    task = get(db, "tasks", task_id)
    bound = _bindings(state).get(task_id)
    require(task["project_id"] == pid and bound and actor in (state["spec"]["lead"], bound["handoff"]["receiver"]),
            "task is not assigned to this channel actor", 403)
    require(not state["revoked"] and state["stage"] != "ARCHIVED", "channel archived", 403)
    data = {"task_id": task_id, "source_ref": item.source_ref, "kind": item.kind,
            "summary": item.summary, "record_only": True}
    reject_secret(data)
    key = fingerprint([actor, item.source_ref, task_id])
    notes = state.setdefault("channel_notes", {})
    if key in notes:
        require(notes[key] == data, "channel note idempotency conflict")
        return {"note_id": key, "delivery": "PROJECT_RECORD_ONLY"}
    require(len(notes) < 300, "project channel capacity reached")
    notes[key] = data
    # The event exposes no transcript and is not sent to root or external tools.
    persist(db, state, "PROJECT_CHANNEL_NOTE_RECORDED", task_id=task_id, note_id=key, kind=item.kind)
    return {"note_id": key, "delivery": "PROJECT_RECORD_ONLY"}
