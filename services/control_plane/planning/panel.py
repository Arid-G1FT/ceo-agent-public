"""Selective consultation. No business leases. Sealed drafts precede anonymous debate."""
from services.control_plane.native_admission import original_binding

from copy import deepcopy

from pydantic import TypeAdapter

from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from . import evidence, live, original, persist, require, require_session, sources
from . import design, explore
from .contracts import Challenge, Debate, Material, Note, PeerNote, Refs, Text, Triage

STAGES = {"TRIAGE", "FIRST", "DEBATE"}


def agenda(db, state):
    designs = design.adopted(db, state)
    return {**({"designs": designs} if designs else {}),
            "baseline": original(db, state, state["baseline"]), "search_stop": state["search_stop"],
            "selected": {k: explore.content(db, state, k) for k in explore.selected(state)},
            "roundtable": state["spec"]["roundtable"], "pool": state["spec"]["experts"]}


def _invitation(state):
    return state["panel"]["queue"][0]


def _focused(state):
    return state["spec"].get("panel_policy") == "EVIDENCE_V2"


def _peer_points(state):
    receipt = state.get("engineering", {}).get("succession", {})
    return receipt.get("peer_policy") == "ENUM_V1" and _focused(state)


def _covered(db, state, actor):
    # At FIRST only return names visible under this stage's narrower material grant.
    allowed = {m["id"] for m in sources(state, actor)}
    base = original(db, state, state["baseline"])
    names = list(base["mechanisms"]) if set(base["evidence"]) <= allowed else []
    mechanisms = []
    for key in state["cards"]:
        idea = explore.content(db, state, key)
        if set(idea["evidence"]) <= allowed:
            names.append(idea["mechanism_key"])
            mechanisms.append(idea["mechanism"])
    return list(dict.fromkeys(names)), mechanisms


def _options(db, state, actor):
    allowed = {m["id"] for m in sources(state, actor)}
    result, aliases = {}, {}
    sealed = state["panel"]["drafts"]
    keys = [key for key in explore.selected(state) if key not in sealed] + list(sealed)
    for key in keys:
        note = original(db, state, key) if key in sealed else None
        if note and _peer_points(state) and "peer_summary" in note:
            # Only fixed-choice descriptors may cross material boundaries.
            from .contracts import PeerPoint
            own = next(i for i, rid in enumerate(sealed)
                       if get(db, "planning_records", rid)["actor"] == actor)
            if key not in (sealed[own], sealed[(own + 1) % len(sealed)]):
                continue
            alias = fingerprint([state["project_id"], key, actor])[:20]
            result[alias] = {"peer_summary": PeerPoint.model_validate(note["peer_summary"]).model_dump()}
            aliases[alias] = key
            continue
        idea = note["idea"] if note else explore.content(db, state, key)
        if note and not set(note["evidence"]) <= allowed:
            continue
        if idea and not set(idea["evidence"]) <= allowed:
            continue
        alias = fingerprint([state["project_id"], key, actor])[:20]
        entry = {k: note[k] for k in ("position", "challenge", "issue")} if note else {}
        if idea:
            entry["idea"] = {k: v for k, v in idea.items() if k != "parents"}
        result[alias] = entry
        aliases[alias] = key
    return result, aliases


def _pair(db, state, actor, aliases):
    drafts = state["panel"]["drafts"]
    own = next(i for i, k in enumerate(drafts) if get(db, "planning_records", k)["actor"] == actor)
    visible = {k: label for label, k in aliases.items()}
    # A lone expert challenges their own statement. Never broaden another expert's grants.
    target = next(k for k in drafts[own + 1:] + drafts[:own + 1] if k in visible)
    return visible[drafts[own]], visible[target]


