"""One mechanism per iteration. Grades are structured host judgments, not inferred from prose."""
import unicodedata
from datetime import datetime

from . import evidence, original, require
from .contracts import Assessment, BlindVote, Idea, TestedAssessment

DIMENSIONS = ("novelty", "difference", "logic", "clarity", "value", "feasibility")
SEARCH = {"EXPLORE", "REPAIR", "REFINE", "ASSESS", "BLIND"}


def canonical(key):
    normalized = unicodedata.normalize("NFKC", key).casefold()
    name = "".join(c for c in normalized if c.isalnum())
    require(name, "mechanism key must identify a mechanism", 422)
    return name


def content(db, state, key):
    answer = original(db, state, key)
    return answer["idea"] if "idea" in answer else answer


def selected(state):
    return [k for k, c in state["cards"].items() if c["status"] == "SELECTED"]


def expired(state, clock):
    return (state["stage"] in SEARCH and not state.get("panel_scoring")
            and clock >= datetime.fromisoformat(state["spec"]["search_until"]))


def expire(state, clock):
    if not state["pending"] and expired(state, clock):
        for c in state["cards"].values():
            if c["status"] in ("PENDING", "NEEDS_REPAIR"):
                c.update(status="RESERVE", reason="TIME", reconsider="需要新的评议预算")
        state.update(stage="TRIAGE", search_stop="TIME")


def comparisons(state):
    card = state["cards"][state["current"]]
    return {key: c["mechanism"] for key, c in state["cards"].items()
            if c["direction"] != card["direction"] and c["status"] != "PENDING"}


def blind_order(state):
    new = state["current"]
    old = state["cards"][new]["parents"][0]
    flip = (int(new.replace("-", "")[-1], 16) % 2 + len(state["votes"])) % 2
    return [old, new] if not flip else [new, old]


def work(db, state):
    spec, stage = state["spec"], state["stage"]
    if stage == "ASSESS" and (state.get("panel") or {}).get("iteration"):
        from . import design
        return design.work(db, state)
    context = {"baseline": original(db, state, state["baseline"])}
    lead = spec["lead"]
    if stage == "EXPLORE":
        context["archive"] = {k: {f: c[f] for f in ("mechanism", "status", "reason")}
                              for k, c in state["cards"].items()}
        context["avoid"] = [c["mechanism"] for c in state["cards"].values()]
        return lead, Idea, ("本轮只给出一条不同的因果机制。先找最昂贵的假设或可消除的步骤，再从依赖、"
                            "确定性计算或分工切入。避免重述已有机制，提出能推翻假设的最小实验。"), context
    card = state["cards"][state["current"]]
    if stage == "BLIND":
        options = [{k: v for k, v in content(db, state, rid).items() if k != "parents"} for rid in blind_order(state)]
        return lead, BlindVote, "独立检查证据、可试性和价值。只看本次两份匿名卡，无法分胜负时选 TIE。", {"options": options}
    context["idea"] = content(db, state, state["current"])
    if stage == "ASSESS":
        context["compare"] = comparisons(state)
        if card.get("checks"):
            draft = original(db, state, card["draft"])
            context["checks"] = []
            for rid in card["checks"]:
                challenge = original(db, state, rid)
                test = {k: challenge[k] for k in ("condition", "challenge", "expected", "test", "evidence")}
                test["challenged"] = draft["idea"]["mechanism"] if draft["idea"] else draft["position"]
                context["checks"].append(test)
            return lead, TestedAssessment, ("逐项检验反例是否仍适用于最终方案。说明判定依据。"
                                            "已证伪则拒绝，未决则保留，反例不成立仍须通过原评分和判重。"), context
        return lead, Assessment, ("按 0 至 5 分独立评新意、机制差异、逻辑、清晰度、价值、可行性，3 分达标。"
                                  "逐项比较机制而非措辞。给出严重反例或唯一需要补的缺陷。"), context
    if stage == "REPAIR":
        context.update(focus=card["focus"], reason=card["reason"])
        return lead, Idea, "只修补指定缺陷，保留核心机制，复核变更影响。", context
    return lead, Idea, "保留机制与新意，优化验证成本或预期效果。新草稿单独提交。", context


def add(state, call, idea, *, revision=False):
    cards, rid, kind = state["cards"], call["ticket"], call["kind"]
    require(len(cards) < 16, "pilot candidate limit")
    evidence(state, call["actor"], idea["evidence"])
    parents = idea["parents"]
    require(len(set(parents)) == len(parents) and set(parents) <= cards.keys(), "unknown parent")
    mechanism = canonical(idea["mechanism_key"])
    if state["spec"].get("panel_policy") == "EVIDENCE_V2":
        canonical(idea["mechanism"])
    direction, version = rid, 1
    if revision:
        parent = state["current"]
        previous = cards[parent]
        require(not parents or parents == [parent], "wrong revision ancestry")
        require(mechanism == previous["mechanism"] and previous["version"] < 3, "revision boundary")
        parents, direction, version = [parent], previous["direction"], previous["version"] + 1
    cards[rid] = {"direction": direction, "version": version, "parents": parents,
                  "author": call["actor"], "operation": kind, "mechanism": mechanism,
                  "status": "PENDING", "reason": "待评", "reconsider": "未完成评分", "events": []}
    state.update(current=rid, stage="ASSESS")
    return rid


