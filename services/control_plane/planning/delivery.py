"""Independent decision review, explicit operator approval and exact V2 handoff."""
from datetime import datetime

from pydantic import TypeAdapter

from services.control_plane import governance
from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from . import evidence, execution_budget, explore, live, original, panel, participant, persist, project_input, require
from .contracts import Limits, Proposal, Review, Text


def _discussions(db, state):
    group = state["panel"]
    return [original(db, state, rid) for rid in group["drafts"] + group["responses"]]


def verify_continuity(state, assignment):
    attending = {item["actor"] for item in state["panel"]["invites"]} - set(state["panel"]["unavailable"])
    require(assignment["receiver"] not in attending or assignment["continuing"],
            "expert requires continuing responsibility")


def _read_plan(db, state, reply):
    from services.control_plane import host
    spec = state["spec"]
    plan = host.PlanProposal.model_validate(reply["plan"])
    nodes, tasks = host.validate_plan(plan)
    assignments = reply["assignments"]
    allowed = set(explore.selected(state))
    require(set(assignments) == tasks.keys() and set(reply["decisions"]) == allowed, "incomplete handoff")
    totals = {"requests": 0, "tokens": 0}
    limit = execution_budget(state)
    for node in nodes.values():
        require(set(node.permissions) <= set(spec["execution_tools"]) and node.acceptance
                and all(v.strip() for v in node.acceptance), "unapproved scope or missing acceptance")
        if limit["tokens"] is None:
            require(node.budget == limit, "explicit uncapped node budget required")
            continue
        amount = Limits.model_validate(node.budget).model_dump()
        for unit in totals:
            totals[unit] += amount[unit]
            require(totals[unit] <= spec["execution_budget"][unit], "execution budget exceeded")
    for key, task in tasks.items():
        assignment = assignments[key]
        receiver = assignment["receiver"]
        require(receiver in spec["executors"] and set(assignment["directions"]) <= allowed,
                "unknown receiver or rejected direction", 403)
        verify_continuity(state, assignment)
        cap = participant(db, receiver)
        require(cap["workspace"] != "native-text-job" and not task.routing_policy and not task.deerflow_context
                and not task.deerflow_output_files and not task.deerflow_output_limits, "offline host only", 403)
        require(task.charter and task.charter.network == "deny" and task.charter.tools is not None
                and not task.charter.require_native_receipt and set(task.charter.tools) <= set(cap["tools"])
                and (not task.charter.harness or task.charter.harness == cap["identity"]["harness"]),
                "explicit compatible offline charter required", 403)
        governance.validate_tools(task.charter, {"permissions": nodes[task.node].permissions})
        if "engineering" not in state:
            require(set(task.charter.require) <= governance.proof_for(db, cap).get("verified", {}).keys(),
                    "missing current host control evidence", 403)
    if "engineering" in state:
        mandatory = set((spec.get("staffing") or {}).get("specialties", []))
        if mandatory:
            participants = {i["actor"] for i in state["panel"]["invites"]} - set(state["panel"]["unavailable"])
            require({e["role"] for e in spec["experts"] if e["actor"] in participants} >= mandatory,
                    "mandatory expert did not complete consultation", 403)
        from .engineering import validate_handoff
        validate_handoff(state, nodes, tasks, assignments)
        from . import design
        if design.required(state):
            adopted = design.adopted(db, state)
            require({d for a in assignments.values() for d in a["directions"]} == adopted.keys(),
                    "every adopted design must be delivered")
            if state["engineering"]["iteration"].get("branches"):
                for a in assignments.values():
                    require({r for r, d in adopted.items() if d["actor"] == a["receiver"]}
                            == set(a["directions"]), "wrong specialty or missing adopted decision")
    return plan