def work(db, state):
    if state["stage"] == "TRIAGE":
        context = agenda(db, state)
        if design.required(state):
            return state["spec"]["lead"], Triage, (
                "本轮指定专业均须参加。按 pool 逐席填写 invites 的 actor、need 和授权材料 source，"
                "可共用依据。禁止 SKIP 或省略专业。问题及各席要求只写允许共享的需求。"), context
        if "direct" in state:
            context["pool"] = [dict(role=e["role"], actor=e["actor"], source=f"source{i}")
                               for i, e in enumerate(context["pool"])]
        if state.get("direct", {}).get("required_panel"):
            return (state["spec"]["lead"], Triage,
                    "机主明示召开专家会诊。说明待决问题，按不同依据邀请至少两位独立专家，不能 SKIP。", context)
        return (state["spec"]["lead"], Triage,
                "说明仍待决定的事和每位专家独有的依据。没有新增信息则 SKIP，禁止固定人数凑会。", context)
    if design.required(state):
        return design.work(db, state)
    invite = _invitation(state)
    actor = invite["actor"]
    role = next(e["role"] for e in state["spec"]["experts"] if e["actor"] == actor)
    context = {"role": role, "question": state["panel"]["question"], "need": invite["need"],
               "source": invite["source"]}
    if _focused(state):
        context["avoid"], mechanisms = _covered(db, state, actor)
        if state["stage"] == "FIRST":
            if _peer_points(state) and len(state["panel"]["invites"]) > 1:
                return actor, PeerNote, "独立密封首稿。peer_summary 从指定选项提取方案观点供相邻席匿名质询。", context
            return actor, Note, ("只用分配的证据独立提出可验证机制，标出未知条件。避开已有机制的同义改写。"
                                 "没有新路可只交反例。封存首稿。"), context
        context["options"], aliases = _options(db, state, actor)
        context["covered"] = mechanisms
        context["own"], context["target"] = _pair(db, state, actor, aliases)
        return actor, Challenge, ("针对指定匿名首稿构造反例，列出触发条件、应有结果与最小复验。"
                                  "复核新证据和重合机制，保留自己的首稿或以新方案替换自己的席位。"), context
    if state["stage"] == "FIRST":
        return actor, Note, "先独立判断，给出依据、最强反例和可选新机制。首稿提交后封存。", context
    context["options"], _ = _options(db, state, actor)
    return actor, Debate, "针对匿名方案质询、反证、组合或转向。明确未决项、证据与复议条件，不以票数裁决。", context


def _triage(state, call, reply):
    evidence(state, call["actor"], reply["evidence"])
    proposed = reply["invites"]
    reason = reply["reason"]
    wanted = set((state["spec"].get("staffing") or {}).get("specialties", []))
    if wanted:
        pool = {e["actor"]: e["role"] for e in state["spec"]["experts"]}
        require(reason != "SKIP" and {pool.get(i["actor"]) for i in proposed} >= wanted,
                "owner-required specialty consultation cannot be omitted", 403)
    required = state.get("direct", {}).get("required_panel", False)
    require(not required or len(proposed) >= 2, "owner requested independent consultation")
    if reason == "SKIP":
        require(not proposed and not reply["critical"], "cannot skip a required consultation")
    else:
        require(state["spec"]["roundtable"] and proposed, "panel disabled or no expert")
        pool = {e["actor"]: e for e in state["spec"]["experts"]}
        require(len({e["actor"] for e in proposed}) == len(proposed), "duplicate invitation")
        roles = set()
        for invite in proposed:
            expert = pool.get(invite["actor"])
            require(expert and invite["source"] in expert["sources"] and invite["source"] not in reply["evidence"],
                    "additional evidence required", 403)
            roles.add(expert["role"])
        if _focused(state):
            if "direct" in state:
                seats = {e["actor"]: f"source{i}" for i, e in enumerate(state["spec"]["experts"])}
                require(reply["evidence"] == ["brief"] and all(
                    seats[i["actor"]] == i["source"] for i in proposed), "wrong conversation evidence", 403)
            require(len(state["cards"]) + len(proposed) <= 16, "no remaining panel seats")
            materials = {m["id"]: m["summary"] for m in state["spec"]["materials"]}
            used = {explore.canonical(materials[k]) for k in reply["evidence"]}
            for invite in proposed:
                evidence(state, invite["actor"], reply["evidence"])
                source = explore.canonical(materials[invite["source"]])
                require(source not in used, "each invitation needs distinct evidence")
                used.add(source)
        if reason == "CONFLICT":
            require(len(roles) >= 2, "cross-domain conflict needs independent perspectives")
        if reason == "CONCENTRATED":
            require(len(explore.selected(state)) <= 1, "already diverse portfolio")
    state["panel"] = {**reply, "critical": required or reply["critical"],
                      "ticket": call["ticket"], "queue": deepcopy(proposed),
                      "drafts": [], "responses": [], "unavailable": [], "participants": 0,
                      "outcome": "OPEN" if proposed else "SKIPPED"}
    state["panel_queue"] = []
    state["stage"] = "FIRST" if proposed else "PROPOSE"


