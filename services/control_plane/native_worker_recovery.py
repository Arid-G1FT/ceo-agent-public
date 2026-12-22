"""Owner-confirmed execution seats after all splits, before any delegated claim.

The completed assignments stay with the original authors. Only the unpublished
execution authority for untouched child orders can move, once, on the same tree.
"""
from fastapi import HTTPException

from services.control_plane import governance, native_receipt, native_reconnect, planning
from services.control_plane.host_common import fingerprint, get
from services.control_plane.planning import delegation, delivery, iteration, participant, require


def archive(state):
    work = state["engineering"]
    outgoing = set(native_reconnect.current(state)["actors"][1:])
    return {"link": work.get("execution_link"), "bindings": state["bindings"], "requests": work.get("requests", {}),
            "messages": [m for m in work.get("messages", {}).values()
                         if m["sender"] in outgoing or m["target"] in outgoing]}


def validate_archive(db, state, link):
    work = state["engineering"]
    history = work["dispatch_history"]
    old = history["link"] or work["succession"]
    children = work["delegated"]
    require(link["archive"] == fingerprint(history) and not link["expired"]
            and len(link["orders"]) == len(history["bindings"]) == len(state["bindings"])
            and link["orders_done"] == len(delegation.branches(state))
            and len(children) + link["orders_done"] == len(link["orders"])
            and old["digest"] == link["previous"] and old["build"] == link["prior_build"]
            and not old.get("worker_recovery"), "changed original dispatch", 403)
    mapping = dict(zip(old["actors"], link["actors"], strict=True))
    for tid, record in history["bindings"].items():
        current = state["bindings"][tid]
        before = record["handoff"]
        if tid not in children:
            require(current == record and "delegation" not in before and get(db, "tasks", tid)["status"] == "DONE",
                    "accepted author changed", 403)
            continue
        original = before["delegation"]
        info = dict(original, manager=mapping[original["manager"]])
        require(children[tid] == info and current["handoff"] ==
                dict(before, delegation=info, receiver=mapping[before["receiver"]]),
                "changed delegated responsibility", 403)


def _attempts(db, state, task, timeline, reviewer):
    work, tid = state["engineering"], task["task_id"]
    link = work.get("execution_link", {})
    ids = task["attempt_ids"]
    require(ids and len(set(ids)) == len(ids) and set(ids) ==
            {a["attempt_id"] for a in db.list("attempts", "task_id", tid)} ==
            {o["attempt_id"] for o in db.list("host_work_orders", "task_id", tid)},
            "unaccounted manager attempts", 403)
    for number, aid in enumerate(ids, 1):
        attempt = get(db, "attempts", aid)
        origin, judge = state, reviewer
        if link and attempt["capability_id"] == work["initial_bindings"][tid]["handoff"]["receiver"]:
            require(number < len(ids), "assignment was not accepted on the active channel", 403)
            origin = dict(state, bindings=work["initial_bindings"])
            judge = state["spec"]["reviewer"]
            if aid in link["expired"]:
                require(number == 1 and [name for name, _ in timeline[aid]] == ["claim", "start"],
                        "inconsistent cancelled claim", 403)
                delivery.verify_order(get(db, "host_work_orders", aid)["order"], origin["bindings"][tid])
                continue
        native_receipt.reviewed_attempt(db, origin, task, aid, timeline[aid], number, judge,
                                       accepted=number == len(ids))


def _tree(db, state, tasks, plan, assignments, timeline):
    work, bound = state["engineering"], state["bindings"]
    active = native_reconnect.current(state)
    lanes, gates = delegation.branches(state), work["acceptance_orders"]
    children, attempts = set(work["delegated"]), set()
    roots = [t["task_id"] for t in state["activation"]["tasks"][:len(lanes)]]
    mapping = dict(zip(work["succession"]["actors"], active["actors"], strict=True))
    require(bound.keys() == set(roots) | children and children.isdisjoint(roots)
            and gates.keys() == {b["key"] for b in lanes}, "incomplete delegation", 403)
    missions = {task.key: tid for tid, task in zip(roots, plan.tasks, strict=True)}
    for task in plan.tasks:
        parent = missions[task.key]
        lead = mapping[assignments[task.key]["receiver"]]
        lane = next(b for b in lanes if b["key"] == task.key)
        order = tasks[parent]
        handoff = dict(assignments[task.key], decision=state["decision"], version=1, receiver=lead)
        require(lane["manager"] == lead and bound[parent]["handoff"] == handoff
                and order["status"] == "DONE" and not order["dependencies"]
                and not order["charter_spec"]["write"] and order["charter_spec"]["tools"] == ["text"],
                "unverified manager order", 403)
        _attempts(db, state, order, timeline, active["actors"][-1])
        require(attempts.isdisjoint(order["attempt_ids"]), "reused manager attempt", 403)
        attempts.update(order["attempt_ids"])
        split, artifact = delegation._split(db, state, parent, lead)
        gate = gates[task.key]
        metadata = dict(branch=task.key, manager=lead, parent_task=parent, artifact=artifact)
        require(gate in children and work["delegated"][gate] == dict(metadata, kind="acceptance")
                and bound[gate]["handoff"]["directions"] == handoff["directions"], "wrong approval gate", 403)
        children.remove(gate)
        slots = {}
        for item, tid in zip(split, tasks[gate]["dependencies"], strict=True):
            require(tid in children and work["delegated"][tid] == dict(metadata, kind="worker", slot=item["slot"])
                    and bound[tid]["handoff"]["directions"] == handoff["directions"]
                    and tasks[tid]["title"] == item["title"] and tasks[tid]["dependencies"] ==
                    [parent, *(slots[k] for k in item["after"])], "changed worker graph", 403)
            children.remove(tid)
            slots[item["slot"]] = tid
    require(len(children) == 1 and attempts == work["started"].keys(), "incomplete assignment history", 403)
    join = children.pop()
    require(work["delegated"][join] == dict(kind="integration", manager=lanes[0]["manager"],
            parent_task=missions[lanes[0]["key"]])
            and tasks[join]["dependencies"] == [gates[lane["key"]] for lane in lanes]
            and bound[join]["handoff"]["directions"] == list(delivery.checked(db, state)["decisions"]),
            "changed integration responsibility", 403)
    return attempts


