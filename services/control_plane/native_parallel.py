"""Bounded waves of independent, already-approved native Worker orders. No model impersonation."""
from pathlib import PureWindowsPath
import sqlite3

from fastapi import HTTPException
from . import governance, native_dispatch, native_execution, native_files
from .host_common import get
from .planning import delegation, require


LIMIT = 3


def graph(deps):
    """Check the complete signed order graph, including dependencies crossing specialties."""
    ancestors, visiting = {}, set()

    def collect(tid):
        require(tid in deps and tid not in visiting, "cyclic or foreign native order dependency", 403)
        if tid not in ancestors:
            visiting.add(tid)
            parents = set(deps[tid])
            require(len(parents) == len(deps[tid]), "duplicate order dependency", 403)
            ancestors[tid] = parents | {d for p in parents for d in collect(p)}
            visiting.remove(tid)
        return ancestors[tid]

    for tid in deps:
        collect(tid)
    return ancestors


def _paths(paths):
    out = []
    for value in paths:
        parts = governance.safe_parts(value)
        require(not any(p.startswith(".") or "~" in p for p in parts), "ambiguous native output path", 403)
        out.append(PureWindowsPath(*parts))
    return out


def conflicts(left, right):
    return any(a.is_relative_to(b) or b.is_relative_to(a) for a in _paths(left) for b in _paths(right))


def held(state):
    """Only an original, lane-local reservation may be isolated. All other failures stay project-blocking."""
    work = state["engineering"]
    pending = [t for t in work.get("execution", []) if native_execution._pending(t)]
    run = work.get("autonomy") or {}
    if not pending:
        return []
    if run.get("mode") != "RUNNING" or len(pending) >= LIMIT:
        return None
    for t in pending:
        d = t.get("dispatch") or {}
        tid = t.get("task")
        if not (t["status"] == "RESERVED" and not t.get("conflict") and not t.get("failure") and
                tid and d.get("batch") and d.get("task") == tid and d.get("original_attempt") == t.get("attempt")
                and d.get("mode") == "AUTO" and d.get("run") == run["id"] and
                d.get("approval") == work["receipt"]["digest"] and delegation.assignment(state,tid).get("kind") == "worker"
                and state["bindings"].get(tid,{}).get("handoff",{}).get("receiver") == t["actor"]):
            return None
    return pending


def booking_allowed(state, actor, order, dispatch, wave):
    work = state["engineering"]
    pending = [t for t in work.get("execution", []) if native_execution._pending(t)]
    if not pending:
        return not (dispatch or {}).get("held")
    if not wave or not order or len(pending) >= LIMIT or any(
            t["actor"] == actor or t["task"] == order["task_id"] for t in pending):
        return False
    old = [t for t in pending if t.get("dispatch",{}).get("batch") != wave]
    if not old:
        return not dispatch.get("held")
    # Re-check inside the reservation transaction, not merely during scheduling.
    return (held(state) is not None and dispatch.get("batch") == wave and dispatch.get("mode") == "AUTO"
            and dispatch.get("approval") == work["receipt"]["digest"] and
            dispatch.get("run") == work["autonomy"]["id"] and dispatch.get("held") == sorted(t["key"] for t in old))


