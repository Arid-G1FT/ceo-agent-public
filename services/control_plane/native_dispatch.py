"""Choose a ready private turn. The scheduler owns no seat and cannot supply an answer."""
from services.control_plane import native_execution, native_receipt, native_reconnect, planning, workbench_roles
from services.control_plane.host_common import fingerprint, get
from services.control_plane.planning import delegation, delivery, require


def ticket(state):
    work = state["engineering"]
    return work["receipt"]["digest"] + ":" + str(state["version"])


def eligible(state):
    if delegation.branches(state):
        return True
    from .planning.staffing import managed_solo_stamp
    signed = state["engineering"].get("receipt", {}).get("managed_solo")
    return bool(signed and signed == managed_solo_stamp(state))


def active(db, state):
    work = state["engineering"]
    receipt = work.get("receipt", {})
    require(state["stage"] == "ACTIVE" and not state["pending"] and eligible(state)
            and receipt.get("method") == "WINDOWS_HELLO" and receipt["project_id"] == state["project_id"]
            and receipt.get("action") == "approve" and receipt.get("stage") == "ACTIVE"
            and receipt.get("expires_at") == state["spec"]["expires_at"] and receipt.get("proposal") == state["proposal"]
            and receipt["decision"] == state["approval"] == state["decision"] == state["activation"]["decision"]
            and receipt["scope"] == work["scope"] and receipt.get("iteration") == work.get("iteration")
            and get(db, "projects", state["project_id"])["status"] == "ACTIVE",
            "current approved managed dispatch scope required", 403)
    planning.live(db, state)


def verify_approval(db, state):
    """Require the original event for this exact project, authorization, decision and receipt."""
    delivery.reviewed(db, state)
    receipt = state["engineering"]["receipt"]
    if receipt.get("managed_solo"):
        # Reconstruct the exact displayed owner consent, including the optional automation grant.
        require(eligible(state), "managed solo scope changed", 403)
        native_reconnect._approved(db, state)
    require(any(e["event_type"] == "PLANNING_APPROVED"
                and e["payload"].get("authorization") == state["authorization"]
                and e["payload"].get("decision") == state["approval"]
                and e["payload"].get("receipt") == receipt["digest"]
                for e in native_receipt._events(db, state["project_id"])), "missing original approval event", 403)


def choices(state, orders):
    """A project question occupies the whole round. A local question occupies only its order."""
    for message in state["engineering"].get("messages", {}).values():
        if not message["task_id"] and message["status"] != "CLOSED":
            actor = message["sender"] if message["status"] == "ANSWERED" else message["target"]
            yield actor, None, message
            return
    # Preserve the leads' signed order within each priority. Drain conversations,
    # reviews and live leases before opening another lease.
    priority = {"SUBMITTED": 1, "REWORK_REQUESTED": 1, "RUNNING": 2, "CLAIMED": 2,
                "RETURNED": 3, "DISPATCHED": 4}
    eligible = [o for o in orders if o["phase"] in priority and not o["hold"] and not o["waiting_for"]]
    for order in sorted(eligible, key=lambda o: 0 if o["questions"] else priority[o["phase"]]):
        # Never reintroduce excluded orders or their unanswered questions after selection.
        # A private command choosing its own task still has to pass _turn's specialty gate.
        yield native_execution._scoped_turn(state, [order], order["task_id"])


def _stalled(work, tid, actor):
    """Allow one correction. Repeated failures or identical non-progress must not starve other lanes."""
    record = work.get("autonomy")
    if not record:
        return False
    last = None
    for turn in reversed(work.get("execution", [])[record.get("resume_index", record["start_index"]):]):
        if turn.get("dispatch", {}).get("task") != tid or turn["actor"] != actor:
            continue
        if last is not None:
            return (turn["status"] == last["status"] == "REJECTED"
                    or (turn.get("action") in ("heartbeat", "files") and turn.get("reply") == last.get("reply")))
        last = turn
    return False


def select(db, state, orders):
    people = native_reconnect.roles(state)
    reserved = {workbench_roles.OWNER: "OWNER", people["lead"]: "ROOT"}
    waiting = []
    for actor, order, message in choices(state, orders):
        tid = (message or order)["task_id"]
        if actor in reserved:
            waiting.append({"task": tid, "reason": reserved[actor]})
            continue
        if _stalled(state["engineering"], tid, actor):
            waiting.append({"task": tid, "reason": "NO_PROGRESS"})
            continue
        _, remaining = native_execution._capacity(db, state, order, actor)
        if remaining is not None and remaining <= 0:
            waiting.append({"task": tid, "reason": "BUDGET"})
            continue
        return (actor, order, message), waiting
    if not waiting:
        waiting = [{"task": o["task_id"], "reason": "HELD" if o["hold"] else o["phase"]}
                   for o in orders if o["phase"] not in ("DONE", "CANCELLED")]
    return None, waiting


def advance(db, state, team, key, *, run=None):
    active(db, state)
    work = state["engineering"]
    if record := work.get("autonomy"):
        require(record["mode"] == "RUNNING" and record["id"] == run, "managed dispatch already active")
    else:
        verify_approval(db, state)
    require(key, "approval and current version required", 422)
    stamp = fingerprint([state["project_id"], state["authorization"], key])
    for turn in reversed(work.get("execution", [])):
        if turn.get("dispatch", {}).get("stamp") == stamp:
            return {"duplicate": turn["key"], "status": turn["status"], "notice": planning.NOTICE}
    require(key == ticket(state), "stale dispatch request", 409)
    from . import native_direct_meter, native_parallel
    direct = native_direct_meter.is_dsh(team)
    held = native_parallel.held(state)
    require(held is not None and (not held or not direct and run and callable(getattr(team.client, "turn_many", None))),
            "pending execution needs reconciliation", 403)
    if held:
        native_receipt.history(db, state)
    board = workbench_roles.board(db, state["project_id"], current_roles(state)["lead"])
    if held:
        batch = native_parallel.select(db, state, board["orders"], held_rows=held)
        if not batch:
            return {"status":"WAITING", "waiting":[{"task":t["task"],"reason":"ORIGINAL_REQUEST_PENDING"} for t in held],
                    "notice":planning.NOTICE}
        dispatch = dict(stamp=stamp, mode="AUTO", run=run, approval=work["receipt"]["digest"],
                        version=state["version"], held=sorted(t["key"] for t in held))
        return native_parallel.run(db, state, team, batch, dispatch)
    choice, waiting = select(db, state, board["orders"])
    if not choice:
        return {"status": "WAITING", "waiting": waiting, "notice": planning.NOTICE}
    actor, order, message = choice
    dispatch = {"stamp": stamp, "task": (message or order)["task_id"], "mode": "READY",
                "approval": work["receipt"]["digest"], "version": state["version"]}
    if run:
        dispatch.update(mode="AUTO", run=run)
    # Only the independently approved specialty lanes can supply a concurrent wave.
    if not direct and run and delegation.branches(state) and callable(getattr(team.client, "turn_many", None)):
        from . import native_parallel
        batch = native_parallel.select(db, state, board["orders"])
        if batch:
            return native_parallel.run(db, state, team, batch, dispatch)
    return native_execution.execute(db, state, team, actor, order, message, dispatch=dispatch)


def current_roles(state):
    from .native_reconnect import roles
    return roles(state)