def next_path(state):
    if state.get("panel_scoring"):
        if state["panel_queue"]:
            state.update(current=state["panel_queue"].pop(0), stage="ASSESS")
        else:
            state.update(panel_scoring=False, stage="PROPOSE")
        return
    spec = state["spec"]
    if len(selected(state)) >= spec["target"]:
        reason = "TARGET"
    elif state["duplicates"] >= spec["duplicate_limit"]:
        reason = "DUPLICATES"
    elif state["paths"] >= spec["max_paths"] or len(state["cards"]) >= 16:
        reason = "PATHS"
    else:
        state["stage"] = "EXPLORE"
        return
    state.update(stage="TRIAGE", search_stop=reason)


def assess(db, state, call, reply):
    evidence(state, call["actor"], reply["evidence"])
    compare = comparisons(state)
    require(reply["different_from"].keys() == compare.keys(), "missing pairwise comparison")
    cards = state["cards"]
    card = cards[state["current"]]
    parent = cards[card["parents"][0]] if card["version"] > 1 else None
    scores = {k: reply[k] for k in DIMENSIONS}
    bad = [k for k, v in scores.items() if v < 3]
    baseline = {canonical(m) for m in original(db, state, state["baseline"])["mechanisms"]}
    matches_baseline = reply["matches_baseline"] or card["mechanism"] in baseline
    duplicate = matches_baseline or card["mechanism"] in compare.values() or not all(reply["different_from"].values())
    if "draft" in card:
        wording = canonical(content(db, state, state["current"])["mechanism"])
        matches_baseline |= wording in baseline
        duplicate |= matches_baseline or any(wording == canonical(content(db, state, key)["mechanism"]) for key in compare)
    card.update(scores=scores, reason=reply["reason"], reconsider=reply["reconsider"],
                evaluation=call["ticket"], counterexample=reply["counterexample"], matches_baseline=matches_baseline)
    card["events"].append(call["ticket"])
    state["duplicates"] = state["duplicates"] + 1 if duplicate else 0
    can_edit = len(cards) < 16 and card["version"] < 3 and not state.get("panel_scoring")
    if reply.get("verdict") == "REFUTED":
        card.update(status="REJECTED", reason=reply["explanation"], counterexample=reply["explanation"])
    elif reply["counterexample"] and reply.get("verdict") != "UNRESOLVED":
        card.update(status="REJECTED", reason=reply["counterexample"])
    elif duplicate:
        card.update(status="DUPLICATE", reason="已覆盖该机制。" + reply["reason"])
    elif "draft" in card and not card["checks"]:
        card.update(status="RESERVE", reason="尚无针对本席的反例检验", reconsider="补齐质询后复核")
    elif reply.get("verdict") == "UNRESOLVED":
        card.update(status="RESERVE", reason=reply["explanation"])
    elif parent and (scores["novelty"] < parent["scores"]["novelty"] or
                     scores["difference"] < parent["scores"]["difference"]):
        card.update(status="REJECTED", reason="新意或差异退化")
    elif (bad and not parent and can_edit and bad == [reply["repair_focus"]] and scores[bad[0]] == 2):
        card.update(status="NEEDS_REPAIR", focus=bad[0])
        state["stage"] = "REPAIR"
        return
    elif bad:
        card["status"] = "RESERVE" if bad == ["feasibility"] and not parent else "REJECTED"
    elif card["operation"] == "REFINE":
        state.update(stage="BLIND", votes=[])
        return
    else:
        if parent:
            parent.update(status="REPLACED", reason="修补稿通过")
        card["status"] = "SELECTED"
        if reply["refine"] and can_edit:
            state["stage"] = "REFINE"
            return
    if parent and parent["status"] == "NEEDS_REPAIR":
        parent.update(status="REJECTED", reason="修补后仍未达标")
    next_path(state)


def advance(db, state, call, reply):
    stage = call["kind"]
    if stage == "ASSESS":
        if (state.get("panel") or {}).get("iteration"):
            from . import design
            return design.advance(db, state, call, reply)
        assess(db, state, call, reply)
    elif stage == "BLIND":
        evidence(state, call["actor"], reply["evidence"])
        order = blind_order(state)
        winner = {"FIRST": order[0], "SECOND": order[1], "TIE": None}[reply["winner"]]
        card = state["cards"][state["current"]]
        card["events"].append(call["ticket"])
        state["votes"].append({"winner": winner, "order": order, "ticket": call["ticket"]})
        if len(state["votes"]) == 2:
            if all(v["winner"] == state["current"] for v in state["votes"]):
                state["cards"][card["parents"][0]].update(status="REPLACED", reason="交换次序均选精炼稿")
                card["status"] = "SELECTED"
            else:
                card.update(status="REJECTED", reason="盲比未稳定胜出")
            card["comparisons"] = state.pop("votes")
            next_path(state)
    else:
        if stage == "EXPLORE":
            state["paths"] += 1
        add(state, call, reply, revision=stage != "EXPLORE")
