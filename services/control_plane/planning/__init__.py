"""Local owner planning. The host supplies bounded structured replies. No provider is called."""
import os
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime

from fastapi import HTTPException
from pydantic import TypeAdapter

from packages.contracts.schemas import new_id, now
from services.control_plane.host_common import emit, fingerprint, get, locked, reject_secret
from .contracts import Baseline, Brief, ImportedUsage, Key, Text, Usage

NOTICE = "未经人工抽验"
RIGHTS = ["read_materials", "submit_planning_reply"]
_session = ContextVar("planning_session", default=None)


def require_session(state, actor):
    from ..native_admission import original_binding
    receipt = original_binding(state.get("engineering", {}))
    if receipt:
        require(_session.get() == (state["project_id"], actor, receipt["digest"]),
                "verified native planning session required", 403)


def require(ok, reason, status=409):
    if not ok:
        raise HTTPException(status, reason)


def case_for(db, pid):
    if db.backend != "sqlite":
        return None
    try:
        return db.get("planning_cases", pid)
    except KeyError:
        return None


def require_legacy_decision(project):
    require("engineering" not in project.get("metadata", {}), "engineering requires verified scope approval")


def protect(db, pid):
    if db.backend != "sqlite":
        return
    case = case_for(db, pid)
    project = get(db, "projects", pid)
    require((not case and not project.get("metadata", {}).get("draft_registration")
             and "engineering" not in project.get("metadata", {}))
            or (case and case["stage"] == "ARCHIVED"), "project requires its approved planning version")


def persist(db, state, event, **data):
    pid = state["project_id"]
    db.put("planning_cases", state, expected_version=state["version"])
    emit(db, pid, event, {"stage": state["stage"], "authorization": state["authorization"], **data})


def project_input(project):
    return {k: project[k] for k in ("title", "goal", "constraints", "expected_deliverables")}


def engineering_grant(state):
    """Bind the optional operator amendment separately from the original finite registration."""
    draft = state["engineering"]
    parts = [state["project_id"], state["input"], state["spec"], draft["scope"]]
    from ..native_admission import original_binding
    receipt = original_binding(draft) or {}
    if "initial_roster" in draft:
        parts.extend(["INITIAL", fingerprint(receipt)])
    if "iteration" in draft:
        parts.extend([draft["iteration"], receipt])
    if "metering" in receipt:
        parts.extend([receipt["metering"], receipt["digest"]])
    return fingerprint(parts)


def uncapped(state):
    receipt = state.get("engineering", {}).get("succession", {})
    iteration = state.get("engineering", {}).get("iteration", {})
    if origin := iteration.get("metering_origin"):
        from .iteration import archived
        source = next((p for p in archived(state) if p["engineering"]["succession"]["digest"] == origin), None)
        require(source and source["spec"]["lead"] == state["spec"]["lead"]
                and source["spec"]["expires_at"] == state["spec"]["expires_at"]
                and not source["engineering"].get("iteration") and uncapped(source)
                and state["authorization"] == engineering_grant(state), "unverified prior project ceiling", 403)
        return True
    if "metering" not in receipt:
        return False
    require(receipt["metering"] == "UNCAPPED" and receipt["method"] == "WINDOWS_HELLO"
            and receipt["project_id"] == state["project_id"] and state["authorization"] == engineering_grant(state),
            "unverified metering change", 403)
    return True


def execution_budget(state):
    return {"requests": None, "tokens": None} if uncapped(state) else state["spec"]["execution_budget"]


def _enabled():
    return os.environ.get("CEO_AGENT_PLANNING") == "1"


def denial(db, state):
    if state["revoked"] or state["stage"] == "ARCHIVED":
        return "REVOKED"
    if state["stage"] == "SCOPING":
        return "SCOPE_PENDING"
    if now() >= datetime.fromisoformat(state["spec"]["expires_at"]):
        return "EXPIRED"
    if not _enabled() or ("direct" in state and os.environ.get("CEO_AGENT_LOCAL_DRAFTS") != "1"):
        return "DISABLED"
    if "direct" in state:
        from .drafts import current
        if not current(db, state):
            return "SUPERSEDED"
    project = get(db, "projects", state["project_id"])
    if (project_input(project) != state["input"] or project["status"] not in ("DRAFT", "ACTIVE")
            or any(not row["enabled"] for row in db.list("settings", "setting_id", "execution"))):
        return "SUSPENDED"
    if state.get("direct", {}).get("hold"):
        return "NEEDS_OWNER"
    return None