def _digest(db, state, rid, proposal):
    # Cover every accepted original up to this proposal, including drafts later rejected.
    stamps = []
    for call in state["calls"]:
        if call["ticket"] == rid:
            break
        if not call.get("receipt"):
            from ..dsh_cold_accept import held_stamp
            stamps.append(held_stamp(db, state, call))
        elif call["receipt"]["accepted"]:
            key = call["ticket"]
            stamps.append([key, call["actor"], call["kind"], fingerprint(original(db, state, key))])
    else:
        require(False, "unknown plan proposal")
    return fingerprint([state["authorization"], state["input"], state["spec"], stamps, state["cards"],
                        state["panel"], [i for i in state["blockers"] if "change" not in i], rid, proposal])


def checked(db, state):
    rid = state["proposal_id"]
    proposal = original(db, state, rid)
    require(_digest(db, state, rid, proposal) == state["proposal"], "plan evidence or version changed")
    return proposal


def _draft_work_stamp(proposal):
    # Compare the validated work itself, independently of ticket, commentary and evidence ordering.
    return fingerprint([proposal["plan"], proposal["assignments"]])


def work(db, state):
    spec = state["spec"]
    require(not panel.unresolved(state, for_review=True), "resolve counterexamples before handoff")
    pending = panel.pending_tests(state)
    tests = {"pending_tests": pending} if pending else {}
    if state["stage"] == "PROPOSE":
        from services.control_plane.host import PlanProposal
        examples = {k: explore.content(db, state, k) for k in explore.selected(state)}
        return spec["lead"], Proposal, "仅将获选方向或基准写入正式计划。逐项说明取舍、承接和验收边界。", {
            **panel.agenda(db, state), **tests, "selected": examples, "executors": spec["executors"],
            **({"staffing": state["engineering"]["staffing_advice"]}
               if state.get("engineering", {}).get("staffing_advice") else {}),
            "execution_budget": execution_budget(state), "execution_tools": spec["execution_tools"],
            "panel": panel.summary(state), "discussion": _discussions(db, state),
            "return_reason": state.get("return_reason"), "plan_schema": PlanProposal.model_json_schema()}
    proposal = checked(db, state)
    from . import design
    design_context = design.review_context(db, state)
    if design_context:
        design_context["delegation"] = state["engineering"]["iteration"]
    return spec["reviewer"], Review, "独立复核原件、反例、预算、权限和验收条件，缺证据退回。", {
        **design_context, **tests,
        **({"risk_review_required": "Identify the failure mode, a concrete recovery check, and authorized evidence."}
           if (spec.get("staffing") or {}).get("risk") == "high" else {}),
        "proposal": state["proposal"], "original": proposal, "baseline": original(db, state, state["baseline"]),
        "cards": {k: {"idea": explore.content(db, state, k), "index": card,
                      "evaluations": [original(db, state, rid) for rid in card["events"]]}
                  for k, card in state["cards"].items()},
        "budget": execution_budget(state), "tools": spec["execution_tools"],
        "objections": state["blockers"], "discussion": _discussions(db, state)}


def advance(db, state, call, reply):
    evidence(state, call["actor"], reply["evidence"])
    rid = call["ticket"]
    if call["kind"] == "PROPOSE":
        _read_plan(db, state, reply)
        if "direct" in state:
            stamp = _draft_work_stamp(reply)
            if any(item.get("rejected_work") == stamp for item in state["history"]):
                state["direct"]["hold"] = "机主已否决相同工单，需重写。"
        state.update(stage="REVIEW_PLAN", proposal_id=rid, proposal=_digest(db, state, rid, reply))
        return
    require(reply["proposal"] == state["proposal"], "review refers to another proposal")
    require(not any(c["actor"] == call["actor"] and c["kind"] not in ("REVIEW_PLAN", "REVIEW_CHANGE")
                    for c in state["calls"]), "author cannot audit their work", 403)
    state["history"].append({"proposal": state["proposal"], "review": rid, "verdict": reply["verdict"]})
    if reply["verdict"] == "RETURN":
        state.update(stage="PROPOSE", return_reason=reply["reason"])
        return
    if (state["spec"].get("staffing") or {}).get("risk") == "high":
        risk = reply.get("risk_review")
        require(risk, "high-risk acceptance requires failure and recovery evidence", 422)
        evidence(state, call["actor"], risk["evidence"])
    require(reply["originals_verified"] and reply["boundary_verified"] and reply["budget_verified"],
            "review must verify all hard gates")
    state.update(review=rid, decision=fingerprint([state["proposal"], rid, reply]), stage="AWAITING_APPROVAL")


