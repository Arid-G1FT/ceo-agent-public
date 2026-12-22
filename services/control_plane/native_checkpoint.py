"""Live desktop checkpoint. Never accepted from a request, a file or a persisted identifier."""
from . import native_planning, native_receipt, planning, workbench_roles
from .host_common import fingerprint, get
from .planning import delivery, iteration, require


def capture(db, team):
    state = native_planning.verify(db, team)
    tasks, attempts = quiescent(db, team.pid, state)
    return {"stamp": fingerprint([team.desktop.sha, state, tasks, attempts]),
            "actors": list(team.actors), "launch_ref": team.launch_ref}


def quiescent(db, pid, state):
    work = state["engineering"]
    planning.live(db, state)
    require(work.get("iteration") and state["stage"] == "ACTIVE" and not state["pending"] and not state["holds"]
            and get(db, "projects", pid)["status"] == "ACTIVE"
            and work.get("receipt", {}).get("method") == "WINDOWS_HELLO"
            and all(m["status"] == "CLOSED" for m in work.get("messages", {}).values()),
            "approved quiescent iteration required")
    tasks = {t["task_id"]: t for t in db.list("tasks", "project_id", pid)}
    previous = iteration.previous_tasks(state)
    require(set(tasks) == previous | state["bindings"].keys() and previous.isdisjoint(state["bindings"])
            and all(tasks[k]["status"] == "DONE" for k in previous), "unaccounted orders", 403)
    attempts = {}
    for tid, binding in state["bindings"].items():
        task = tasks[tid]
        phase = workbench_roles._order(db, state, task)["phase"]
        require(phase in ("DONE", "DISPATCHED", "DEPENDENCY", "RETURNED"), "quiescent orders required")
        delivery.authority(db, task, binding["handoff"]["receiver"])
        for aid in task["attempt_ids"]:
            attempt = get(db, "attempts", aid)
            link = native_receipt.execution_channel(work, tid, attempt_id=aid)
            retired = (link.get("mission_recovery") and link["expired"].get(aid) == tid
                       and attempt["status"] == "CANCELLED" and not attempt.get("review_id"))
            require(attempt["task_id"] == tid and (retired or (
                attempt["status"] == "SUBMITTED" and attempt.get("review_id"))), "unsettled attempt", 403)
            attempts[aid] = attempt
    if work.get("execution"):
        native_receipt.history(db, state, checkpoint=True)
    return tasks, attempts


def restore(db, team, client, snap):
    """Only a still-live supervisor can supply the original verified transport and snapshot."""
    team.client, team.launch_ref, team.actors = client, snap["launch_ref"], snap["actors"]
    try:
        require(capture(db, team) == snap, "restart checkpoint changed", 403)
    except Exception:
        team.client, team.actors = None, []
        raise