def _register_final(db, state, pending):
    panel = state["panel"]
    revisions = {}
    for rid in panel["responses"]:
        if pending and pending[0]["ticket"] == rid:
            call, reply = pending
        else:
            call = get(db, "planning_records", rid)
            reply = original(db, state, rid)
        if reply["idea"]:
            revisions[call["actor"]] = (rid, reply["idea"])
    for draft in panel["drafts"]:
        actor = get(db, "planning_records", draft)["actor"]
        rid, idea = revisions.get(actor, (draft, original(db, state, draft)["idea"]))
        if idea:
            call = {"actor": actor, "kind": "FIRST" if draft == rid else "DEBATE", "ticket": rid}
            state["panel_queue"].append(explore.add(state, call, idea))
            checks = [k for k, v in panel.get("targets", {}).items() if v == draft]
            state["cards"][rid].update(draft=draft, checks=checks)


def _next(db, state, pending=None):
    panel = state["panel"]
    panel["queue"].pop(0)
    if panel["queue"]:
        return
    if state["stage"] == "FIRST":
        # Open all first-round originals together. Never put a draft in the shared index early.
        # In V2 the slots stay private until every response or absence has been recorded.
        for rid in (() if _focused(state) else panel["drafts"]):
            if pending and rid == pending[0]["ticket"]:
                call, reply = pending
            else:
                reply = original(db, state, rid)
                call = {"ticket": rid, "kind": "FIRST", "actor": get(db, "planning_records", rid)["actor"]}
            if reply["idea"]:
                state["panel_queue"].append(explore.add(state, call, reply["idea"]))
        panel["unsealed_count"] = 0
        panel["queue"] = [e for e in panel["invites"] if e["actor"] not in panel["unavailable"]]
        panel["participants"] = len(panel["drafts"])
        if panel["queue"]:
            state["stage"] = "DEBATE"
            return
    if _focused(state):
        _register_final(db, state, pending)
    panel["outcome"] = "DEGRADED" if panel["unavailable"] else "HELD"
    state["panel_scoring"] = True
    explore.next_path(state)


def advance(db, state, call, reply):
    if design.required(state):
        if call["kind"] == "TRIAGE":
            return design.begin(db, state, call, reply)
        return design.advance(db, state, call, reply)
    if call["kind"] == "TRIAGE":
        _triage(state, call, reply)
        return
    panel, actor, rid = state["panel"], call["actor"], call["ticket"]
    evidence(state, actor, reply["evidence"])
    focused = _focused(state)
    if focused and call["kind"] == "FIRST":
        source = _invitation(state)["source"]
        require(source in reply["evidence"] and (not reply["idea"] or source in reply["idea"]["evidence"]),
                "primary evidence must be cited")
    if reply["idea"]:
        evidence(state, actor, reply["idea"]["evidence"])
        require(not reply["idea"]["parents"], "only anonymous option references allowed")
        explore.canonical(reply["idea"]["mechanism_key"])
        if focused:
            explore.canonical(reply["idea"]["mechanism"])
        require(len(state["cards"]) + panel.get("unsealed_count", 0) < 16, "card limit")
    if reply["blocking"]:
        state["blockers"].append({"id": rid, "issue": reply["issue"], "detail": reply["challenge"],
                                  "evidence": reply["evidence"], "reopen": reply["reopen"]})
    if call["kind"] == "FIRST":
        panel["drafts"].append(rid)
        if reply["idea"]:
            panel["unsealed_count"] = panel.get("unsealed_count", 0) + 1
        _next(db, state, (call, reply))
        return
    options, aliases = _options(db, state, actor)
    targets = reply["targets"]
    require(len(set(targets)) == len(targets) and set(targets) <= options.keys(), "unknown option")
    if focused:
        _, target = _pair(db, state, actor, aliases)
        require(targets == [target] and bool(reply["idea"]) == (reply["action"] == "PIVOT"),
                "challenge the assigned draft and replace only your own slot")
        panel.setdefault("targets", {})[rid] = aliases[target]
        panel["responses"].append(rid)
        _next(db, state, (call, reply))
        return
    if reply["action"] == "COMBINE":
        require(len(targets) == 2 and reply["idea"] and all(aliases[t] in state["cards"] for t in targets),
                "two idea parents required")
    if reply["idea"]:
        idea = {**reply["idea"], "parents": [aliases[t] for t in targets if aliases[t] in state["cards"]]}
        state["panel_queue"].append(explore.add(state, call, idea))
        state["stage"] = "DEBATE"
    panel["responses"].append(rid)
    _next(db, state)