def summary(db, state):
    if not state.get("decision"):
        return {}
    proposal = checked(db, state)
    public = {k: proposal[k] for k in ("expected_gain", "experiment", "risks", "ask", "decisions", "evidence")}
    choices = {}
    for key in explore.selected(state):
        item = explore.content(db, state, key)
        choices[key] = {k: item[k] for k in ("mechanism", "delta", "value", "experiment", "evidence")}
    variants = {}
    for key, card in state["cards"].items():
        if card["status"] == "DUPLICATE" and card["matches_baseline"]:
            item = explore.content(db, state, key)
            variants[key] = {k: item[k] for k in ("delta", "effect", "experiment", "evidence")}
    public.update(baseline=original(db, state, state["baseline"])["summary"], new_choices=choices,
                  baseline_variants=variants,
                  improvements=[k for k, c in state["cards"].items() if c["version"] > 1 and k in choices],
                  dissent=[n["challenge"] for n in _discussions(db, state) if
                           n["blocking"] or n.get("action") in ("COUNTER", "QUESTION")
                           or (n.get("action") == "PIVOT" and "condition" in n)],
                  resolution=state["blockers"], execution_count=len({a["receiver"]
                      for a in proposal["assignments"].values()}), handoffs=proposal["assignments"],
                  scope=[{"title": n["title"], "permissions": n.get("permissions", []), "budget": n["budget"]}
                         for n in proposal["plan"]["nodes"]])
    handoffs = {tid: item["handoff"] for tid, item in state["bindings"].items()}
    if any(row["version"] > 1 for row in handoffs.values()):
        public["current_handoffs"] = handoffs
        public["execution_count"] = len({row["receiver"] for row in handoffs.values()})
    return {"decision": state["decision"], "summary": public}


def reviewed(db, state):
    proposal = checked(db, state)
    review = original(db, state, state["review"])
    require(review["verdict"] == "ACCEPT" and
            state["decision"] == fingerprint([state["proposal"], state["review"], review]), "invalid independent review")
    return proposal


def _verified(db, state, decision, *, preview=False):
    live(db, state)
    require(not state["pending"] and not panel.unresolved(state, for_review=preview) and state.get("decision") == decision,
            "approval missing, stale, or blocked")
    return _read_plan(db, state, reviewed(db, state))


def approve(db, pid, decision):
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        require("engineering" not in state, "owner verification required", 403)
        require(state["stage"] in ("AWAITING_APPROVAL", "APPROVED"), "not ready for approval")
        _verified(db, state, decision)
        if state["stage"] != "APPROVED":
            state.update(stage="APPROVED", approval=decision)
            persist(db, state, "PLANNING_APPROVED", decision=decision)
        return {"approved": decision}


def send_back(db, pid, decision, reason):
    reason = TypeAdapter(Text).validate_python(reason)
    reject_secret(reason)
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        require("engineering" not in state, "owner verification required", 403)
        rejection = {"returned": decision, "reason": reason}
        if state.get("direct", {}).get("hold"):
            require(state["stage"] in ("PROPOSE", "REVIEW_PLAN") and state["proposal"] == decision
                    and not state["pending"], "only the exact held proposal may be returned")
            del state["direct"]["hold"]
            live(db, state)
        else:
            require(state["stage"] in ("AWAITING_APPROVAL", "APPROVED") and state["decision"] == decision,
                    "cannot modify an active or stale approval")
        if "direct" in state:
            rejection["rejected_work"] = _draft_work_stamp(checked(db, state))
        state["history"].append(rejection)
        state.update(approval=None, decision=None, stage="PROPOSE", return_reason=reason)
        persist(db, state, "PLANNING_RETURNED", decision=decision)
        return {"stage": state["stage"]}


