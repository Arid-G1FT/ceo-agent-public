"""Owner-verified development checkpoint and a narrowly scoped subsequent interrupted review."""
from datetime import datetime
import hashlib
import json

from services.control_plane import governance, native_files, native_receipt, native_reconnect, native_worker_recovery
from services.control_plane.host_common import fingerprint, get
from services.control_plane.planning import delegation, delivery, participant, require


def former(state, name):
    """Read the original tree as it stood under one earlier set of bindings."""
    work = dict(state["engineering"])
    history = work.pop(name)
    if name == "development_history":
        work.pop("development_return", None)
        work["execution"] = work["execution"][:work["execution_link"]["turns"]]
        if "prior_stage" in history:
            stage = history["prior_stage"]
            require(stage.keys() <= {"development_history", "development_return"}
                    and "prior_stage" not in stage["development_history"], "invalid prior stage", 403)
            work.update(stage)
    if history["link"]:
        work["execution_link"] = history["link"]
    else:
        work.pop("execution_link")
    bindings = history["bindings"]
    work["delegated"] = {k: bindings[k]["handoff"]["delegation"] for k in work["delegated"]}
    return dict(state, bindings=bindings, engineering=work)


def verify_previous(db, state, timeline=None, *, archived=None):
    from .native_mission_recovery import validate
    work = state["engineering"]
    if history := work.get("development_history"):
        old = native_reconnect.current(state)
        before = history["link"] or work["succession"]
        require(old.get("development_recovery") and old.get("interrupted_review")
                and "prior_stage" not in history and timeline is not None,
                "not an eligible preceding review", 403)
        native_reconnect._check_chain(db, state, old, before)
        validate(db, state, old, timeline=timeline, archived=archived)
        require(all(r["actor"] == actor and r["declaration"] == fingerprint(participant(db, actor))
                    for r, actor in zip(old["roles"], old["actors"], strict=True))
                and all(e["actor"] in old["actors"] for e in work["execution"][old["turns"]:]),
                "changed previous execution team", 403)
        return
    before = work["succession"]
    history = work.get("dispatch_history")
    if history and history["link"]:
        original = former(state, "dispatch_history")
        native_reconnect._check_chain(db, original, history["link"], before)
        validate(db, original, history["link"])
        before = history["link"]
    old = native_reconnect.current(state)
    if old.get("mission_recovery"):
        native_reconnect._check_chain(db, state, old, before)
        validate(db, state, old)
    require(bool(history) == bool(old.get("worker_recovery")) and not old.get("development_recovery"),
            "invalid prior development link", 403)
    for channel in (before, old):
        require(all(r["actor"] == actor and r["declaration"] == fingerprint(participant(db, actor))
                    for r, actor in zip(channel["roles"], channel["actors"], strict=True)),
                "prior seat declaration changed", 403)
    for i, entry in enumerate(work["execution"]):
        live = old if i >= old.get("turns", 0) else before if i >= before.get("turns", 0) else work["succession"]
        require(entry["actor"] in live["actors"], "foreign development turn", 403)


def _workspace(state, tasks, written):
    """Check actual bytes, even for unfinished files that have no submission manifest yet."""
    work = state["engineering"]
    it = work["iteration"]
    prefix = it["workspace"]
    roots = list(it["sources"]) + [prefix]
    policy = {"project_id": state["project_id"], "charter": {"rules": {"tools": ["files"], "read": roots}}}
    expected = dict(it["sources"])
    for path, record in written.items():
        require(path.startswith(prefix + "/") and path in tasks[record["task"]]["charter_spec"]["write"]
                and path not in expected, "outside approved work tree", 403)
        expected[path] = record["sha256"]
    # Check intermediate directories with the same Windows reparse-point guard used for real reads.
    root = governance.workspace_destination(policy, "read", prefix + "/check.txt").parent
    allowed = {root}
    for path, digest in expected.items():
        dest = governance.workspace_destination(policy, "read", path)
        require(dest.is_file() and dest.stat().st_size <= 800000
                and hashlib.sha256(dest.read_bytes()).hexdigest() == digest, "source or draft changed", 403)
        if path in written:
            allowed.add(dest)
            allowed.update(p for p in dest.parents if p.is_relative_to(root))
    require(all(child in allowed for d in allowed if d.is_dir() for child in d.iterdir()),
            "unknown development file", 403)