def select(db, state, orders, *, held_rows=()):
    denied_ids = {t["task"] for t in held_rows}
    denied_actors = {t["actor"] for t in held_rows}
    eligible = [o for o in orders if o["task_id"] not in denied_ids and o["receiver"] not in denied_actors]
    first, _ = native_dispatch.select(db, state, eligible)
    if not first or first[2] or not first[1] or first[1].get("kind") != "worker":
        return []
    tasks = {row["task_id"]: get(db, "tasks", row["task_id"]) for row in orders}
    require(all(task["project_id"] == state["project_id"] for task in tasks.values()),
            "foreign native order", 403)
    ancestors = graph({tid: task["dependencies"] for tid, task in tasks.items()})
    declared = []
    for order in orders:
        if order.get("kind") == "worker" and order["phase"] not in ("DONE", "CANCELLED"):
            tid = order["task_id"]
            paths = tasks[tid]["charter_spec"]["write"]
            require(all(not conflicts(paths, prior_paths) for prior_paths in declared),
                    "overlapping live Worker write authority", 403)
            declared.append(paths)
    work = state["engineering"]
    simulated = {**state, "engineering": {**work, "execution": list(work.get("execution", []))}}
    batch, actors, ids, writes = [], set(), set(), []
    for actor, row, message in native_dispatch.choices(state, eligible):
        if not row or message or row.get("kind") != "worker" or actor != row["receiver"] or actor in actors:
            continue
        tid = row["task_id"]
        if row["phase"] not in ("DISPATCHED", "CLAIMED", "RUNNING", "RETURNED") or row["hold"] or row["waiting_for"]:
            continue
        task = tasks[tid]
        if (ancestors[tid] & denied_ids or any(tid in ancestors[h] for h in denied_ids)
                or any(tasks[p]["status"] != "DONE" for p in ancestors[tid])
                or any(tid in ancestors[other] or other in ancestors[tid] for other in ids)
                or native_dispatch._stalled(state["engineering"], tid, actor)):
            continue
        charter = task["charter_spec"]
        # Heavy/local commands, integration, project-wide copies and unsupported tools run serially.
        if (set(charter.get("tools") or []) - {"text", "files"} or charter.get("network") != "deny"
                or delegation.assignment(state, tid)["kind"] != "worker" or not charter["write"]):
            continue
        if (not work.get("snapshot") and native_files.assignment(db, state, tid)) or conflicts(charter["write"], writes):
            continue
        node, remaining = native_execution._capacity(db, simulated, row, actor)
        if remaining is not None and remaining <= 0:
            continue
        reservation = state["spec"]["budget"]["max_call_tokens"]
        simulated["engineering"]["execution"].append({"node": node, "reserved": reservation if remaining is None
                                                           else min(reservation, remaining)})
        actors.add(actor)
        ids.add(tid)
        writes.extend(charter["write"])
        batch.append((actor, row))
        if len(batch) == LIMIT - len(held_rows):
            break
    # Never reorder a pending non-batchable priority action just to construct a wave.
    return batch if len(batch) >= (1 if held_rows else 2) and batch[0] == first[:2] else []

def recheck(db, before, current, ticket, row, expected_version):
    """Apply only a still-current order in the same owner-approved wave, under its original lease."""
    from . import workbench_roles as roles
    from .native_execution import _task
    work = current["engineering"]
    run = work.get("autonomy") or {}
    require(current["authorization"] == before["authorization"] and current["version"] == expected_version
            and work["receipt"] == before["engineering"]["receipt"] and run.get("mode") == "RUNNING"
            and run.get("id") == ticket["dispatch"]["run"] and run["revision"] == before["engineering"]["autonomy"]["revision"]
            and ticket in work["execution"],
            "batch scope or approval changed", 403)
    native_dispatch.active(db, current)
    task = get(db, "tasks", row["task_id"])
    require(roles._order(db, current, task) == row, "worker order changed during native turn", 403)
    _task(db, current, row)