def live(db, state):
    error = denial(db, state)
    require(not error, error, 403)


def participant(db, cap):
    declaration = get(db, "host_capabilities", cap)["declaration"]
    require(fingerprint(declaration["identity"]) == cap, "actor declaration mismatch", 403)
    return declaration


def authorize(db, pid, spec):
    return _open(db, pid, spec, None)


def _open(db, pid, spec, draft):
    require(db.backend == "sqlite", "planning pilot requires local SQLite")
    require(_enabled(), "planning pilot is disabled", 403)
    config = Brief.model_validate(spec)
    require(config.search_until > now(), "expired search or authorization", 403)
    spec = config.model_dump(mode="json")
    if not config.panel_policy:
        spec.pop("panel_policy")  # Preserve the authorization digest of existing projects.
    with db.transaction():
        locked(db)
        project = get(db, "projects", pid)
        inputs = project_input(project)
        reject_secret([spec, inputs])
        stamp = fingerprint([pid, inputs, spec] if draft is None else [pid, inputs, spec, draft["scope"]])
        existing = case_for(db, pid)
        if draft and (draft.get("iteration") or "initial_roster" in draft):
            stamp = engineering_grant(dict(project_id=pid, input=inputs, spec=spec, engineering=draft))
        if draft is None:
            require("engineering" not in project["metadata"], "use engineering intake")
        if existing and (draft is None or existing["stage"] != "SCOPING"):
            require(existing["authorization"] == stamp and not existing["revoked"]
                    and existing["stage"] != "ARCHIVED", "project already bound")
            return existing["opening"]
        if draft and draft.get("iteration"):
            from .iteration import check_history
            require(project["status"] == "DRAFT" and existing["engineering"] == draft, "round changed")
            check_history(db, existing)
        else:
            require(project["status"] == "DRAFT" and not db.list("tasks", "project_id", pid)
                    and not db.list("responsibility_nodes", "project_id", pid), "empty draft required")
        people = {config.lead, config.reviewer, *config.executors, *(e.actor for e in config.experts)}
        identities = [participant(db, cap)["identity"] for cap in people]
        for key in ("agent_id", "provider_session_id"):
            require(len({i[key] for i in identities}) == len(people), "independent identities required", 403)
        if draft is not None and (draft.get("proposed_staffing") or draft.get("staffing_selection") not in (None, "auto")):
            require(spec.get("staffing"), "owner requested a staffing mode; profile required", 422)
        if draft is not None and spec.get("staffing"):
            from .staffing_evidence import bind
            draft["staffing_advice"] = bind(db, pid, spec, draft)
        opening = {"project_id": pid, "stage": "BASELINE", "authorization": stamp, "notice": NOTICE}
        initial = {**opening, "spec": spec, "input": inputs, "opening": opening,
                  "revoked": False, "calls": [], "pending": None, "baseline": None, "cards": {},
                  "budget": {"requests": 0, "tokens": 0, "reserved": 0, "cash_micros": 0},
                  "paths": 0, "duplicates": 0, "panel": None, "blockers": [], "history": [],
                  "bindings": {}, "feedback": {}, "holds": {}}
        if draft is None:
            db.insert("planning_cases", initial)
            emit(db, pid, "PLANNING_AUTHORIZED", {"authorization": stamp, "mode": "OFFLINE"})
        else:
            existing.update(initial, engineering=draft)
            persist(db, existing, "WORKBENCH_UPDATED", mode="PLANNING_ONLY")
        return opening