def unavailable(db, pid, actor, reason):
    reason = TypeAdapter(Text).validate_python(reason)
    reject_secret(reason)
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        require_session(state, actor)
        live(db, state)
        require(not design.required(state), "required specialist cannot be skipped")
        require(not state["pending"] and state["stage"] in ("FIRST", "DEBATE")
                and _invitation(state)["actor"] == actor, "no such outstanding expert")
        panel = state["panel"]
        panel["unavailable"].append(actor)
        panel.setdefault("failures", {})[actor] = reason
        if panel["critical"]:
            state["blockers"].append({"id": fingerprint([pid, actor, "missing"]), "issue": "FACT",
                                      "detail": reason, "evidence": [], "reopen": _invitation(state)["need"]})
        _next(db, state)
        persist(db, state, "PLANNING_DEGRADED", actor=actor)
        return {"stage": state["stage"], "degraded": True}


def pending_tests(state):
    """These are claims for review, never experimental evidence until a bound owner receipt."""
    if not state.get("engineering", {}).get("iteration"):
        return []
    return [{"objection": b["id"], "detail": b["detail"], "reopen": b["reopen"], **b["pending_test"]}
            for b in state["blockers"] if b.get("pending_test") and "resolution" not in b and
            b["issue"] == "TEST" and "change" not in b]


def stage_test(db, pid, body):
    """The private root can report an actual observation, not sign or resolve the objection."""
    from .contracts import Key
    require(body.keys() in ({"objection", "evidence", "summary"},
                            {"objection", "evidence", "summary", "supersedes"}), "invalid observation", 422)
    key = TypeAdapter(Key).validate_python(body["objection"])
    refs = TypeAdapter(Refs).validate_python(body["evidence"])
    text = TypeAdapter(Text).validate_python(body["summary"])
    require(text.strip() and all(c.isprintable() or c in "\n\t" for c in text), "invalid observation text", 422)
    reject_secret([refs, text])
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        live(db, state)
        root = state["spec"]["lead"]
        require_session(state, root)
        work = state.get("engineering", {})
        require(work.get("iteration") and (original_binding(work) or {}).get("method") == "PRIVATE_ROOT_PLANNING_ONLY"
                and not work.get("receipt") and not state["pending"] and state["stage"] == "PROPOSE",
                "observation requires an unapproved native iteration", 403)
        issue = next((b for b in state["blockers"] if b["id"] == key), None)
        require(issue and issue["issue"] == "TEST" and key in unresolved(state) and "change" not in issue,
                "only an open test observation is eligible", 403)
        evidence(state, root, refs)
        report = {"summary": text.strip(), "evidence": refs}
        previous = issue.get("pending_test")
        if previous and all(previous[k] == v for k, v in report.items()):
            return {"status": "PENDING_OWNER", "version": previous["version"]}
        prior = previous["version"] if previous else None
        require(body.get("supersedes") == prior, "refresh the previous observation")
        report["version"] = fingerprint([pid, state["authorization"], key, root, prior, report])
        if previous:
            state["history"].append({"superseded_test": previous, "objection": key})
        issue["pending_test"] = report
        persist(db, state, "WORKBENCH_UPDATED", operation="pending_test", objection=key, version=report["version"])
        return {"status": "PENDING_OWNER", "version": report["version"]}


