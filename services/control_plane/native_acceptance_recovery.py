"""A single interrupted close at the first, text-only professional acceptance gate."""
from datetime import datetime

from services.control_plane import native_execution, native_files, native_receipt, native_reconnect, workbench_roles
from services.control_plane import native_development_recovery as development
from services.control_plane.host_common import fingerprint, get
from services.control_plane.native_worker_recovery import _tree, archive as worker_archive
from services.control_plane.planning import delegation, delivery, participant, require, uncapped


def _question(db, state, tid, aid, ticket):
    work = state["engineering"]
    pending = [m for m in work["messages"].values() if m["status"] != "CLOSED"]
    require(len(pending) == 1, "one pending gate question required", 403)
    msg = pending[0]
    mid, actor, root = msg["id"], msg["sender"], state["spec"]["lead"]
    require(set(msg) == {"id", "sender", "target", "text", "task_id", "created_at", "status",
                         "ack_at", "answer_at", "answer"} and work["messages"][mid] == msg
            and msg["status"] == "ANSWERED" and msg["answer"].strip() and msg["task_id"] == tid
            and msg["target"] == root and actor == state["bindings"][tid]["handoff"]["receiver"] != root,
            "not an answered coordinator question", 403)
    names = workbench_roles.roster(state)
    ask = work["execution"][-2]
    original = {k: msg[k] for k in ("id", "sender", "target", "text", "task_id", "created_at")}
    require(ask["status"] == "APPLIED" and ask["action"] == "ask" and ask["task"] == tid
            and ask["attempt"] == aid and ask["actor"] == actor and ask["result"] == {"question": mid}
            and ask["reply"] == fingerprint(dict(action="ask", target=names[root], text=msg["text"]))
            and any(item["receipt"] == dict(original, status="RECORDED") for item in work["message_keys"].values()),
            "unverified original gate question", 403)
    packet = native_execution._prompt(state, names, actor, msg)
    require(uncapped(state) and ticket.keys() == {"key", "actor", "node", "task", "attempt",
            "at", "status", "prompt", "reserved"} and ticket["status"] == "RESERVED"
            and ticket["task"] is ticket["attempt"] is ticket["node"] is None and ticket["actor"] == actor
            and ticket["reserved"] == state["spec"]["budget"]["max_call_tokens"] > 0
            and ticket["prompt"] == fingerprint(dict(packet, tokens_left=None)),
            "changed closing reservation", 403)
    trail, last = [], None
    for event in native_receipt._events(db, state["project_id"]):
        payload = event["payload"]
        last = payload
        if payload.get("record") == mid:
            require(event["event_type"] == "WORKBENCH_UPDATED" and payload["authorization"] == state["authorization"],
                    "foreign question event", 403)
            trail.append((payload["operation"], event["created_at"]))
    require([op for op, _ in trail] == ["ask", "ack", "answer"]
            and last["operation"] == "reserve" and last["key"] == ticket["key"] and last["receipt"] == fingerprint(ticket),
            "changed closing event history", 403)
    times = [datetime.fromisoformat(s) for s in (ask["at"], msg["created_at"], trail[0][1], ask["settled_at"],
             msg["ack_at"], trail[1][1], msg["answer_at"], trail[2][1], ticket["at"])]
    require(times == sorted(times), "out of order gate question", 403)
    return mid


def _previous(db, state, timeline, *, archived=None):
    from .native_mission_recovery import validate
    work = state["engineering"]
    old = work["execution_link"]
    previous = work["development_history"]["link"]
    require(old.get("development_recovery") and old.get("worker_recovery") and old.get("prior_interruption")
            and old["interrupted_review"] and not old["expired"] and "development_return" not in work
            and "acceptance_history" not in work and not old.get("acceptance_recovery")
            and "prior_stage" in work["development_history"]
            and all(r["actor"] == actor and r["declaration"] == fingerprint(participant(db, actor))
                    for r, actor in zip(old["roles"], old["actors"], strict=True))
            and all(e["actor"] in old["actors"] for e in work["execution"][old["turns"]:]),
            "not the original acceptance checkpoint", 403)
    native_reconnect._check_chain(db, state, old, previous)
    validate(db, state, old, timeline=timeline, archived=archived)