def confirm_plan(db, pid, body, decision):
    state = get(db, "planning_cases", pid)
    require(state["stage"] == "APPROVED" and state["approval"] == decision and
            body == _verified(db, state, decision), "unapproved activation")


def task_stamp(db, task, handoff):
    contract = db.list("responsibility_contracts", "node_id", task["node_id"])[-1]
    keys = ("task_id", "node_id", "project_id", "title", "description", "dependencies", "charter_spec",
            "charter_version", "routing_policy", "deerflow_context", "deerflow_output_files",
            "deerflow_output_limits", "planning")
    return fingerprint([{k: task.get(k) for k in keys}, contract, handoff])


def bind(db, state, task, assignment, decision, version):
    handoff = {**assignment, "decision": decision, "version": version}
    fields = {"planning": {"decision": decision, "version": version}}
    if state.get("direct", {}).get("workflow41"):
        from .project_channel import contact
        fields["workflow_contact"] = contact(db, assignment["receiver"])
    task = db.update("tasks", task["task_id"], fields)
    state["bindings"][task["task_id"]] = {"stamp": task_stamp(db, task, handoff), "handoff": handoff}
    return task


def activate(db, pid, decision):
    from services.control_plane.host import apply_plan
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        require(state["stage"] in ("APPROVED", "ACTIVE") and state["approval"] == decision, "approval required")
        if state["stage"] == "ACTIVE":
            require(not state["revoked"], "revoked", 403)
            return state["activation"]
        plan = _verified(db, state, decision)
        assignments = checked(db, state)["assignments"]
        if state.get("engineering",{}).get("implementation_generation"):
            from ..native_implementation_generation import validate
            grant=validate(db,state)
            assignments=grant["offer"]["assignments"]
        result = apply_plan(db, pid, plan, decision=decision)
        result["tasks"] = [bind(db, state, task, assignments[definition.key], decision, 1)
                           for definition, task in zip(plan.tasks, result["tasks"], strict=True)]
        result.update(decision=decision, notice=state["notice"])
        state.update(stage="ACTIVE", activation=result)
        persist(db, state, "PLANNING_ACTIVATED", decision=decision)
        return result


def authority(db, task, receiver):
    from . import case_for, now
    state = case_for(db, task["project_id"])
    if not state or state["stage"] == "ARCHIVED":
        require(not task.get("planning"), "bound plan missing")
        return None
    from . import continuation
    extension = continuation.binding(db, state, task, receiver)
    if extension:
        return extension
    if "direct" in state and get(db, "projects", task["project_id"])["status"] != "COMPLETED":
        live(db, state)
    binding = state["bindings"].get(task["task_id"])
    require(binding and state.get("activation") and not state["revoked"] and
            now() < datetime.fromisoformat(state["spec"]["expires_at"]), "authorization no longer valid", 403)
    require(task["task_id"] not in state["holds"], "task pending local reconsideration")
    require(receiver == binding["handoff"]["receiver"], "execution belongs to another receiver", 403)
    verify_binding(db, state, task)
    return binding


def verify_binding(db, state, task):
    if "engineering" in state:
        from .engineering import check_receipt
        check_receipt(db, state, task)
    binding = state["bindings"][task["task_id"]]
    handoff = binding["handoff"]
    require(task_stamp(db, task, handoff) == binding["stamp"] and
            project_input(get(db, "projects", task["project_id"])) == state["input"], "bound task changed")
    require(state["activation"]["decision"] == state["approval"] == state["decision"], "superseded approval")
    reviewed(db, state)
    if handoff["version"] == 1:
        require(handoff["decision"] == state["decision"], "wrong initial decision")
    else:
        from .feedback import verify_revision
        verify_revision(db, state, task["task_id"], handoff)


def verify_order(order, binding):
    require(order["task_input"].get("planning") == binding["handoff"], "stale order or reassigned task")


def check_attempt(db, attempt):
    task = get(db, "tasks", attempt["task_id"])
    binding = authority(db, task, attempt.get("capability_id"))
    if binding:
        verify_order(get(db, "host_work_orders", attempt["attempt_id"])["order"], binding)
