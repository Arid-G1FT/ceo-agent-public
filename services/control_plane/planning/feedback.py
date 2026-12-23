"""Post-delivery observations and targeted decisions. No automatic replay or new DAG."""
from pydantic import TypeAdapter

from packages.contracts.schemas import Decision, now
from services.control_plane import governance
from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from . import _enabled, delivery, evidence, explore, live, original, participant, persist, require
from .contracts import Cap, Change, Feedback, Note, Refs, Review, Text

STAGES = {"CHANGE_ADVICE", "CHANGE_DRAFT", "REVIEW_CHANGE"}


def record(db, pid, event):
    data = Feedback.model_validate(event).model_dump()
    reject_secret(data)
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        tid, key, trigger = data["task_id"], data["id"], data["trigger"]
        require(_enabled() and not state["revoked"] and tid in state["bindings"], "unbound feedback", 403)
        old = state["feedback"].get(key)
        if old:
            require(old["event"] == data, "feedback conflict")
            return old["receipt"]
        evidence(state, state["spec"]["lead"], data["evidence"])
        require(data["outcome"] == "UNMEASURED" or data["artifact"], "measured outcome requires proof")
        if data["artifact"]:
            source, _, _ = governance.reviewed(db, data["artifact"], pid)
            require(source["task_id"] == tid, "feedback belongs to another task", 403)
        if trigger == "REWORK":
            attempts = [get(db, "attempts", aid) for aid in get(db, "tasks", tid)["attempt_ids"]]
            require(sum(1 for a in attempts if a.get("review_id") and
                        get(db, "reviews", a["review_id"])["conclusion"] != "PASSED") >= 2,
                    "repeated independent return required")
        route = {"CLARIFY": "DIRECT_CLARIFICATION", "OUTCOME": "RECORDED"}.get(trigger, "RECONSIDER")
        if get(db, "projects", pid)["status"] in ("COMPLETED", "CANCELLED"):
            route = "RECORDED"
        receipt = {"event_id": key, "route": route, "notice": state["notice"]}
        state["feedback"][key] = {"event": data, "receipt": receipt}
        persist(db, state, "PLANNING_FEEDBACK", observation=fingerprint(data), route=route)
        return receipt


def _impact(db, state, first):
    tasks = {t["task_id"]: t for t in db.list("tasks", "project_id", state["project_id"])}
    affected = {first}
    while True:
        added = {tid for tid, task in tasks.items() if affected.intersection(task["dependencies"])} - affected
        if not added:
            break
        affected.update(added)
    impact, safe = {}, True
    for tid in sorted(affected):
        task = tasks[tid]
        binding = state["bindings"][tid]
        handoff = binding["handoff"]
        contract = db.list("responsibility_contracts", "node_id", task["node_id"])[-1]
        attempts = [get(db, "attempts", aid) for aid in task["attempt_ids"]]
        safe = (safe and task["status"] in ("READY", "UNVERIFIED")
                and binding["stamp"] == delivery.task_stamp(db, task, handoff)
                and get(db, "responsibility_nodes", task["node_id"])["status"] == "ACTIVE"
                and all(a["status"] == "SUBMITTED" and a["review_id"]
                        and a["reconciliation_status"] == "RECONCILED"
                        and get(db, "reviews", a["review_id"])["conclusion"] != "PASSED" for a in attempts))
        impact[tid] = {"previous_decision": handoff["decision"], "version": handoff["version"],
                       "receiver": handoff["receiver"], "attempts": task["attempt_ids"],
                       "artifacts": [key for a in attempts for key in a["artifact_ids"]],
                       "budget": contract["budget_limit"], "permissions": contract["permissions"],
                       "current_tools": task["charter_spec"]["tools"], "description": task["description"],
                       "retest": contract["acceptance_criteria"]}
    return impact, safe