def sources(state, actor):
    spec = state["spec"]
    if actor in (spec["lead"], spec["reviewer"]):
        from ..native_admission import original_binding
        if ("direct" in state or original_binding(state.get("engineering", {}))) and state["stage"] in (
                "PROPOSE", "REVIEW_PLAN"):
            return spec["materials"] + panel.observations(state)
        return spec["materials"]
    if state["stage"] == "CHANGE_ADVICE":
        change = state["changes"][state["current_change"]]
        refs = change["access"].get(actor, {}).get("sources", [])
    else:
        refs = next((e["sources"] for e in spec["experts"] if e["actor"] == actor), [])
        if state["stage"] == "FIRST" and spec.get("panel_policy") == "EVIDENCE_V2":
            meeting = state["panel"]
            focus = {e["source"] for e in meeting["invites"] if e["actor"] == actor}
            refs = set(refs) & (set(meeting["evidence"]) | focus)
        elif "direct" in state and state["stage"] == "DEBATE":
            refs = set(refs) & {"brief", *(e["source"] for e in state["panel"]["invites"])}
    return [item for item in spec["materials"] if item["id"] in refs]


def evidence(state, actor, refs):
    allowed = {item["id"] for item in sources(state, actor)}
    require(refs and set(refs) <= allowed, "evidence outside approved material set", 403)


def _original_stamp(state, call, digest):
    return fingerprint([state["project_id"], state["engineering"]["iteration"]["id"], call["ticket"],
                        call["actor"], call["kind"], digest])


def original(db, state, rid):
    record = get(db, "planning_records", rid)
    call = next((r for r in state["calls"] if r["ticket"] == rid), None)
    require(call and call.get("receipt", {}).get("accepted") and record["actor"] == call["actor"]
            and record["kind"] == call["kind"] and record["project_id"] == state["project_id"] and
            fingerprint(record["answer"]) == record["stamp"], "missing or altered planning original")
    if state.get("engineering", {}).get("iteration"):
        require(call.get("original_stamp") == _original_stamp(state, call, record["stamp"]),
                "sealed design original changed", 403)
    return record["answer"]


def work(db, state):
    from . import explore, panel
    spec = state["spec"]
    if state["stage"] == "BASELINE":
        return spec["lead"], Baseline, "独立预审，提出当前最佳可执行基准，列出已有机制、证据和风险。", {}
    if state["stage"] in explore.SEARCH:
        return explore.work(db, state)
    if state["stage"] in panel.STAGES:
        return panel.work(db, state)
    if state["stage"] in ("PROPOSE", "REVIEW_PLAN"):
        result = delivery.work(db, state)
        if "direct" in state:
            from .drafts import draft_work
            return draft_work(*result, state["history"])
        return result
    if state["stage"] in feedback.STAGES:
        if state["stage"] != "CHANGE_ADVICE":
            require(not panel.unresolved(state), "unresolved change objection")
        return feedback.work(db, state)
    raise HTTPException(409, "no pending planning work")


def advance(db, state, call, reply):
    from . import explore, panel
    if call["kind"] == "BASELINE":
        evidence(state, call["actor"], reply["evidence"])
        for mechanism in reply["mechanisms"]:
            explore.canonical(mechanism)
        state.update(baseline=call["ticket"], stage="EXPLORE")
        if "engineering" in state:
            state.update(stage="TRIAGE", search_stop="SCOPE_SUPPLIED")
        return
    if state["stage"] in explore.SEARCH:
        return explore.advance(db, state, call, reply)
    if state["stage"] in panel.STAGES:
        return panel.advance(db, state, call, reply)
    if state["stage"] in ("PROPOSE", "REVIEW_PLAN"):
        if "direct" in state:
            from .drafts import prepare
            prepare(db, state, call, reply)
        return delivery.advance(db, state, call, reply)
    if state["stage"] in feedback.STAGES:
        return feedback.advance(db, state, call, reply)
    raise HTTPException(409, "unexpected planning transition")


def root_request(state, call):
    root = state.get("direct", state.get("engineering", {})).get("dot")
    if root and call["kind"] in ("TRIAGE", "PROPOSE"):
        return {**root, "ticket": call["ticket"], "kind": call["kind"]}