def checkpoint(db, team, state, plan, assignments, tasks, prior):
    """Historical evidence only. No old build may issue a new operation."""
    try:
        work, bound = state["engineering"], state["bindings"]
        original, old = work["succession"], native_reconnect.current(state)
        development = any(tasks[k]["attempt_ids"] for k in work["delegated"])
        require(team.launch_ref != old["launch_ref"]
                and bool(old.get("development_recovery")) == ("development_history" in work)
                and (development or "development_history" not in work)
                and all(r["actor"] == actor and r["declaration"] == fingerprint(participant(db, actor))
                        for r, actor in zip(old["roles"], old["actors"], strict=True)),
                "prior execution changed", 403)
        if development:
            require(not work.get("requests") and state == get(db, "planning_cases", team.pid),
                    "changed development case", 403)
        elif work.get("execution_link"):
            from .native_mission_recovery import validate
            native_reconnect._check_chain(db, state, old, original)
            validate(db, state, old)
        else:
            require("initial_bindings" not in work, "missing prior execution link", 403)
        grant = work["receipt"]
        require(grant["proofs"].keys() == {a for b in work["iteration"]["branches"] for a in b["workers"]},
                "missing initial worker proof", 403)
        for actor, stamp in grant["proofs"].items():
            proof = governance.proof_for(db, participant(db, actor))
            require(proof and proof["build"] == grant["build"] and fingerprint(proof) == stamp
                    and proof["verified"] == grant["control_reports"][actor]["verified"],
                    "initial worker proof withdrawn", 403)
        if not development:
            require("dispatch_history" not in work and not old.get("worker_recovery")
                    and all(m["status"] == "CLOSED" for m in work.get("messages", {}).values())
                    and all(t["actor"] in (original if i < old.get("turns", 0) else old)["actors"]
                            for i, t in enumerate(work["execution"])), "unrecognized execution seat", 403)
        # A reminder proves no action by the assignee. Retire only authentic, unfulfilled requests.
        from .workbench_roles import OWNER
        for tid, record in work.get("requests", {}).items():
            require(tid in work["delegated"] and record["task_id"] == tid and record["status"] == "CLAIM_REQUESTED"
                    and record["sender"] in (OWNER, state["spec"]["lead"])
                    and record["target"] == bound[tid]["handoff"]["receiver"]
                    and all(tasks[t]["status"] == "DONE" for t in tasks[tid]["dependencies"])
                    and any(entry["receipt"] == record for entry in work["message_keys"].values()),
                    "invalid claim reminder", 403)
        activation = state["activation"]
        require(activation["decision"] == state["approval"] == state["decision"]
                and [t["task_id"] for t in activation["tasks"]] == list(bound),
                "activation changed", 403)
        for initial in activation["tasks"]:
            tid = initial["task_id"]
            task, handoff = tasks[tid], bound[tid]["handoff"]
            require(task["project_id"] == state["project_id"] and handoff["decision"] == state["decision"]
                    and delivery.task_stamp(db, task, handoff) == bound[tid]["stamp"] ==
                    delivery.task_stamp(db, initial, handoff)
                    and get(db, "responsibility_nodes", task["node_id"])["status"] == "ACTIVE",
                    "changed dispatched order", 403)
            if tid in work["delegated"]:
                require(handoff["handoff"] == task["description"], "changed assignment", 403)
                if not development:
                    require(task["status"] == "READY" and not task["attempt_ids"]
                            and not db.list("attempts", "task_id", tid) and not db.list("host_work_orders", "task_id", tid),
                            "development already started", 403)
                if work["delegated"][tid]["kind"] != "worker":
                    require(task["charter_spec"] == governance.Charter(tools=["text"], harness="codex").model_dump(),
                            "unexpected acceptance authority", 403)
            delegation.verify(db, state, task)
        if development:
            if old.get("acceptance_recovery"):
                from .native_correction import checkpoint as correct
                return correct(db, state, plan, assignments, tasks, prior)
            if old.get("prior_interruption"):
                from .native_acceptance_recovery import checkpoint as resume_gate
                return resume_gate(db, state, plan, assignments, tasks, prior)
            from .native_development_recovery import checkpoint as resume_work
            return resume_work(db, state, plan, assignments, tasks, prior)
        timeline = native_receipt.history(db, state, checkpoint=True)
        attempts = _tree(db, state, tasks, plan, assignments, timeline)
        require(attempts == timeline.keys() - {a for t in prior for a in tasks[t]["attempt_ids"]},
                "unaccounted native turn", 403)
        iteration._unused_workspace(team.pid, work["iteration"]["workspace"], [tasks[t] for t in prior])
        return {}
    except (KeyError, ValueError, TypeError, StopIteration, IndexError, AttributeError, OSError):
        raise HTTPException(403, "incomplete original dispatch") from None