def _access(db, state, impact, actors, share, event):
    spec = state["spec"]
    experts = {e["actor"]: set(e["sources"]) for e in spec["experts"]}
    require(isinstance(actors, list) and actors and len(set(actors)) == len(actors)
            and set(share) <= set(actors), "invalid recall roster", 403)
    access = {}
    for actor in actors:
        tasks, cited = [], set()
        for tid, row in impact.items():
            directions = state["bindings"][tid]["handoff"]["directions"]
            authors = {state["cards"][key]["author"] for key in directions}
            if actor not in (spec["lead"], row["receiver"]) and actor not in authors:
                continue
            tasks.append(tid)
            if directions:
                for key in directions:
                    cited.update(explore.content(db, state, key)["evidence"])
            else:
                cited.update(original(db, state, state["baseline"])["evidence"])
        extra = set(share.get(actor, []))
        require(tasks and extra <= set(event["evidence"]), "unrelated recall or source", 403)
        if actor in experts:
            require(extra <= experts[actor], "outside expert scope", 403)
            cited = experts[actor]
        if actor == spec["lead"]:
            cited = {m["id"] for m in spec["materials"]}
        access[actor] = {"tasks": tasks, "sources": sorted(cited | extra)}
    return access


def reopen(db, pid, event_id, actors, share=None):
    share = TypeAdapter(dict[Cap, Refs]).validate_python({} if share is None else share)
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        require(not state.get("engineering", {}).get("execution_link"),
                "reconnected orders cannot reopen the original planning roster", 403)
        entry = state["feedback"].get(event_id)
        require(entry and entry["receipt"]["route"] == "RECONSIDER", "no eligible feedback")
        existing = state.setdefault("changes", {}).get(event_id)
        if existing:
            require(existing["actors"] == actors and existing["share"] == share, "recall roster changed")
            return existing["opening"]
        live(db, state)
        require(state["stage"] == "ACTIVE" and not state["pending"], "another decision is in progress")
        data = entry["event"]
        impact, safe = _impact(db, state, data["task_id"])
        access = _access(db, state, impact, actors, share, data)
        status = "CHANGE_ADVICE" if safe else "BLOCKED_CHANGE"
        opening = {"event_id": event_id, "impact": impact, "stage": status}
        if not safe:
            pending = db.insert("decisions", Decision(project_id=pid, decision_type="APPROVAL",
                reason="复议涉及运行中、已完成或未结清的任务，禁止自动替换与重放。",
                requested_action={"planning_observation": fingerprint(data), "affected_tasks": list(impact),
                                  "action": "KEEP_APPROVED_SCOPE"}))
            opening["decision_id"] = pending["decision_id"]
        state["changes"][event_id] = {"actors": actors, "opening": opening, "advice": [],
                                      "access": access, "share": share}
        state["holds"].update({tid: event_id for tid in impact})
        state.update(stage=status, current_change=event_id)
        persist(db, state, "PLANNING_REOPENED", observation=fingerprint(data), affected=list(impact))
        return opening


def _current(state):
    return state["changes"][state["current_change"]]


def keep(db, pid, decision_id, evidence, reason):
    """An owner may dismiss a change on evidence. Never issue new rights or replay old attempts."""
    refs = TypeAdapter(Refs).validate_python(evidence)
    reason = TypeAdapter(Text).validate_python(reason)
    reject_secret([refs, reason])
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        live(db, state)
        require(state.get("current_change"), "no reconsideration")
        change = _current(state)
        opening = change["opening"]
        require(opening.get("decision_id") == decision_id and decision_id, "wrong decision")
        digest = fingerprint([decision_id, refs, reason])
        if change.get("retained"):
            require(change["disposition"] == digest, "conflicting decision")
            return change["retained"]
        require(state["stage"] == "BLOCKED_CHANGE" and not state["pending"], "not a blocked change")
        require(set(refs) <= {m["id"] for m in state["spec"]["materials"]}, "unknown evidence", 403)
        event = state["feedback"][state["current_change"]]["event"]
        decision = get(db, "decisions", decision_id)
        impact, _ = _impact(db, state, event["task_id"])
        require(impact == opening["impact"] and decision["status"] == "PENDING" and
                decision["project_id"] == pid and decision["requested_action"] == {
                    "planning_observation": fingerprint(event), "affected_tasks": list(impact),
                    "action": "KEEP_APPROVED_SCOPE"}, "changed impact or decision")
        for tid in impact:
            require(state["holds"].get(tid) == state["current_change"], "changed hold")
            delivery.verify_binding(db, state, get(db, "tasks", tid))
            del state["holds"][tid]
        receipt = {"decision_id": decision_id, "retained": list(impact), "notice": state["notice"]}
        db.update("decisions", decision_id, {"status": "APPROVED", "resolved_at": now().isoformat(),
                  "approved_action": decision["requested_action"], "outcome": receipt})
        change.update(disposition=digest, retained=receipt, evidence=refs, reason=reason)
        state["stage"] = "ACTIVE"
        persist(db, state, "PLANNING_SCOPE_RETAINED", decision=decision_id, disposition=digest)
        return receipt


