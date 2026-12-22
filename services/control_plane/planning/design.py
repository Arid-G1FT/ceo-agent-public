"""Mandatory design consultation for a consented engineering iteration only."""
import re
from typing import Annotated, Literal

from pydantic import AfterValidator, StrictBool, model_validator

from services.control_plane.host_common import fingerprint
from . import engineering_grant, evidence, explore, original, participant, require
from .contracts import Form, Key, Refs, Text


def required(state):
    return bool(state.get("engineering", {}).get("iteration") and state.get("spec", {}).get("roundtable"))


def _substance(value):
    require(explore.canonical(value) not in {
        "todo", "tbd", "none", "na", "待定", "同上", "略", "无", "待补充", "占位"
    }, "placeholder in design record")
    return value


Detail = Annotated[Text, AfterValidator(_substance)]


class Design(Form):
    solution: Detail
    contract: Detail
    alternative: Detail | None = None
    no_alternative_reason: Detail | None = None
    tradeoff: Detail
    basis: Detail
    dependency: Detail
    risk: Detail
    mitigation: Detail
    validation: Detail

    @model_validator(mode="after")
    def substantive(self):
        require(bool(self.alternative) != bool(self.no_alternative_reason),
                "supply an alternative or explain why none is possible")
        parts = [explore.canonical(s) for s in self.model_dump(exclude_none=True).values()]
        require(len(parts) == len(set(parts)), "distinct design decisions required")
        # Reject explicit test-only submissions, not designs that discuss testing.
        require(not re.fullmatch(r"(?:仅|只)(?:做|执行|运行|进行)?(?:单元|回归|集成)?测试"
                                 r"(?:并(?:输出|提交|生成)(?:测试)?(?:结果|报告))?|tests?only|only(?:run)?tests?",
                                 explore.canonical(self.solution)), "tests alone are not a design")
        return self


class Draft(Form):
    design: Design
    evidence: Refs


class Question(Form):
    target: Key
    challenge: Detail
    condition: Detail
    expected: Detail
    test: Detail
    evidence: Refs
    blocking: StrictBool = False
    issue: Literal["FACT", "TEST", "CEO"] = "FACT"
    reopen: Text | None = None


class Revision(Draft):
    question: Key
    response: Detail


class Choice(Form):
    action: Literal["ADOPT", "RETURN"]
    reason: Detail


class Assessment(Form):
    decisions: dict[Key, Choice]
    evidence: Refs


def _public(db, state, fields, *, permitted=None):
    """Reject known identifiers and private quotes before storing a peer-visible field."""
    spec = state["spec"]
    shared = permitted if permitted is not None else spec["experts"][0]["sources"]
    reserved = [m["summary"] for m in spec["materials"] if m["id"] not in shared]
    for actor in (spec["lead"], spec["reviewer"], *spec["executors"], *(e["actor"] for e in spec["experts"])):
        reserved.extend([actor, participant(db, actor)["identity"]["provider_session_id"]])
    require(not any(s.casefold() in field.casefold() for field in fields for s in reserved),
            "remove identity or private material from shared text", 403)


def begin(db, state, call, reply):
    spec, iteration = state["spec"], state["engineering"]["iteration"]
    evidence(state, call["actor"], reply["evidence"])
    seats = {e["actor"]: e for e in spec["experts"]}
    invites = reply["invites"]
    require(iteration.get("id") and iteration.get("peer_policy") == "DESIGN_V1"
            and spec.get("panel_policy") == "EVIDENCE_V2", "shared design consultation not granted", 403)
    require(reply["reason"] != "SKIP" and len(invites) == len(seats) >= 2
            and {i["actor"] for i in invites} == seats.keys(), "every assigned specialist must participate")
    require(state["authorization"] == engineering_grant(state), "design authorization changed", 403)
    require(len({explore.canonical(s["role"]) for s in seats.values()}) == len(seats),
            "distinct specialties required")
    shared = set(spec["experts"][0]["sources"])
    require(all(set(e["sources"]) == shared for e in seats.values())
            and set(reply["evidence"]) <= shared and all(i["source"] in shared for i in invites),
            "design seats require the same explicit material grant", 403)
    for seat in invites:
        _public(db, state, [reply["question"], seat["need"]],
                permitted=set(reply["evidence"]) | {seat["source"]})
    state["panel"] = {**reply, "iteration": iteration["id"], "ticket": call["ticket"], "critical": True,
                      "queue": list(invites), "drafts": [], "responses": [], "participants": 0,
                      "unavailable": [], "outcome": "OPEN", "questions": {}, "latest": {}, "assessments": []}
    state["stage"] = "FIRST"