def _writes(work, tasks):
    files = {}
    for t in work["execution"]:
        if t["status"] != "APPLIED" or t.get("action") != "files":
            continue
        tid, aid = t["task"], t["attempt"]
        require(aid in tasks[tid]["attempt_ids"] and work["delegated"][tid]["kind"] == "worker",
                "foreign file turn", 403)
        for path, digest in t["result"]["written"].items():
            require(files.get(path, {}).get("task", tid) == tid, "conflicting writer", 403)
            files[path] = dict(task=tid, actor=t["actor"], attempt=aid, sha256=digest)
    return files


def _questions(db, state, expired):
    from .workbench_roles import OWNER
    work, bindings = state["engineering"], state["bindings"]
    questions = {}
    events = {}
    for event in native_receipt._events(db, state["project_id"]):
        detail = event["payload"]
        if (event["event_type"] == "WORKBENCH_UPDATED" and detail.get("record")
                and detail.get("authorization") == state["authorization"]
                and detail.get("operation") in ("ask", "ack", "answer", "close")):
            events.setdefault(detail["record"], []).append((detail["operation"], datetime.fromisoformat(event["created_at"])))
    for mid, m in work.get("messages", {}).items():
        tid = m["task_id"]
        if m["status"] == "CLOSED" and (tid not in expired.values() or m["target"] != OWNER):
            continue
        require(tid in expired.values() and m["status"] in ("CLOSED", "RECORDED")
                and mid == m["id"] and m["target"] == OWNER and m["sender"] == bindings[tid]["handoff"]["receiver"],
                "unsettled question on another order", 403)
        asks = [t for t in work["execution"] if t.get("action") == "ask" and t["status"] == "APPLIED"
                and t["result"].get("question") == mid]
        original = {k: m[k] for k in ("id", "sender", "target", "text", "task_id", "created_at")}
        original["status"] = "RECORDED"
        require(len(asks) == 1 and asks[0]["task"] == tid and asks[0]["actor"] == m["sender"]
                and asks[0]["reply"] == fingerprint(dict(action="ask", target="机主", text=m["text"]))
                and any(entry["receipt"] == original for entry in work["message_keys"].values()),
                "unverified question", 403)
        steps = events.get(mid, [])
        expected = ["ask", "ack", "answer", "close"] if m["status"] == "CLOSED" else ["ask"]
        require([op for op, _ in steps] == expected, "incomplete owner question history", 403)
        times = [dt for (_, event_time), field in zip(steps, ("created_at", "ack_at", "answer_at", "close_at"))
                 for dt in (datetime.fromisoformat(m[field]), event_time)]
        require(times == sorted(times) and datetime.fromisoformat(asks[0]["at"]) <= times[0]
                and times[1] <= datetime.fromisoformat(asks[0]["settled_at"]), "invalid question timeline", 403)
        if m["status"] == "CLOSED":
            # Before message IDs in close receipts, the serialized native turn must span the exact close event.
            closes = [t for t in work["execution"] if t.get("action") == "close" and t["status"] == "APPLIED"
                      and t["actor"] == m["sender"] and datetime.fromisoformat(t["at"]) <= times[-2]
                      and datetime.fromisoformat(t["settled_at"]) >= times[-1]]
            require(m["answer"].strip() and len(closes) == 1 and closes[0]["result"].get("message_id", mid) == mid
                    and closes[0]["reply"] == fingerprint(dict(action="close")), "missing owner clarification", 403)
        else:
            require(m == original, "unresolved question changed", 403)
        questions[mid] = m
    return questions