def _proof(db, state, rid, proposal, event_id=None):
    event_id = event_id or state["current_change"]
    change = state["changes"][event_id]
    return fingerprint([state["authorization"], change["opening"], change["access"], state["feedback"][event_id],
                        [i for i in state["blockers"] if i.get("change") == event_id],
                        [original(db, state, k) for k in change["advice"]], rid, proposal])


def verify_revision(db, state, tid, handoff):
    for key, change in state["changes"].items():
        result = change.get("result")
        if not result or result["decision"] != handoff["decision"] or tid not in result["revised"]:
            continue
        proposal = original(db, state, change["draft"])
        review = original(db, state, change["review"])
        require(_proof(db, state, change["draft"], proposal, key) == change["proposal"] and
                fingerprint([change["proposal"], change["review"], review]) == handoff["decision"]
                and proposal["updates"][tid]["receiver"] == handoff["receiver"], "invalid revision proof")
        return
    require(False, "no approved local revision")


def work(db, state):
    change, spec = _current(state), state["spec"]
    observation = state["feedback"][state["current_change"]]["event"]
    scope = change["opening"]["impact"]
    context = {"event": observation, "impact": scope}
    if state["stage"] == "CHANGE_ADVICE":
        actor = change["actors"][len(change["advice"])]
        access = change["access"][actor]
        # No other role's original advice or execution content leaves the owner.
        context["impact"] = {tid: {k: row[k] for k in ("version", "current_tools", "retest")}
                             for tid, row in scope.items() if tid in access["tasks"]}
        context["event"] = {"trigger": observation["trigger"]}
        if set(observation["evidence"]) <= set(access["sources"]):
            context["event"]["condition"] = observation["condition"]
        return actor, Note, "只核查本次变更的影响，明确反例与复验要求。", context
    context["advice"] = [original(db, state, rid) for rid in change["advice"]]
    if state["stage"] == "CHANGE_DRAFT":
        context["executors"] = spec["executors"]
        context["return_reason"] = change.get("return_reason")
        return spec["lead"], Change, "仅修订受影响任务，保留原有依赖，逐项重验权限、预算和承接人。", context
    context.update(proposal=change["proposal"], original=original(db, state, change["draft"]))
    return spec["reviewer"], Review, "独立审核影响清单、新版本、撤销边界、复验要求与证据。", context


def _charter(task, update):
    return {**task["charter_spec"], **{k: update[k] for k in ("tools", "read", "write") if k in update}}


def delta(db, state):
    """Only permissions actually added by this revision need a fresh owner receipt."""
    change = _current(state)
    changes = original(db, state, change["draft"])["updates"]
    added = {}
    for tid, update in changes.items():
        task = get(db, "tasks", tid)
        old, new = task["charter_spec"], _charter(task, update)
        additions = {"tools": sorted(set(new["tools"]) - set(old["tools"]))}
        for key in ("read", "write"):
            additions[key] = [path for path in new[key]
                              if not any(governance.contains(root, path) for root in old[key])]
        if any(additions.values()):
            added[tid] = {key: values for key, values in additions.items() if values}
    return added