def _target(panel, actor):
    people = [i["actor"] for i in panel["invites"]]
    return people[(people.index(actor) + 1) % len(people)]


def _alias(panel, actor, rid):
    return fingerprint([panel["iteration"], actor, rid])[:20]


def _question(db, state, rid):
    note = original(db, state, rid)
    return {k: note[k] for k in ("challenge", "condition", "expected", "test")}


def _designs(db, state):
    panel = state["panel"]
    result = {}
    for expert in state["spec"]["experts"]:
        actor = expert["actor"]
        rid = panel["latest"][actor]
        revision = original(db, state, rid)
        require(revision.get("question") == _alias(panel, actor, panel["questions"][actor]),
                "revision belongs to another seat")
        result[rid] = {"actor": actor, "role": expert["role"], "design": revision["design"],
                       "evidence": revision["evidence"], "response": revision["response"],
                       "question": _question(db, state, panel["questions"][actor])}
    return result


def adopted(db, state):
    """Stable revision IDs, also used as the handoff's directions."""
    panel = state.get("panel")
    if not required(state) or not panel or panel["outcome"] != "HELD":
        return {}
    designs = _designs(db, state)
    choices = original(db, state, panel["assessments"][-1])["decisions"]
    require(designs.keys() == choices.keys() == set(explore.selected(state))
            and all(choices[rid]["action"] == "ADOPT" and state["cards"][rid]["author"] == item["actor"]
                    for rid, item in designs.items()), "incomplete design selection")
    return {rid: {**item, "reason": choices[rid]["reason"]} for rid, item in designs.items()}


def review_context(db, state):
    """Bind the reviewer's exact final designs to their first drafts, questions and earlier decisions."""
    if not required(state):
        return {}
    panel = state["panel"]
    roles = {s["actor"]: s["role"] for s in state["spec"]["experts"]}
    drafts = {seat["actor"]: rid for seat, rid in zip(panel["invites"], panel["drafts"], strict=True)}
    accepted = set(panel["drafts"] + panel["responses"] + panel["assessments"])
    records = {}
    for call in state["calls"]:
        rid, actor = call["ticket"], call["actor"]
        if rid not in accepted:
            continue
        answer = original(db, state, rid)
        item = {"role": roles.get(actor, "根协调者"), "kind": call["kind"], "original": answer}
        if call["kind"] == "DEBATE" and "design" in answer:
            item.update(question_id=panel["questions"][actor], draft_id=drafts[actor])
        records[rid] = item
    require(records.keys() == accepted, "incomplete specialist record")
    return {"designs": adopted(db, state), "design_records": records}


def work(db, state):
    panel = state["panel"]
    iteration = state["engineering"]["iteration"]
    require(iteration.get("peer_policy") == "DESIGN_V1" and panel["iteration"] == iteration.get("id")
            and state["authorization"] == engineering_grant(state),
            "design sharing grant changed", 403)
    if state["stage"] == "ASSESS":
        return state["spec"]["lead"], Assessment, (
            "逐席比较方案与替代方案，核查依据、反例和原作者的修订。decisions 的键覆盖 designs 的全部编号，"
            "逐项写明 ADOPT 或 RETURN 的具体取舍。纯测试、套话、复制或缺少可实施设计必须退回。"), {
            "designs": _designs(db, state)}
    invite = panel["queue"][0]
    actor = invite["actor"]
    role = next(e["role"] for e in state["spec"]["experts"] if e["actor"] == actor)
    context = {"role": role, "question": panel["question"], "need": invite["need"], "source": invite["source"]}
    if state["stage"] == "FIRST":
        context["design_phase"] = "DRAFT"
        return actor, Draft, (
            "独立密封设计。design 写具体方案、输入输出契约、备选和取舍、依据、依赖、风险与对策、可证伪验证。"
            "alternative 与 no_alternative_reason 只填一个。evidence 引用 source。只测不设计、复制和占位均无效。"
            "方案将匿名共享，勿写身份、私有信息或原文。"), context
    if len(panel["questions"]) < len(panel["invites"]):
        others = {}
        for seat, rid in zip(panel["invites"], panel["drafts"], strict=True):
            if seat["actor"] == actor:
                continue
            draft = original(db, state, rid)["design"]
            alias = _alias(panel, actor, rid)
            others[alias] = {k: draft[k] for k in ("solution", "contract", "dependency", "risk", "mitigation")}
            if seat["actor"] == _target(panel, actor):
                context["target"] = alias
        context.update(design_phase="CHALLENGE", designs=others)
        return actor, Question, ("针对 target 指定的匿名方案提出具体反例。原样返回 target。写出触发条件、"
                                 "预期与最小验证。阻塞时附 issue、reopen。勿写身份或材料原文。"), context
    qid = panel["questions"][actor]
    context.update(design_phase="REVISE", question_id=_alias(panel, actor, qid),
                   counterexample=_question(db, state, qid),
                   previous=original(db, state, panel["latest"][actor])["design"])
    if panel["assessments"]:
        decisions = original(db, state, panel["assessments"][-1])["decisions"]
        context["return_reason"] = decisions[panel["latest"][actor]]["reason"]
    return actor, Revision, ("原作者逐项回应反例和退回意见，question 原样填 question_id，response 说明取舍，"
                             "design 提交完整修订稿，至少修改一项实质设计。保留依据，勿写身份。"), context