def _first_page_refetch(db, state, task, attempt, reads, ticket):
    """Prove an interrupted refetch, not an initial blank review or an unknown write."""
    from . import native_execution, native_review_context, workbench_roles
    from .planning import uncapped

    require(len(reads) >= 2 and reads[-2]["action"] == "more" and reads[-1]["action"] == "reread",
            "no acknowledged page before reread", 403)
    more, reset = reads[-2:]
    stamp = more["result"].get("review_page", {})
    requested = reset["result"]
    require(isinstance(stamp, dict) and type(stamp.get("page")) is int and stamp["page"] >= 1
            and more["reply"] == fingerprint({"action": "more"})
            and reset["reply"] == fingerprint({"action": "reread"})
            and more["settled_at"] <= reset["at"] <= reset["settled_at"] <= ticket["at"],
            "unverified reread request", 403)

    # No transport call, new action, model turn or guessed reply. Rebuild exactly the
    # reserved first-page prompt from independently verified originals and current scope.
    actor = ticket["actor"]
    row = workbench_roles._order(db, state, task)
    original = workbench_roles._original_record(db, state, task, attempt)
    packet = native_execution._prompt(state, workbench_roles.roster(state), actor, None)
    packet.update(native_execution._order_context(db, state, task, row))
    native_execution._review_packet(db, state, actor, row, packet, original)
    # history(checkpoint=True) authenticated ticket as the final reservation. Replay only
    # the ledger prefix that prepare() saw, never the RESERVED row or a supplied reason.
    native_review_context.apply_retry(packet, state["engineering"]["execution"][:-1], actor, row, None)
    ctx = packet.get("review_context", {})
    require(ctx.get("id") and ctx.get("original") and ctx["page"] == 1 and original.get("more")
            and stamp.get("context") == requested.get("reread") == ctx["id"]
            and stamp.get("original") == ctx["original"] and more["result"].get("read")
            and requested.get("from_page") == stamp["page"] + 1
            and ticket["prompt"] == fingerprint(dict(packet, tokens_left=None if uncapped(state) else ticket["reserved"])),
            "interrupted prompt is not this verified first-page reread", 403)


def _interrupted(db, state, tasks, timeline, ticket):
    """The only exception is a last, read-only review with no decision and intact complete originals."""
    work = state["engineering"]
    tid, aid = ticket["task"], ticket["attempt"]
    task = tasks[tid]
    old = native_reconnect.current(state)
    require(ticket["actor"] == old["actors"][-1] and ticket["node"] is None
            and set(ticket) == {"key", "actor", "node", "task", "attempt", "at", "status", "prompt", "reserved"}
            and ticket["status"] == "RESERVED" and ticket["reserved"] > 0
            and task["status"] == "UNVERIFIED" and task["attempt_ids"][-1] == aid
            and work["delegated"][tid]["kind"] == "worker" and aid not in work.get("returns", {})
            and not db.list("reviews", "attempt_id", aid) and not db.list("host_reviews", "response.attempt_id", aid),
            "not an interrupted independent review", 403)
    attempt = get(db, "attempts", aid)
    require(not attempt["review_id"] and attempt["status"] == "SUBMITTED", "already reviewed", 403)
    native_receipt._attempt(db, state, task, attempt, timeline[aid], len(task["attempt_ids"]))
    reads = [t for t in work["execution"] if t.get("attempt") == aid and t["actor"] == ticket["actor"]
             and t["status"] == "APPLIED"]
    require(reads and all(t["action"] in ("more", "reread") and t["task"] == tid for t in reads)
            and reads[-1]["settled_at"] <= ticket["at"], "not a paginated review", 403)
    files, page = native_files.verify_files(db, state, tid, aid)
    originals = {r["name"]: governance.host_artifact_bytes(r, attempt, task)
                 for r in (get(db, "artifacts", key) for key in attempt["artifact_ids"])}
    if reads[-1]["action"] == "reread":
        _first_page_refetch(db, state, task, attempt, reads, ticket)
    else:
        require(page["page"] > 1, "not a paginated review", 403)
    require(page["excerpts"] and files == json.loads(originals["kernel-files.json"])
            and set(files) == set(task["charter_spec"]["write"]), "incomplete review original", 403)