def _validate(db, state, proposal):
    change = _current(state)
    scope = change["opening"]["impact"]
    require(set(proposal["updates"]) == scope.keys(), "must cover exactly the impacted tasks")
    for tid, update in proposal["updates"].items():
        delivery.verify_continuity(state, update)
        cap = participant(db, update["receiver"])
        task = get(db, "tasks", tid)
        if "engineering" in state:
            delivery.verify_binding(db, state, task)
            require(update["receiver"] == scope[tid]["receiver"], "cannot change an approved role", 403)
            rule = governance.Charter.model_validate(_charter(task, update))
            if rule.read or rule.write or "files" in rule.tools:
                from ..native_admission import charter_provider
                require(rule.harness == charter_provider(state) and "files" in rule.tools and (rule.read or rule.write)
                        and {"native_files", "native_tools", "native_network"} <= set(rule.require),
                        "uncontrolled file changes denied", 403)
        else:
            require("read" not in update and "write" not in update, "file scope is fixed", 403)
        require(update["receiver"] in state["spec"]["executors"] and cap["workspace"] != "native-text-job"
                and set(update["tools"]) <= set(scope[tid]["permissions"]) & set(cap["tools"])
                and set(task["charter_spec"].get("require", [])) <= governance.proof_for(db, cap).get("verified", {}).keys()
                and task["charter_spec"].get("harness") in (None, cap["identity"]["harness"]),
                "new authority exceeds the approved envelope", 403)


def advance(db, state, call, reply):
    change, rid = _current(state), call["ticket"]
    evidence(state, call["actor"], reply["evidence"])
    if call["kind"] == "CHANGE_ADVICE":
        require(not reply["idea"], "propose a scoped change, not new work")
        change["advice"].append(rid)
        if reply["blocking"]:
            state["blockers"].append({"id": rid, "change": state["current_change"],
                                      "issue": reply["issue"], "detail": reply["challenge"],
                                      "evidence": reply["evidence"], "reopen": reply["reopen"]})
        if len(change["advice"]) == len(change["actors"]):
            state["stage"] = "CHANGE_DRAFT"
    elif call["kind"] == "CHANGE_DRAFT":
        _validate(db, state, reply)
        change.update(proposal=_proof(db, state, rid, reply), draft=rid)
        state["stage"] = "REVIEW_CHANGE"
    else:
        require(reply["proposal"] == change["proposal"], "stale change review")
        if reply["verdict"] == "RETURN":
            state["stage"] = "CHANGE_DRAFT"
            change["return_reason"] = reply["reason"]
            return
        require(reply["originals_verified"] and reply["budget_verified"] and reply["boundary_verified"],
                "incomplete change review")
        change.update(review=rid, decision=fingerprint([change["proposal"], rid, reply]))
        state["stage"] = "CHANGE_APPROVAL"


def reapprove(db, pid, decision):
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        live(db, state)
        require(state.get("current_change") and not state["pending"], "no change awaiting approval")
        change = _current(state)
        require(change.get("decision") == decision, "wrong decision version")
        if "result" in change:
            return change["result"]
        require(state["stage"] == "CHANGE_APPROVAL", "change not reviewed")
        if "engineering" in state:
            additions = delta(db, state)
            if additions:
                receipt = change.get("receipt", {})
                require(receipt.get("decision") == decision and receipt.get("delta") == additions,
                        "verified incremental approval required", 403)
        proposal = original(db, state, change["draft"])
        review = original(db, state, change["review"])
        require(_proof(db, state, change["draft"], proposal) == change["proposal"]
                and fingerprint([change["proposal"], change["review"], review]) == decision, "invalid review")
        _validate(db, state, proposal)
        data = state["feedback"][state["current_change"]]["event"]
        impact, safe = _impact(db, state, data["task_id"])
        require(safe and impact == change["opening"]["impact"], "affected work changed during review")
        for tid, update in proposal["updates"].items():
            task = get(db, "tasks", tid)
            charter = _charter(task, update)
            task = db.update("tasks", tid, {"description": update["description"], "charter_spec": charter,
                             "charter_version": task.get("charter_version", 1) + 1})
            previous = state["bindings"][tid]["handoff"]
            new = {**previous, **{k: update[k] for k in ("receiver", "handoff", "retest", "continuing")},
                   "previous_decision": previous["decision"]}
            delivery.bind(db, state, task, new, decision, previous["version"] + 1)
            del state["holds"][tid]
        state.update(stage="ACTIVE")
        change["result"] = {"decision": decision, "revised": list(impact), "notice": state["notice"]}
        persist(db, state, "PLANNING_REAPPROVED", decision=decision, affected=list(impact))
        return change["result"]