def packet(db, state, call):
    actor, model, instruction, context = work(db, state)
    require(actor == call["actor"] and call["kind"] == state["stage"], "stale work")
    scoped = state["spec"].get("panel_policy") == "EVIDENCE_V2" and call["kind"] in ("FIRST", "DEBATE")
    brief = {} if scoped else {"input": state["input"], "quality": state["spec"]["quality"]}
    if "engineering" in state and not scoped:
        brief["scope"] = state["engineering"]["scope"]
    if target := root_request(state, call):
        brief["return_to_dot"] = target
        instruction = "你是根协调者 Dot，亲自完成本次决策。" + instruction
        if call["kind"] == "PROPOSE" and "direct" in state:
            instruction += ("任务应直接描述交付、必要原始资料和验收要求，不要给执行者安排转交、请示或重复决策。"
                            "反事实推演用假设情景表述，验收项也只要求分析，不得指示对业务记录做实际操作。")
    schema = model.model_json_schema()
    if "direct" in state and call["kind"] == "PROPOSE":
        instruction += ("decisions 覆盖 selected 的全部编号。每项任务的 directions 只填采纳的可用编号，"
                        "机制原文会交给执行者。仅用基准时填 directions=[]，执行说明写入 description。")
        field = schema["$defs"]["Step"]["properties"]["directions"]
        allowed = sorted(set(context["selected"]) - set(context["blocked_directions"]))
        if allowed:
            field["items"]["enum"] = allowed
        else:
            field["maxItems"] = 0
    if "direct" in state and call["kind"] in ("REPAIR", "REFINE"):
        instruction += "原样保留 mechanism_key。用 parents=[] 由 Kernel 关联前稿，或填写唯一允许的前稿编号。"
        schema["properties"]["parents"]["items"]["enum"] = [state["current"]]
    return {**{k: call[k] for k in ("ticket", "actor", "kind", "reserved_tokens")},
            "mode": "OFFLINE", "rights": RIGHTS, "instruction": instruction,
            **brief, "materials": sources(state, actor),
            "context": context, "reply_schema": schema, "expires_at": state["spec"]["expires_at"],
            "notice": NOTICE}


def reserve(db, pid, actor, key, kind):
    from . import explore
    key = TypeAdapter(Key).validate_python(key)
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        require_session(state, actor)
        live(db, state)
        for old in state["calls"]:
            if old["key"] == key:
                debt = state.get("engineering", {}).get("cold_held_original") or {}
                require(old["ticket"] != debt.get("old"), "original unresolved call is historical only")
                require((old["actor"], old["kind"]) == (actor, kind), "reservation key conflict")
                if old.get("receipt"):
                    return old["receipt"]
                require(not explore.expired(state, now()), "search expired, settle pending work only")
                return packet(db, state, old)
        require(not state["pending"], "settle outstanding work before booking again")
        explore.expire(state, now())
        owner, _, _, _ = work(db, state)
        require(kind == state["stage"] and actor == owner, "wrong planning step or actor", 403)
        participant(db, actor)
        used, limit = state["budget"], state["spec"]["budget"]
        reserve_tokens = limit["max_call_tokens"]
        # Keep a numerical reservation for unreported usage even with no operator ceiling.
        require(uncapped(state) or (used["requests"] < limit["requests"]
                and used["tokens"] + used.get("unmeasured_reserved", 0) + reserve_tokens <= limit["tokens"]),
                "insufficient planning budget")
        call = {"ticket": new_id(), "actor": actor, "kind": kind, "key": key, "reserved_tokens": reserve_tokens,
                "reserved_at": now().isoformat()}
        result = packet(db, state, call)
        call["input_hash"] = fingerprint(result)
        state["pending"] = call["ticket"]
        state["calls"].append(call)
        used["requests"] += 1
        used["reserved"] = reserve_tokens
        persist(db, state, "PLANNING_RESERVED", ticket=call["ticket"], kind=kind, reserved=reserve_tokens)
        return result