def signed_tests(state):
    work = state.get("engineering", {})
    receipt = work.get("receipt") or {}
    tests = pending_tests(state)
    if (tests and not state["revoked"] and receipt.get("test_digest") == fingerprint(tests)
            and receipt.get("build") == original_binding(work)["build"]
            and receipt.get("instance") == original_binding(work)["instance"]
            and receipt.get("method") == "WINDOWS_HELLO" and receipt.get("action") == "approve"
            and receipt.get("project_id") == state["project_id"] and receipt.get("iteration") == work["iteration"]
            and receipt.get("decision") == state["decision"] and receipt.get("proposal") == state["proposal"]):
        return tests
    return []


def unresolved(state, *, for_review=False):
    from .drafts import workflow41
    deferred = workflow41()
    open_ids = [b["id"] for b in state["blockers"]
                if not b.get("resolution") and not (deferred and b.get("candidate_gate"))]
    if not state.get("engineering", {}).get("iteration"):
        return open_ids
    covered = pending_tests(state) if for_review and state["stage"] in (
        "PROPOSE", "REVIEW_PLAN", "AWAITING_APPROVAL") else signed_tests(state)
    covered_ids = {t["objection"] for t in covered}
    return [key for key in open_ids if key not in covered_ids]


def observations(state):
    verified = [b["resolution"]["experiment"] for b in state["blockers"] if "experiment" in b.get("resolution", {})]
    return verified + [dict(id="test-" + t["version"][:32], version=t["version"], kind="EXPERIMENT",
                            summary=t["summary"]) for t in signed_tests(state)]


def resolve(db, pid, objection, method, evidence, rationale, *, experiment=None):
    rationale = TypeAdapter(Text).validate_python(rationale)
    evidence = TypeAdapter(Refs).validate_python(evidence)
    reject_secret([rationale, evidence])
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        require_session(state, "OWNER" if method == "CEO" or experiment is not None else state.get("spec", {}).get("lead"))
        live(db, state)
        require(state["stage"] in ("PROPOSE", "CHANGE_DRAFT") and not state["pending"], "not awaiting resolution")
        issue = next((b for b in state["blockers"] if b["id"] == objection), None)
        require(issue and not issue.get("pending_test") and objection in unresolved(state),
                "unknown, staged or resolved objection")
        required = {"FACT": "EVIDENCE", "TEST": "EXPERIMENT", "CEO": "CEO"}[issue["issue"]]
        require(required == method, "wrong resolution authority", 403)
        refs = {m["id"]: m["kind"] for m in state["spec"]["materials"]}
        resolution = {"method": method, "evidence": evidence, "rationale": rationale}
        if experiment is not None:
            # Owner CLI only. A direct request starts with quotes and no test runs.
            # Bind a new observation to this objection without changing the initial grants.
            require(("direct" in state or original_binding(state.get("engineering", {})))
                    and state["stage"] == "PROPOSE" and method == "EXPERIMENT",
                    "unexpected experiment", 403)
            reject_secret(experiment)
            run = Material.model_validate(experiment)
            require(run.kind == "EXPERIMENT" and run.id in evidence and run.id not in refs and
                    all(old["id"] != run.id for old in observations(state)) and
                    run.version == fingerprint([pid, objection, run.id, run.summary]),
                    "wrong experiment reference or version", 403)
            refs[run.id] = run.kind
            resolution["experiment"] = run.model_dump()
        require(set(evidence) <= refs.keys() and
                (method != "EXPERIMENT" or any(refs[k] == "EXPERIMENT" for k in evidence)),
                "unverified resolution evidence")
        issue["resolution"] = resolution
        persist(db, state, "PLANNING_OBJECTION_RESOLVED", objection=objection, method=method)
        return {"remaining": unresolved(state)}


def summary(state):
    panel = state["panel"]
    if not panel:
        return {}
    visible = state["stage"] != "FIRST"
    public = {k: panel[k] for k in ("reason", "question", "rationale", "outcome", "participants")}
    if panel.get("iteration") and panel["outcome"] == "HELD":
        public["adopted"] = {}
        for expert in state["spec"]["experts"]:
            rid = panel["latest"][expert["actor"]]
            public["adopted"][rid] = {"role": expert["role"], "reason": state["cards"][rid]["reason"]}
    return {"panel": public,
            "objections": state["blockers"] if visible else [],
            "unresolved": unresolved(state) if visible else []}