def _last_review(state, tasks, ticket):
    """Allow one more checkpoint only for a different, final Worker submission. No running lease."""
    work = state["engineering"]
    active = work["execution_link"]
    prior = active.get("interrupted_review")
    require(prior and ticket and prior["key"] != ticket["key"] and prior["task"] != ticket["task"]
            and ticket["task"] not in active["frozen"] and ticket["task"] not in active["expired"].values()
            and all(m["status"] == "CLOSED" for m in work.get("messages", {}).values())
            and all((tasks[k]["status"] == ("UNVERIFIED" if k == ticket["task"] else "DONE"))
                    if d["kind"] == "worker" else (tasks[k]["status"] == "READY" and not tasks[k]["attempt_ids"])
                    for k, d in work["delegated"].items()), "not a final interrupted worker review", 403)


def checkpoint(db, state, plan, assignments, tasks, prior):
    from .native_mission_recovery import _expired
    work = state["engineering"]
    old = native_reconnect.current(state)
    log = work["execution"]
    interrupted = log[-1] if log[-1]["status"] == "RESERVED" else None
    timeline = native_receipt.history(db, state, checkpoint=True, interrupted=interrupted)
    verify_previous(db, state, timeline)
    earlier = None
    prior_claims = set()
    if "development_history" in work:
        _last_review(state, tasks, interrupted)
        earlier = former(state, "development_history")
        prior_claims = {t["attempt"] for t in earlier["engineering"]["execution"]
                        if t.get("action") == "claim" and t["status"] == "APPLIED"}
    source = earlier or state
    if "dispatch_history" in work:
        source = former(source, "dispatch_history")
    managers = {aid for tid in state["bindings"] if tid not in work["delegated"] for aid in tasks[tid]["attempt_ids"]}
    started = {aid: work["started"][aid] for aid in managers}
    source = dict(source, engineering=dict(source["engineering"], started=started))
    attempts = native_worker_recovery._tree(db, source, tasks, plan, assignments, timeline)
    if interrupted:
        _interrupted(db, state, tasks, timeline, interrupted)
    expired = {}
    for tid, info in work["delegated"].items():
        task = tasks[tid]
        ids = task["attempt_ids"]
        require(len(ids) == len(set(ids)) and attempts.isdisjoint(ids) and set(ids) ==
                {a["attempt_id"] for a in db.list("attempts", "task_id", tid)} ==
                {a["attempt_id"] for a in db.list("host_work_orders", "task_id", tid)},
                "unaccounted child attempt", 403)
        attempts.update(ids)
        if not ids:
            require(task["status"] == "READY", "missing child history", 403)
            continue
        require(info["kind"] == "worker" and all(tasks[d]["status"] == "DONE" for d in task["dependencies"])
                and (task["status"] in ("DONE", "IN_PROGRESS") or interrupted and interrupted["task"] == tid),
                "unsettled child order", 403)
        for number, aid in enumerate(ids, 1):
            last = number == len(ids)
            attempt = get(db, "attempts", aid)
            origin, reviewer = state, old["actors"][-1]
            if aid in prior_claims:
                origin = earlier
                if aid != old["interrupted_review"]["attempt"]:
                    reviewer = native_reconnect.current(earlier)["actors"][-1]
                else:
                    origin = dict(earlier, engineering=dict(earlier["engineering"], execution=log))
            actor = origin["bindings"][tid]["handoff"]["receiver"]
            require(attempt["capability_id"] == actor and all(t["actor"] == actor and t["task"] == tid
                    for t in log if t["attempt"] == aid and t.get("action") == "files"), "changed file author", 403)
            if earlier and aid in old["expired"]:
                require(not last and old["expired"][aid] == tid and aid in prior_claims
                        and [name for name, _ in timeline[aid]] == ["claim", "start"],
                        "changed retired attempt", 403)
                delivery.verify_order(get(db, "host_work_orders", aid)["order"], origin["bindings"][tid])
                continue
            if last and task["status"] == "IN_PROGRESS":
                _expired(db, state, task, attempt, timeline[aid], worker=True)
                expired[aid] = tid
            elif not interrupted or aid != interrupted["attempt"]:
                native_receipt.reviewed_attempt(db, origin, task, aid, timeline[aid], number, reviewer, accepted=last)
        if task["status"] == "DONE":
            _, sealed = delegation._sealed(db, state, task, "kernel-files.json")
            files, _ = native_files.verify_files(db, state, tid, ids[-1])
            require(files == sealed and set(files) == set(task["charter_spec"]["write"]),
                    "accepted files changed", 403)
    require((expired or earlier is not None) and attempts == work["started"].keys() ==
            timeline.keys() - {a for t in prior for a in tasks[t]["attempt_ids"]},
            "incomplete development history", 403)
    _workspace(state, tasks, _writes(work, tasks))
    _questions(db, state, expired)
    return expired