def run(db, state, team, batch, dispatch):
    from . import native_direct_meter, planning
    require(not native_direct_meter.is_dsh(team), "external Alpha turns must be metered serially", 403)
    from .host_common import fingerprint, locked
    normal = native_execution
    pid = state["project_id"]
    wave = fingerprint([dispatch["stamp"], [(a, row["task_id"]) for a, row in batch]])
    lanes = []
    tracked = (team.client.receipt_origin() if callable(getattr(team.client,"turn_many_tracked",None))
               and callable(getattr(team.client,"receipt_origin",None)) else None)
    for actor, row in batch:
        own = {**dispatch, "batch": wave, "task": row["task_id"], "original_attempt": row["attempt_id"]}
        if tracked:
            own["original_broker"] = tracked
        thread, packet = normal.prepare(db, state, team, actor, row, None, own)
        lanes.append((actor, row, own, thread, packet))
    require(len({lane[3] for lane in lanes}) == len(lanes), "duplicate provider seat", 403)
    tickets = []
    with db.transaction():
        locked(db)
        curr = get(db, "planning_cases", pid)
        require(curr["version"] == state["version"], "changed work before wave", 409)
        for actor, row, own, thread, packet in lanes:
            tickets.append(normal._book(db, curr, actor, row, packet, dispatch=own, wave=wave))
            curr = get(db, "planning_cases", pid)
        expected = curr["version"]
    # No project/SQLite write lock is held across model calls. An RPC failure is UNKNOWN.
    try:
        calls = [(thread,packet) for _,_,_,thread,packet in lanes]
        if tracked:
            from .native_late_receipt import subject
            keys = [subject(pid,state["authorization"],sid,ticket) for (sid,_),ticket in zip(calls,tickets,strict=True)]
            outcomes = team.client.turn_many_tracked(calls,keys)
        else:
            outcomes = team.client.turn_many(calls)
        require(isinstance(outcomes, tuple) and len(outcomes) == len(lanes)
                and all(isinstance(o, tuple) and len(o) == 2 and o[0] == lane[3]
                        for o, lane in zip(outcomes, lanes, strict=True)), "invalid batch response", 503)
    except (OSError, HTTPException, TypeError, ValueError):
        return {"status": "RECONCILE", "batch": wave, "notice": planning.NOTICE,
                "orders": [{"status": "RESERVED", "key": t["key"], "task": t["task"]} for t in tickets]}
    from collections import Counter
    refs = Counter(x.usage.ref for _, x in outcomes if getattr(x, "usage", None))
    result = []
    for (actor, row, own, thread, packet), ticket, (_, response) in zip(lanes, tickets, outcomes, strict=True):
        if response is None or (getattr(response, "usage", None) and refs[response.usage.ref] != 1):
            result.append({"key": ticket["key"], "status": "RESERVED", "task": row["task_id"]})
            continue
        # Serialize local mutations, re-read authorization, refuse stale replies, preserve all bookings.
        try:
            curr = get(db, "planning_cases", pid)
            revision = curr["version"]
            value = normal.settle(db, state, team, actor, row, None, thread, packet, ticket,
                                  response, expected_version=expected)
            if revision == expected:
                expected = get(db, "planning_cases", pid)["version"]
            result.append(value)
        except (sqlite3.Error, OSError, HTTPException):
            # A commit/write may already have happened: never replay the call or its side effects.
            # Independent returned seats still have their own reservation and revision checks.
            result.append({"key": ticket["key"], "status": "RECONCILE", "task": row["task_id"]})
    statuses = {entry["status"] for entry in result}
    status = "RECONCILE" if any(normal._pending(r) for r in result) else (
        next(iter(statuses)) if len(statuses) == 1 else "PARTIAL")
    return {"status": status, "batch": wave, "orders": result, "notice": planning.NOTICE}

def correlated_log(ledger, events):
    """Accept interleaved reservations only within one bounded group; never pair by list position."""
    from .host_common import fingerprint
    by_key = {row["key"]: row for row in ledger}
    pairs, active = {}, set()
    for event in events:
        key = event["key"]
        require(key in by_key, "foreign execution event", 403)
        row = by_key[key]
        if event["operation"] == "reserve":
            require(key not in pairs, "duplicate execution booking", 403)
            if active:
                dispatch = row.get("dispatch", {})
                mode = dispatch.get("batch")
                prior = sorted(k for k in active if by_key[k].get("dispatch",{}).get("batch") != mode)
                require(mode and len(active) < LIMIT and dispatch.get("held", []) == prior and all(
                    by_key[k]["actor"] != row["actor"] and by_key[k]["task"] != row["task"]
                    for k in active) and all(
                    by_key[k].get("dispatch",{}).get("batch") and dispatch.get("mode") == "AUTO"
                    and dispatch.get("approval") and dispatch.get("run") and
                    all(dispatch[f] == by_key[k]["dispatch"].get(f) for f in ("mode","approval","run"))
                    for k in prior), "unauthorized overlapping reservation", 403)
            else:
                require(not row.get("dispatch",{}).get("held"), "inactive held reservation", 403)
            pairs[key] = [event, None]
            active.add(key)
        else:
            require(key in active and pairs[key][0]["authorization"] == event["authorization"],
                    "execution settled twice or under foreign approval", 403)
            pairs[key][1] = event
            active.remove(key)
    require(list(pairs) == list(by_key), "changed reservation order", 403)
    for row in ledger:
        if row.get("dispatch", {}).get("batch"):
            booking = {k: row[k] for k in ("key", "actor", "node", "task", "at", "prompt", "reserved", "dispatch")}
            booking.update(attempt=row["dispatch"]["original_attempt"], status="RESERVED")
            require(fingerprint(booking) == pairs[row["key"]][0]["receipt"], "changed wave reservation", 403)
    return list(pairs.values())
