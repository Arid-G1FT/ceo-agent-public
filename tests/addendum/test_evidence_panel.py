"""Opt-in expert work orders, immutable drafts, scoped counterexamples and selection."""
import json

import pytest

from tests.addendum.plan_case import Pilot


@pytest.fixture
def p(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    pilot = Pilot(lab, target=1, panel_policy="EVIDENCE_V2")
    for member in pilot.spec["experts"]:
        member["sources"] = ["brief", "rule", "test"]
    return pilot


def draft(p, key, source, **kw):
    return p.note(idea={**p.idea(key, evidence=[source]), **kw}, evidence=[source])


def challenge(p, ticket, revision=None, **kw):
    return p.note(action="PIVOT" if revision else "COUNTER", targets=[ticket["context"]["target"]],
                  condition="旧版本号与新规则同批", expected="应该拒绝陈旧版本", test="替换版本再校验",
                  idea=revision, evidence=["brief", "rule", "test"], issue="TEST", **kw)


def seal(p):
    p.panel()
    first = p.do("FIRST", draft(p, "audit-key", "rule"), "design")
    second = p.do("FIRST", draft(p, "diff", "test"), "ops")
    return first["ticket"], second["ticket"]


def test_distinct_primary_sources_and_shared_boundaries(p):
    p.baseline()
    p.explore()
    reply = p.triage("CONFLICT", ("design", "ops"))
    reply["invites"][1]["source"] = "rule"
    assert not p.finish(p.book("TRIAGE"), reply)["accepted"]
    p.do("TRIAGE", p.triage("CONFLICT", ("design", "ops")))
    work = p.book("FIRST", "design")
    assert {m["id"] for m in work["materials"]} == {"brief", "rule"}
    assert "dependency" in work["context"]["avoid"]
    assert "SECRET_RECOMMENDATION" not in str(work)
    assert "回放显示漏传" not in str(work) and "SENSITIVE_LEAD_NOTE" not in str(work)
    assert not p.finish(work, draft(p, "wrong", "test"))["accepted"]
    assert not p.finish(p.book("FIRST", "design"), draft(p, "uncited", "brief"))["accepted"]
    p.do("FIRST", draft(p, "sealed-one", "rule"), "design")
    second = p.book("FIRST", "ops")
    assert {m["id"] for m in second["materials"]} == {"brief", "test"}
    assert "sealed-one" not in json.dumps(second) and "sealedone" not in str(p.view())
    assert "佣金规则已变更" not in str(second)


def test_different_ids_for_same_material_do_not_count_as_new_evidence(p):
    p.spec["materials"][2]["summary"] = " 佣金规则已变更。"
    p.baseline()
    p.explore()
    assert not p.finish(p.book("TRIAGE"), p.triage("CONFLICT", ("design", "ops")))["accepted"]


def test_private_source_keeps_idea_and_mechanism_out_of_other_packet(p):
    p.spec["experts"][0]["sources"] = ["brief", "rule"]
    p.spec["experts"][1]["sources"] = ["brief", "test"]
    p.baseline()
    p.do("EXPLORE", p.idea("classified", evidence=["rule"]))
    p.assess()
    p.do("TRIAGE", p.triage("CONFLICT", ("design", "ops")))
    p.do("FIRST", draft(p, "design-private", "rule"), "design")
    work = p.book("FIRST", "ops")
    assert "classified" not in str(work)
    assert p.finish(work, draft(p, "ops-private", "test"))["accepted"]
    work = p.book("DEBATE", "design")
    assert "ops-private" not in str(work)
    assert work["context"]["target"] == work["context"]["own"]


def test_revision_replaces_one_slot_without_disclosing_it_and_routes_peer_check(p):
    first, second = seal(p)
    debate = p.book("DEBATE", "design")
    ctx = debate["context"]
    assert ctx["own"] != ctx["target"]
    assert ctx["options"][ctx["target"]]["idea"]["mechanism_key"] == "diff"
    assert not any(k in str(ctx) for k in (first, second, p.ids["ops"], p.ids["design"]))
    reply = challenge(p, debate, p.idea("new-proof"))
    assert p.finish(debate, reply)["accepted"]
    assert "new-proof" not in str(p.view())
    other = p.book("DEBATE", "ops")
    assert "new-proof" not in str(other) and "audit-key" in str(other)
    assert p.finish(other, challenge(p, other))["accepted"]
    work = p.book("ASSESS")
    assert work["context"]["idea"]["mechanism_key"] == "new-proof"
    checks = work["context"]["checks"]
    assert len(checks) == 1 and checks[0]["test"] == "替换版本再校验"
    assert checks[0]["challenged"] == "按依赖装配材料 audit-key"
    assert not p.finish(work, p.rating(work))["accepted"]
    assert p.assess(verdict="REFUTED", explanation="旧版仍能通过")["accepted"]
    assert p.assess(verdict="UNRESOLVED", explanation="待重放")["accepted"]
    view = p.view()
    assert view["stage"] == "PROPOSE" and len(view["cards"]) == 3
    assert view["cards"][debate["ticket"]]["status"] == "REJECTED"
    assert view["cards"][second]["status"] == "RESERVE"
    assert view["cards"][debate["ticket"]]["draft"] == first
    assert view["cards"][debate["ticket"]]["checks"] == [other["ticket"]]
    assert len(view["selected"]) == 1 and not view["budget"]["reserved"]
    assert p.lab.db.get("planning_records", first)["answer"]["idea"]["mechanism_key"] == "audit-key"
    receipt = p.run("card", direction=debate["ticket"])
    assert receipt["draft"]["idea"]["mechanism_key"] == "audit-key"
    assert receipt["idea"]["mechanism_key"] == "new-proof"
    assert receipt["challenges"][0]["condition"] == "旧版本号与新规则同批"
    assert receipt["assessments"][0]["verdict"] == "REFUTED"
    assert {m["id"] for m in receipt["evidence"]} == {"brief", "rule", "test"}


@pytest.mark.parametrize("verdict, duplicate, status", [
    ("UNRESOLVED", False, "RESERVE"),
    ("UNRESOLVED", True, "DUPLICATE"),
    ("REFUTED", False, "REJECTED"),
    ("SURVIVES", False, "REJECTED"),
])
def test_panel_counterexample_preserves_unresolved_without_bypassing_vetoes(p, verdict, duplicate, status):
    first, second = seal(p)
    for who in ("design", "ops"):
        turn = p.book("DEBATE", who)
        assert p.finish(turn, challenge(p, turn, blocking=who == "ops"))["accepted"]
    counter = "版本边界反例"
    assert p.assess(verdict=verdict, explanation="核对版本边界", counterexample=counter,
                    matches_baseline=duplicate)["accepted"]
    assert p.assess(verdict="SURVIVES", explanation="其余检查通过")["accepted"]
    view = p.view()
    card = view["cards"][first]
    assert card["status"] == status and first not in view["selected"] and second in view["selected"]
    assert view["unresolved"] == [turn["ticket"]] and not view["next"]
    assert not p.lab.db.list("tasks") and not view["budget"]["reserved"]
    if status == "RESERVE":
        assert card["counterexample"] == counter and card["reason"] == "核对版本边界"
        original = p.run("card", direction=first)["assessments"][0]
        assert original["verdict"] == verdict and original["counterexample"] == counter


def test_challenge_cannot_target_an_unrelated_card_or_create_an_extra_seat(p):
    seal(p)
    for mutate in (lambda r, c: r.update(targets=[c["own"]]), lambda r, c: r.update(targets=[]),
                   lambda r, c: r.pop("expected"), lambda r, c: r.update(action="PIVOT"),
                   lambda r, c: r.update(idea=p.idea("extra"))):
        ticket = p.book("DEBATE", "design")
        answer = challenge(p, ticket)
        mutate(answer, ticket["context"])
        assert not p.finish(ticket, answer)["accepted"]
    assert p.view()["stage"] == "DEBATE" and not p.view()["budget"]["reserved"]


def test_identical_mechanism_under_another_key_and_punctuation_is_caught(p):
    p.panel()
    a = p.do("FIRST", draft(p, "renamed", "rule", mechanism="按依赖装配材料 DEPENDENCY。"), "design")
    p.do("FIRST", draft(p, "audit", "test"), "ops")
    for who in ("design", "ops"):
        w = p.book("DEBATE", who)
        assert p.finish(w, challenge(p, w))["accepted"]
    for _ in range(2):
        assert p.assess(verdict="SURVIVES", explanation="反例无法复现")["accepted"]
    assert p.view()["cards"][a["ticket"]]["status"] == "DUPLICATE"


def test_expert_cannot_resubmit_baseline_by_changing_only_its_key(p):
    p.base["mechanisms"] = ["统一传递abcde"]
    p.panel()
    rid = p.do("FIRST", draft(p, "renamed", "rule", mechanism="统一传递 ABCDE。"), "design")["ticket"]
    p.do("FIRST", draft(p, "audit", "test"), "ops")
    for who in ("design", "ops"):
        w = p.book("DEBATE", who)
        assert p.finish(w, challenge(p, w))["accepted"]
    assert p.assess(verdict="SURVIVES", explanation="反例无法复现")["accepted"]
    card = p.view()["cards"][rid]
    assert card["status"] == "DUPLICATE" and card["matches_baseline"]


def test_focused_experts_only_receive_approved_brief_not_raw_project_fields(p):
    p.spec["quality"] = "PRIVATE_QUALITY"
    p.panel()
    for kind in ("FIRST", "DEBATE"):
        for who, source in (("design", "rule"), ("ops", "test")):
            w = p.book(kind, who)
            assert "减少项目输入量" not in str(w) and "PRIVATE_QUALITY" not in str(w)
            assert "保证业务约束" in str(w)
            answer = draft(p, who, source) if kind == "FIRST" else challenge(p, w)
            assert p.finish(w, answer)["accepted"]
    assert p.book("ASSESS")["quality"] == "PRIVATE_QUALITY"


def test_pivots_keep_both_challenges_in_owner_summary(p):
    seal(p)
    for who in ("design", "ops"):
        w = p.book("DEBATE", who)
        assert p.finish(w, challenge(p, w, p.idea(who), challenge="反例-" + who))["accepted"]
    for _ in range(2):
        assert p.assess(verdict="SURVIVES", explanation="反例无法复现")["accepted"]
    p.do("PROPOSE", p.proposal())
    assert p.review_plan()["accepted"]
    assert p.view()["summary"]["dissent"] == ["反例-design", "反例-ops"]


def test_degraded_panel_preserves_first_draft_and_blocking_objection(p):
    p.panel()
    draft_id = p.do("FIRST", draft(p, "audit", "rule"), "design")["ticket"]
    p.run("unavailable", actor=p.ids["ops"], reason="unavailable")
    w = p.book("DEBATE", "design")
    assert p.finish(w, challenge(p, w, blocking=True))["accepted"]
    assert p.assess(verdict="SURVIVES", explanation="可以查明")["accepted"]
    view = p.view()
    assert view["panel"]["outcome"] == "DEGRADED" and draft_id in view["selected"]
    assert view["unresolved"] == [w["ticket"]] and not view["next"]


def test_full_debate_grant_does_not_reveal_other_material_via_early_key(p):
    p.baseline()
    p.do("EXPLORE", p.idea("UNSEEN_OPS_MECHANISM", evidence=["test"]))
    p.assess()
    p.do("TRIAGE", p.triage("CONFLICT", ("design", "ops")))
    w = p.book("FIRST", "design")
    assert "UNSEEN_OPS_MECHANISM" not in str(w)
    assert p.finish(w, draft(p, "draft1", "rule"))["accepted"]
    p.do("FIRST", draft(p, "draft2", "test"), "ops")
    assert "UNSEEN_OPS_MECHANISM" in p.book("DEBATE", "design")["context"]["avoid"]


def test_unchecked_draft_cannot_be_selected_after_debate_absence(p):
    first, other = seal(p)
    w = p.book("DEBATE", "design")
    assert p.finish(w, challenge(p, w))["accepted"]
    p.run("unavailable", actor=p.ids["ops"], reason="lost contact")
    assert p.assess()["accepted"]
    assert p.assess(verdict="SURVIVES", explanation="反例不适用")["accepted"]
    assert p.view()["cards"][first]["status"] == "RESERVE"
    assert other in p.view()["selected"] and first not in p.view()["selected"]


def test_slot_exhaustion_is_rejected_at_triage(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab, panel_policy="EVIDENCE_V2", target=15, max_paths=15, duplicate_limit=16,
              budget={"requests": 48, "tokens": 48000, "cash_micros": 0, "max_call_tokens": 1000})
    p.baseline()
    for i in range(15):
        p.explore(f"topic-{i}")
    assert not p.finish(p.book("TRIAGE"), p.triage("CONFLICT", ("design", "ops")))["accepted"]
    assert p.view()["stage"] == "TRIAGE"


def test_empty_normalized_mechanism_never_enters_a_scoring_queue(p):
    p.baseline()
    invalid = {**p.idea("key"), "mechanism": "……！"}
    assert not p.finish(p.book("EXPLORE"), invalid)["accepted"]
    p.explore()
    p.do("TRIAGE", p.triage("CONFLICT", ("design", "ops")))
    assert not p.finish(p.book("FIRST", "design"), draft(p, "two", "rule", mechanism="。"))["accepted"]
    p.do("FIRST", draft(p, "audit", "rule"), "design")
    p.do("FIRST", draft(p, "change", "test"), "ops")
    debate = p.book("DEBATE", "design")
    assert not p.finish(debate, challenge(p, debate, invalid))["accepted"]
    assert p.view()["next"]["kind"] == "DEBATE"