def archive(state, frozen):
    work = state["engineering"]
    history = dict(native_worker_recovery.archive(state), frozen=frozen, ledger=fingerprint(work["execution"]))
    if "development_history" in work:
        history["prior_stage"] = {k: work[k] for k in ("development_history", "development_return") if k in work}
    return history


def details(db, state, shown):
    work = state["engineering"]
    expired = shown["expired"]
    tasks = {tid: get(db, "tasks", tid) for tid in state["bindings"]}
    completed = [tid for tid, t in tasks.items() if t["status"] == "DONE"]
    last = work["execution"][-1]
    interrupted = last if last["status"] == "RESERVED" else None
    frozen = completed + ([interrupted["task"]] if interrupted else [])
    files = _writes(work, tasks)
    inherited = {k: r for k, r in files.items() if r["task"] in expired.values()}
    if interrupted:
        tid = interrupted["task"]
        active = native_reconnect.current(state)
        mapping = dict(zip(active["actors"], shown["actors"], strict=True))
        original = state["bindings"][tid]["handoff"]
        info = original["delegation"]
        delegated = dict(info, manager=mapping[info["manager"]])
        handoff = dict(original, receiver=mapping[original["receiver"]], delegation=delegated)
        shown["on_return"] = dict(task=tid, attempt=interrupted["attempt"], receiver=handoff["receiver"],
                                  stamp=delivery.task_stamp(db, tasks[tid], handoff),
                                  files={k: r for k, r in files.items() if r["task"] == tid})
    questions = _questions(db, state, expired)
    previous = archive(state, frozen)
    if "prior_stage" in previous:
        prior = previous["link"]["interrupted_review"]
        shown["prior_interruption"] = {k: prior[k] for k in ("key", "task", "reserved")}
    shown.update(development_recovery=True, archive=fingerprint(previous), frozen=frozen,
                 orders_done=len(completed), inherited_files=inherited,
                 owner_questions={mid: fingerprint(q) for mid, q in questions.items()},
                 pending_questions=sum(q["status"] != "CLOSED" for q in questions.values()),
                 interrupted_review=interrupted)


def isolate(db, state, link):
    from .host_common import emit
    if ticket := link.get("interrupted_review") or link.get("interrupted_close"):
        work = state["engineering"]
        operation = "isolate_close" if link.get("acceptance_recovery") else "isolate_review"
        require(work["execution"][-1] == ticket, "reservation changed", 403)
        # Keep the exact original ticket in the consent. Do not generate a provider response, usage or verdict.
        entry = dict(ticket, status="OUTCOME_UNKNOWN", charged=ticket["reserved"])
        work["execution"][-1] = entry
        emit(db, state["project_id"], "WORKBENCH_UPDATED", dict(operation=operation, key=ticket["key"],
             authorization=state["authorization"], receipt=fingerprint(entry), link=link["digest"]))