def settle(db, pid, actor, ticket, usage, answer, failed=False):
    from . import explore
    measured = usage if isinstance(usage, ImportedUsage) else Usage.model_validate(usage)
    require(type(failed) is bool and isinstance(answer, dict), "structured answer required", 422)
    data = measured.model_dump()
    reject_secret(data)
    digest = fingerprint([actor, ticket, data, failed, answer])
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        require_session(state, actor)
        require(not isinstance(measured, ImportedUsage) or "direct" in state or "engineering" in state,
                "host import not authorized", 403)
        call = next((r for r in state["calls"] if r["ticket"] == ticket), None)
        require(call and call["actor"] == actor, "unknown booking or wrong actor", 403)
        if not failed:
            require(data.get("from_dot") == root_request(state, call), "wrong or missing root decision receipt", 403)
        if "receipt" in call:
            require(call["digest"] == digest, "conflicting settlement")
            return call["receipt"]
        require(state["pending"] == ticket, "not pending")
        require(not any(r.get("usage", {}).get("ref") == measured.ref for r in state["calls"]),
                "receipt already charged")
        total = None if measured.input_tokens is None else measured.input_tokens + measured.output_tokens
        used = state["budget"]
        if total is None:
            # Missing host telemetry consumes the full allowance without fabricating a usage reading.
            used["unmeasured_reserved"] = used.get("unmeasured_reserved", 0) + call["reserved_tokens"]
        used.update(reserved=0, tokens=used["tokens"] + (total or 0),
                    cash_micros=used["cash_micros"] + measured.cash_micros)
        state["pending"] = None
        outcome = denial(db, state)
        if not outcome and state["stage"] in explore.SEARCH and not state.get("panel_scoring"):
            explore.expire(state, now())
            if state["stage"] == "TRIAGE":
                outcome = "SEARCH_EXPIRED"
        if measured.cash_micros or (total is not None and total > call["reserved_tokens"] and not uncapped(state)):
            state["revoked"] = True
            outcome = "OVER_LIMIT"
        if not outcome and failed:
            outcome = "FAILED"
        def finish(current, result, *, continuing=False):
            receipt = {"ticket": ticket, "stage": "ACTIVE" if continuing else current["stage"],
                       "outcome": result, "accepted": result == "ACCEPTED", "notice": NOTICE}
            current["calls"][-1].update(receipt=receipt, digest=digest, usage=data, settled_at=now().isoformat())
            persist(db, current, "PLANNING_SETTLED", ticket=ticket, outcome=result, tokens=total,
                    cash_micros=measured.cash_micros, kind=call["kind"])
            return receipt

        if not outcome:
            # Charge invalid replies too. Only commit state changes after validation.
            proposed = deepcopy(state)
            try:
                reject_secret(answer)
                require(fingerprint(packet(db, state, call)) == call["input_hash"], "work changed")
                _, model, _, _ = work(db, state)
                reply = model.model_validate(answer).model_dump(mode="json")
                advance(db, proposed, call, reply)
                automatic = ("engineering" in proposed and call["kind"] == "REVIEW_CHANGE"
                             and proposed["stage"] == "CHANGE_APPROVAL" and not feedback.delta(db, proposed))
            except (ValueError, HTTPException):
                outcome = "INVALID"
            else:
                if automatic:
                    db._local.db.execute("SAVEPOINT revision")
                if proposed.get("engineering", {}).get("iteration"):
                    proposed["calls"][-1]["original_stamp"] = _original_stamp(proposed, call, fingerprint(reply))
                db.insert("planning_records", {"record_id": ticket, "project_id": pid, "actor": actor,
                          "kind": call["kind"], "answer": reply, "stamp": fingerprint(reply)})
                receipt = finish(proposed, "ACCEPTED", continuing=automatic)
                if not automatic:
                    return receipt
                try:
                    feedback.reapprove(db, pid, proposed["changes"][proposed["current_change"]]["decision"])
                    return receipt
                except (ValueError, HTTPException):
                    # The new binding failed. Roll it back without losing usage or the retry receipt.
                    db._local.db.execute("ROLLBACK TO revision")
                    outcome = "INVALID"
                finally:
                    db._local.db.execute("RELEASE revision")
        return finish(state, outcome)