def _deliveries(db, state, tasks, plan, assignments, timeline):
    work = state["engineering"]
    previous = development.former(state, "development_history")
    earlier = development.former(previous, "development_history")
    source = development.former(earlier, "dispatch_history")
    managers = {a for t in state["bindings"] if t not in work["delegated"] for a in tasks[t]["attempt_ids"]}
    source["engineering"]["started"] = {a: work["started"][a] for a in managers}
    attempts = _tree(db, source, tasks, plan, assignments, timeline)
    active = work["execution_link"]
    first = previous["engineering"]["execution_link"]
    initial = earlier["engineering"]["execution_link"]
    first_claims = {x["attempt"] for x in earlier["engineering"]["execution"]
                    if x["status"] == "APPLIED" and x["action"] == "claim"}
    for tid, info in work["delegated"].items():
        if info["kind"] != "worker":
            continue
        task = tasks[tid]
        ids = task["attempt_ids"]
        require(task["status"] == "DONE" and ids and tid in active["frozen"]
                and len(set(ids)) == len(ids) and attempts.isdisjoint(ids)
                and set(ids) == {a["attempt_id"] for a in db.list("attempts", "task_id", tid)}
                == {a["attempt_id"] for a in db.list("host_work_orders", "task_id", tid)},
                "unfinished or changed development order", 403)
        attempts.update(ids)
        for number, aid in enumerate(ids, 1):
            origin = earlier if aid in first_claims else previous
            if aid in first["expired"]:
                require(number < len(ids) and aid in first_claims and first["expired"][aid] == tid
                        and [k for k, _ in timeline[aid]] == ["claim", "start"], "changed retired claim", 403)
                delivery.verify_order(get(db, "host_work_orders", aid)["order"], origin["bindings"][tid])
                continue
            judge = initial if aid in first_claims and aid != first["interrupted_review"]["attempt"] else first
            if aid == active["interrupted_review"]["attempt"]:
                require(number == len(ids) and tid == active["interrupted_review"]["task"],
                        "unreviewed last original", 403)
                judge = active
            original = dict(origin, engineering=dict(origin["engineering"], execution=work["execution"]))
            native_receipt.reviewed_attempt(db, original, task, aid, timeline[aid], number, judge["actors"][-1],
                                           accepted=number == len(ids))
        _, sealed = delegation._sealed(db, state, task, "kernel-files.json")
        files, _ = native_files.verify_files(db, state, tid, ids[-1])
        require(files == sealed and set(files) == set(task["charter_spec"]["write"]), "changed signed files", 403)
    development._workspace(state, tasks, development._writes(work, tasks))
    return attempts


def checkpoint(db, state, plan, assignments, tasks, prior):
    from .native_mission_recovery import _expired
    work = state["engineering"]
    last = work["execution"][-1]
    timeline = native_receipt.history(db, state, checkpoint=True, interrupted=last)
    _previous(db, state, timeline)
    active = work["execution_link"]
    require(all(not native_execution._pending(e) for e in work["execution"][:-1])
            and len([e for e in work["execution"] if e["status"] == "OUTCOME_UNKNOWN"]) == 2,
            "other unsettled activity", 403)
    expired = {}
    for tid, info in work["delegated"].items():
        if info["kind"] == "worker":
            continue
        task = tasks[tid]
        ids = task["attempt_ids"]
        require(set(ids) == {a["attempt_id"] for a in db.list("attempts", "task_id", tid)}
                == {a["attempt_id"] for a in db.list("host_work_orders", "task_id", tid)} and not task["charter_spec"]["write"],
                "unexpected acceptance attempt", 403)
        if not ids:
            require(task["status"] == "READY", "gate not ready", 403)
            continue
        require(info["kind"] == "acceptance" and tid == work["acceptance_orders"][info["branch"]]
                and len(ids) == 1 and not expired and tid not in active["frozen"]
                and all(tasks[t]["status"] == "DONE" for t in task["dependencies"]),
                "only the first text acceptance can resume", 403)
        aid = ids[0]
        _expired(db, state, task, get(db, "attempts", aid), timeline[aid])
        _question(db, state, tid, aid, last)
        expired[aid] = tid
    require(len(expired) == 1, "no expired text gate", 403)
    attempts = _deliveries(db, state, tasks, plan, assignments, timeline)
    require(attempts.isdisjoint(expired) and attempts | set(expired) == work["started"].keys()
            == timeline.keys() - {a for t in prior for a in tasks[t]["attempt_ids"]}, "unaccounted gate history", 403)
    return expired