def reassign_return(db, state, entry):
    """Only the new independent review may trigger the owner's conditional assignment."""
    work = state["engineering"]
    link = work.get("execution_link", {})
    condition = link.get("on_return")
    if (not condition or entry["status"] != "APPLIED" or entry["action"] != "review"
            or entry["attempt"] != condition["attempt"] or entry["result"]["conclusion"] != "UNVERIFIED"):
        return False
    tid = condition["task"]
    require(entry["task"] == tid and entry["actor"] == link["actors"][-1] and "development_return" not in work,
            "not an authorized return", 403)
    history = work["development_history"]
    old = history["link"] or work["succession"]
    positions = dict(zip(old["actors"], link["actors"], strict=True))
    before = history["bindings"][tid]["handoff"]
    delegation_info = before["delegation"]
    info = dict(delegation_info, manager=positions[delegation_info["manager"]])
    changed = dict(before, receiver=positions[before["receiver"]], delegation=info)
    require(condition["stamp"] == delivery.task_stamp(db, get(db, "tasks", tid), changed)
            and changed["receiver"] == condition["receiver"], "conditional assignment changed", 403)
    state["bindings"][tid] = dict(handoff=changed, stamp=condition["stamp"])
    work["delegated"][tid] = info
    work["development_return"] = tid
    return True


def validate_archive(db, state, link, *, timeline=None, archived=None):
    work = state["engineering"]
    history = work["development_history"]
    require(link["archive"] == fingerprint(history), "changed development history", 403)
    previous = former(state, "development_history")
    old = native_reconnect.current(previous)
    ledger = work["execution"][:link["turns"]]
    interrupted = link["interrupted_review"]
    if interrupted:
        if timeline is None:
            timeline = native_receipt.history(db, state)
        require(ledger[-1] == dict(interrupted, status="OUTCOME_UNKNOWN", charged=interrupted["reserved"]),
                "changed interrupted review", 403)
        ledger[-1] = interrupted
    verify_previous(db, previous, timeline, archived=archived)
    if "prior_stage" in history:
        prior = old["interrupted_review"]
        require(interrupted and not link["expired"] and prior["task"] != interrupted["task"]
                and link["prior_interruption"] == {k: prior[k] for k in ("key", "task", "reserved")},
                "unverified previous interruption", 403)
    require(history["frozen"] == link["frozen"]
            and history["ledger"] == fingerprint(ledger) and old["digest"] == link["previous"]
            and len(link["orders"]) == len(history["bindings"]) == len(state["bindings"]),
            "changed development history", 403)
    mapping = dict(zip(old["actors"], link["actors"], strict=True))
    if "development_return" in work:
        tid = work["development_return"]
        require(interrupted and tid == interrupted["task"] == link["on_return"]["task"]
                and state["bindings"][tid]["stamp"] == link["on_return"]["stamp"],
                "unapproved development return", 403)
        task = get(db, "tasks", tid)
        aid = interrupted["attempt"]
        previous["engineering"]["execution"] = work["execution"]
        native_receipt.reviewed_attempt(db, previous, task, aid, timeline[aid], task["attempt_ids"].index(aid) + 1,
                                       link["actors"][-1], accepted=False)
    for tid, original in history["bindings"].items():
        binding = state["bindings"][tid]
        handoff = original["handoff"]
        task = archived if archived and archived["task_id"] == tid else get(db, "tasks", tid)
        if delegation.retained(work, tid):
            require(binding == original and (task["status"] == "DONE" or
                    interrupted and interrupted["task"] == tid and task["attempt_ids"][-1] == interrupted["attempt"]
                    and task["status"] == "UNVERIFIED"), "original delivery changed", 403)
        else:
            info = handoff["delegation"]
            replaced = dict(info, manager=mapping[info["manager"]])
            require(binding["handoff"] == dict(handoff, delegation=replaced, receiver=mapping[handoff["receiver"]]),
                    "changed unfinished order", 403)
        if tid in work["delegated"]:
            require(work["delegated"][tid] == binding["handoff"]["delegation"], "changed child authority", 403)
    for aid, tid in link["expired"].items():
        attempt = get(db, "attempts", aid)
        order = get(db, "host_work_orders", aid)["order"]
        require(attempt["status"] == "CANCELLED" and attempt["task_id"] == tid == order["task_id"]
                and aid in get(db, "tasks", tid)["attempt_ids"] and attempt["fencing_token"] != order["fencing_token"]
                and attempt["capability_id"] == history["bindings"][tid]["handoff"]["receiver"]
                and not attempt["lease_expires_at"] and not attempt["review_id"]
                and not attempt["artifact_ids"] and not attempt["evidence_ids"], "retired development lease changed", 403)