def card(db, pid, direction):
    from . import explore
    state = get(db, "planning_cases", pid)
    index = state["cards"].get(direction)
    require(index, "direction unavailable", 404)
    idea = explore.content(db, state, direction)
    assessments = [original(db, state, key) for key in index["events"]]
    refs = set(idea["evidence"])
    history = {}
    if "draft" in index:
        draft = original(db, state, index["draft"])
        challenges = [original(db, state, key) for key in index["checks"]]
        history.update(draft=draft, challenges=challenges)
        for note in [draft, *challenges]:
            refs.update(note["evidence"])
            if note["idea"]:
                refs.update(note["idea"]["evidence"])
    for record in assessments:
        refs.update(record["evidence"])
    return {"direction": direction, "index": index, "idea": idea, "assessments": assessments, **history,
            "evidence": [m for m in state["spec"]["materials"] if m["id"] in refs], "notice": NOTICE}


def view(db, pid, status=None):
    from . import explore, panel
    state = get(db, "planning_cases", pid)
    if state["stage"] == "SCOPING":
        from . import engineering
        return {**engineering.status(state), "next": None, "orders": [], "reason": denial(db, state)}
    explore.expire(state, now())
    result = {k: state[k] for k in ("project_id", "stage", "authorization", "budget", "revoked", "pending", "notice")}
    result["baseline"] = original(db, state, state["baseline"]) if state["baseline"] else None
    result["cards"] = {k: c for k, c in state["cards"].items() if status is None or c["status"] == status}
    result["selected"] = explore.selected(state)
    result["search_stop"] = state.get("search_stop")
    result.update(panel.summary(state))
    result.update(delivery.summary(db, state))
    result.update(holds=state["holds"], feedback={k: v["event"] for k, v in state["feedback"].items()})
    if state.get("current_change"):
        result["change"] = state["changes"][state["current_change"]]
    result["next"] = None
    stop = denial(db, state)
    if stop == "NEEDS_OWNER" and state["stage"] in ("PROPOSE", "REVIEW_PLAN") and not state["pending"]:
        result["returnable_proposal"] = state["proposal"]
    if not stop:
        if state["pending"]:
            if not explore.expired(state, now()):
                result["next"] = {k: state["calls"][-1][k] for k in ("actor", "kind", "key")}
        elif (state["stage"] in {"BASELINE", "PROPOSE", "REVIEW_PLAN"} | explore.SEARCH | panel.STAGES | feedback.STAGES
              and (not panel.unresolved(state, for_review=True) or state["stage"] in panel.STAGES | {"ASSESS", "CHANGE_ADVICE"})):
            actor, _, _, _ = work(db, state)
            used = {c["key"] for c in state["calls"]}
            seq = len(used) + 1
            while f"work-{seq}" in used:
                seq += 1
            result["next"] = {"actor": actor, "kind": state["stage"], "key": f"work-{seq}"}
    return result


def close(db, pid, reason, *, archive):
    reason = TypeAdapter(Text).validate_python(reason)
    reject_secret(reason)
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        if archive:
            require("engineering" not in state, "engineering registration must remain protected", 403)
            require(not state["pending"] and not state["bindings"] and
                    get(db, "projects", pid)["status"] == "DRAFT", "cannot discard debt or a live plan")
            state["stage"] = "ARCHIVED"
        state.update(revoked=True, stop_reason=reason)
        persist(db, state, "PLANNING_ARCHIVED" if archive else "PLANNING_REVOKED")
        return {"stage": state["stage"], "revoked": True}


from . import continuation, delivery, feedback, panel


COMMANDS = {
    "workflow-defer-test": continuation.design_gate_defer,
    "workflow-request-implementation": continuation.request,
    "workflow-approve-implementation": continuation.approve,
    "workflow-confirm-candidate-test": continuation.confirm_test,
    "planning-card": card,
    "planning-keep": feedback.keep,
    "planning-feedback": feedback.record, "planning-reopen": feedback.reopen,
    "planning-reapprove": feedback.reapprove,
    "planning-approve": delivery.approve, "planning-return": delivery.send_back,
    "planning-activate": delivery.activate,
    "planning-unavailable": panel.unavailable, "planning-resolve": panel.resolve,
    "planning-open": authorize, "planning-reserve": reserve, "planning-settle": settle,
    "planning-view": view,
    "planning-revoke": lambda db, pid, reason: close(db, pid, reason, archive=False),
    "planning-archive": lambda db, pid, reason: close(db, pid, reason, archive=True),
}