def archive(state):
    return dict(worker_archive(state), ledger=fingerprint(state["engineering"]["execution"]))


def details(state, shown):
    work = state["engineering"]
    old = work["execution_link"]
    [mid] = [k for k, m in work["messages"].items() if m["status"] == "ANSWERED"]
    frozen = [r["task_id"] for r in shown["orders"] if r["completed"]]
    shown.update(development_recovery=True, acceptance_recovery=True, archive=fingerprint(archive(state)),
                 frozen=frozen, orders_done=len(frozen), interrupted_close=work["execution"][-1],
                 answered_message=mid, pending_questions=1, isolated_reviews=[
                     {k: t[k] for k in ("key", "task", "reserved")}
                     for t in (old["prior_interruption"], old["interrupted_review"])])


def validate_archive(db, state, link, *, archived=None, timeline=None):
    work = state["engineering"]
    history = work["acceptance_history"]
    old = history["link"]
    ticket = link["interrupted_close"]
    require(link["archive"] == fingerprint(history) and old["digest"] == link["previous"]
            and link["worker_recovery"] and link["development_recovery"] and len(link["expired"]) == 1
            and len(history["bindings"]) == len(link["orders"]) == len(state["bindings"])
            and set(link["frozen"]) == set(old["frozen"]) and len(link["frozen"]) == link["orders_done"]
            and link["orders_done"] == old["orders_done"] + 1, "changed acceptance history", 403)
    ledger = work["execution"][:link["turns"]]
    require(ledger[-1] == dict(ticket, status="OUTCOME_UNKNOWN", charged=ticket["reserved"])
            and fingerprint([*ledger[:-1], ticket]) == history["ledger"], "changed acceptance reservation", 403)
    previous = development.former(state, "acceptance_history")
    previous["engineering"]["execution"] = ledger
    if timeline is None:
        timeline = native_receipt.history(db, state)
    _previous(db, previous, timeline, archived=archived)
    mapping = dict(zip(old["actors"], link["actors"], strict=True))
    for tid, binding in history["bindings"].items():
        current = state["bindings"][tid]
        if tid in link["frozen"]:
            task = archived if archived and archived["task_id"] == tid else get(db, "tasks", tid)
            require(current == binding and task["status"] == "DONE",
                    "original accepted order changed", 403)
        else:
            handed = binding["handoff"]
            info = handed["delegation"]
            require(info["kind"] in ("acceptance", "integration")
                    and current["handoff"] == dict(handed, receiver=mapping[handed["receiver"]],
                        delegation=dict(info, manager=mapping[info["manager"]])), "gate assignment changed", 403)
        if tid in work["delegated"]:
            require(current["handoff"]["delegation"] == work["delegated"][tid], "changed gate scope", 403)
    [(aid, tid)] = link["expired"].items()
    attempt = get(db, "attempts", aid)
    order = get(db, "host_work_orders", aid)["order"]
    [msg] = [m for m in history["messages"] if m["status"] != "CLOSED"]
    require(msg["id"] == link["answered_message"] and msg["status"] == "ANSWERED" and msg["target"] == state["spec"]["lead"]
            and msg["id"] not in work["messages"] and tid == msg["task_id"] == attempt["task_id"] == order["task_id"]
            and ticket["actor"] == msg["sender"] == attempt["capability_id"] == history["bindings"][tid]["handoff"]["receiver"]
            and get(db, "tasks", tid)["attempt_ids"][0] == aid and attempt["status"] == "CANCELLED"
            and attempt["fencing_token"] != order["fencing_token"] and not attempt["lease_expires_at"]
            and not attempt["review_id"] and not attempt["artifact_ids"] and not attempt["evidence_ids"],
            "retired gate claim or unanswered confirmation changed", 403)