def _idea(design, refs):
    return {"mechanism": design["solution"], "mechanism_key": design["solution"], "parents": [],
            "delta": design["tradeoff"], "value": design["basis"], "experiment": design["validation"],
            "evidence": refs}


def advance(db, state, call, reply):
    actor, rid, panel = call["actor"], call["ticket"], state["panel"]
    evidence(state, actor, reply["evidence"])
    if state["stage"] == "ASSESS":
        return _assess(db, state, rid, reply)
    reply.setdefault("blocking", False)
    if "design" in reply:
        draft = reply["design"]
        _public(db, state, [s for s in draft.values() if s])
        require(panel["queue"][0]["source"] in reply["evidence"], "cite assigned material")
        for other, key in panel["latest"].items():
            previous = original(db, state, key)["design"]
            if other == actor:
                require(any(explore.canonical(draft[f]) != explore.canonical(previous[f]) for f in
                            ("solution", "contract", "dependency", "mitigation", "tradeoff")), "revision required")
            else:
                require(explore.canonical(draft["solution"]) != explore.canonical(previous["solution"]),
                        "copied design")
        reply["idea"] = _idea(draft, reply["evidence"])
        if state["stage"] == "FIRST":
            panel["drafts"].append(rid)
        else:
            require(reply["question"] == _alias(panel, actor, panel["questions"][actor]), "wrong question")
            panel["responses"].append(rid)
        panel["latest"][actor] = rid
    else:
        target = _target(panel, actor)
        require(reply["target"] == _alias(panel, actor, panel["latest"][target]), "wrong challenge target")
        _public(db, state, [reply[k] for k in ("challenge", "condition", "expected", "test")])
        reply.update(idea=None, action="COUNTER")
        if reply["blocking"]:
            require(reply["reopen"], "blocking objection requires a reopen condition")
            state["blockers"].append({"id": rid, "issue": reply["issue"], "detail": reply["challenge"],
                                      "evidence": reply["evidence"], "reopen": reply["reopen"]})
        panel["questions"][target] = rid
        panel["responses"].append(rid)
    panel["queue"].pop(0)
    if panel["queue"]:
        return
    if state["stage"] == "FIRST" or "design" not in reply:
        panel.update(queue=list(panel["invites"]), participants=len(panel["drafts"]))
        state["stage"] = "DEBATE"
    else:
        state.update(stage="ASSESS", panel_scoring=True)


def _assess(db, state, rid, reply):
    panel, choices = state["panel"], reply["decisions"]
    require(choices.keys() == set(panel["latest"].values()), "decide every current revision")
    panel["assessments"].append(rid)
    panel["queue"] = [seat for seat in panel["invites"]
                      if choices[panel["latest"][seat["actor"]]]["action"] == "RETURN"]
    if panel["queue"]:
        _public(db, state, [choice["reason"] for choice in choices.values() if choice["action"] == "RETURN"])
        state["stage"] = "DEBATE"
        return
    for seat, draft in zip(panel["invites"], panel["drafts"], strict=True):
        actor = seat["actor"]
        key = panel["latest"][actor]
        explore.add(state, {"ticket": key, "actor": actor, "kind": "DEBATE"}, original(db, state, key)["idea"])
        state["cards"][key].update(status="SELECTED", draft=draft, checks=[panel["questions"][actor]],
                                   reason=choices[key]["reason"], events=[rid], evaluation=rid, reconsider="",
                                   design_iteration=panel["iteration"])
    panel["outcome"] = "HELD"
    state.update(stage="PROPOSE", panel_scoring=False)