def continuation(db, state, tid):
    work = state["engineering"]
    link = work.get("execution_link", {})
    if link.get("correction", {}).get("task") == tid:
        from .native_correction import continuation as correction
        return correction(work)
    returned = tid == work.get("development_return")
    if not link.get("development_recovery") or not (returned or tid in link["expired"].values()):
        return None
    files = link["on_return"]["files"] if returned else {
        p: r for p, r in link["inherited_files"].items() if r["task"] == tid}
    questions = [q for q in work["development_history"]["messages"] if q["task_id"] == tid
                 and q["id"] in link["owner_questions"]]
    require(all(fingerprint(q) == link["owner_questions"][q["id"]] for q in questions),
            "owner clarification changed", 403)
    ids = get(db, "tasks", tid)["attempt_ids"]
    limit = (ids.index(link["on_return"]["attempt"]) + 1 if returned else
             ids.index(next(aid for aid, task in link["expired"].items() if task == tid)))
    reviews = [get(db, "reviews", get(db, "attempts", aid)["review_id"])["findings"]
               for aid in ids[:limit]]
    return dict(previous_receiver=work["development_history"]["bindings"][tid]["handoff"]["receiver"],
                files=list(files), prior_writes=files, prior_findings=reviews, consent=link["digest"],
                owner_answers=[dict(message=q["id"], question=q["text"], answer=q["answer"], answered_by="机主")
                               for q in questions if q["status"] == "CLOSED"],
                pending=[dict(message=q["id"], question=q["text"], status=q["status"])
                         for q in questions if q["status"] != "CLOSED"],
                instruction="机主已在本工单接续时核对以上原答复。只按原批准范围承接。未答问题仅归档，无批准效力。"
                            "领取开工后先用 files.read 逐件完整核对 files 原件，再按本单实质开发。未改文件保留前任署名，"
                            "至少一件需本人实质改动，提交时逐项说明前任与本人的工作及所据原文。")


def check_reads(state, packet, aid):
    """Require actual prior reads of each inherited file before any mutation or submission."""
    if not (info := packet.get("continuation")):
        return
    turns = []
    for turn in state["engineering"]["execution"]:
        if turn["status"] == "APPLIED" and turn["attempt"] == aid and turn["action"] == "files":
            if turn["result"].get("written"):
                break
            turns.append(turn)
    for name in info["files"]:
        intervals = [part for t in turns for part in t["result"].get("examined", [])
                     if part[0] == name and (part[1] < part[2] or part[1] == part[3] == 0)]
        end = 0
        for _, start, stop, size in sorted(intervals):
            require(start <= end, "read every inherited file in full before writing", 403)
            end = max(end, stop)
        require(intervals and end == intervals[-1][-1], "read every inherited file in full before writing", 403)
