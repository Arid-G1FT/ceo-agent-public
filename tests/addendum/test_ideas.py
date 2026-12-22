import json
from datetime import timedelta

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now
from services.control_plane.domain import DomainError
from tests.addendum.plan_case import Pilot


@pytest.fixture
def case(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab)
    p.baseline()
    return p


def test_zero_new_directions_is_a_valid_stop(case):
    p = case
    first = p.explore("  SuM-marY  ")
    second = p.explore("shorter", matches_baseline=True)
    view = p.view()
    assert view["stage"] == "TRIAGE" and view["search_stop"] == "DUPLICATES"
    assert view["selected"] == []
    assert [view["cards"][k]["status"] for k in (first, second)] == ["DUPLICATE"] * 2
    assert view["cards"][second]["reason"] and view["cards"][second]["reconsider"]
    assert len(p.view(status="DUPLICATE")["cards"]) == 2
    with pytest.raises(HTTPException):
        p.book("EXPLORE")


def test_owner_can_inspect_original_and_evidence_but_only_from_own_archive(case):
    p = case
    old = p.explore("summary", matches_baseline=True)
    card = p.run("card", direction=old)
    assert card["idea"]["effect"] == "减少输入量" and card["index"]["status"] == "DUPLICATE"
    assert card["index"]["matches_baseline"] and card["evidence"][0]["version"] == "1"
    assert card["assessments"][0]["reason"] and "SENSITIVE_LEAD_NOTE" not in json.dumps(card)
    other = Pilot(p.lab)
    other.baseline()
    with pytest.raises(HTTPException):
        other.run("card", direction=old)
    p.explore("summary", counterexample="漏传约束")
    p.do("TRIAGE", p.triage())
    p.approved()
    brief = p.view()["summary"]
    assert list(brief["baseline_variants"]) == [old] and not brief["new_choices"]
    assert brief["baseline_variants"][old]["effect"] == "减少输入量"
    assert "SENSITIVE_LEAD_NOTE" not in str(brief)


def test_sealed_card_not_available_by_known_receipt_before_last_independent_draft(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab, target=1)
    p.panel()
    first = p.do("FIRST", p.note(idea=p.idea("sealed")), "design")
    with pytest.raises(HTTPException):
        p.run("card", direction=first["ticket"])
    p.do("FIRST", p.note(), "ops")
    assert p.run("card", direction=first["ticket"])["idea"]["mechanism_key"] == "sealed"


def test_missing_critique_and_duplicate_comparisons_block_selection(case):
    p = case
    first = p.explore()
    duplicate = p.do("EXPLORE", p.idea("graph"))["ticket"]
    assert not p.assess(different_from={})["accepted"]
    assert p.view()["cards"][duplicate]["status"] == "PENDING"
    work = p.book("ASSESS")
    reply = p.rating(work)
    del reply["logic"]
    assert not p.finish(work, reply)["accepted"]
    assert p.assess(different_from={first: False})["accepted"]
    assert p.view()["cards"][duplicate]["status"] == "DUPLICATE"
    checker = p.explore("code")
    third = p.explore("typed")
    assert set(p.view()["selected"]) == {first, checker, third}
    assert p.view()["search_stop"] == "TARGET"


def test_focus_one_repair_then_swap_blind_comparison(case):
    p = case
    a = p.explore(clarity=2, repair_focus="clarity")
    assert p.view()["cards"][a]["status"] == "NEEDS_REPAIR"
    ticket = p.book("REPAIR")
    assert ticket["context"]["focus"] == "clarity"
    b = p.finish(ticket, p.idea(mechanism="dependency", effect="节省 10%"))["ticket"]
    assert p.assess(refine=True)["accepted"]
    c = p.do("REFINE", p.idea(mechanism="dependency", effect="节省 20%"))["ticket"]
    assert p.assess(clarity=5, refine=True)["accepted"]
    pairs = []
    for _ in range(2):
        blind = p.book("BLIND")
        pair = blind["context"]["options"]
        assert len(pair) == 2 and all(k not in json.dumps(pair) for k in (a, b, c, p.ids["lead"]))
        pairs.append(pair)
        chosen = "FIRST" if pair[0]["effect"] == "节省 20%" else "SECOND"
        assert p.finish(blind, {"winner": chosen, "reason": "更高收益", "evidence": ["brief"]})["accepted"]
    assert pairs[0] == list(reversed(pairs[1]))
    cards = p.view()["cards"]
    assert cards[a]["status"] == cards[b]["status"] == "REPLACED"
    assert cards[c]["direction"] == a and cards[c]["version"] == 3 and cards[c]["parents"] == [b]
    assert p.view()["selected"] == [c] and p.view()["stage"] == "EXPLORE"
    original = p.lab.db.get("planning_records", a)
    with pytest.raises(DomainError):
        p.lab.db.update("planning_records", a, {"answer": {}})
    assert p.lab.db.get("planning_records", a) == original


@pytest.mark.parametrize("risk", ["position", "lost_novelty", "critical"])
def test_refinement_cannot_replace_a_better_parent(case, risk):
    p = case
    old = p.explore(refine=True)
    new = p.do("REFINE", p.idea(effect="代价更低"))["ticket"]
    changes = {"position": {}, "lost_novelty": {"novelty": 3},
               "critical": {"counterexample": "更新佣金时遗漏约束"}}[risk]
    assert p.assess(clarity=5, **changes)["accepted"]
    if risk == "position":
        for _ in range(2):
            p.do("BLIND", {"winner": "FIRST", "reason": "偏好首位", "evidence": ["brief"]})
    assert p.view()["cards"][new]["status"] == "REJECTED"
    assert p.view()["selected"] == [old]


def test_branch_combine_reserve_and_project_isolation(case):
    p = case
    a = p.explore()
    b = p.do("EXPLORE", p.idea("test", parents=[a]))["ticket"]
    assert p.assess(feasibility=1)["accepted"]
    c = p.do("EXPLORE", p.idea("code", parents=[a]))["ticket"]
    assert p.assess()["accepted"]
    d = p.do("EXPLORE", p.idea("hybrid", parents=[a, c]))["ticket"]
    assert p.assess()["accepted"]
    cards = p.view()["cards"]
    assert cards[b]["status"] == "RESERVE" and cards[c]["parents"] == [a]
    assert cards[b]["direction"] != cards[c]["direction"]
    assert cards[d]["parents"] == [a, c]
    other = Pilot(p.lab)
    other.baseline()
    assert not other.finish(other.book("EXPLORE"), other.idea("replay", parents=[a]))["accepted"]
    assert not other.finish(other.book("EXPLORE"), other.idea(evidence=["unknown"]))["accepted"]
    assert not other.view()["cards"]


def test_time_limit_and_retry_ceiling(case, monkeypatch):
    p = case
    first = p.explore(clarity=2, repair_focus="clarity")
    second = p.do("REPAIR", p.idea())["ticket"]
    assert p.assess(clarity=2, repair_focus="clarity")["accepted"]
    assert p.view()["stage"] == "EXPLORE" and not p.view()["selected"]
    assert p.view()["cards"][second]["status"] == "REJECTED"
    assert p.view()["cards"][first]["status"] == "REJECTED"
    monkeypatch.setattr("services.control_plane.planning.now", lambda: now() + timedelta(minutes=61))
    assert p.view()["search_stop"] == "TIME"
    with pytest.raises(HTTPException):
        p.book("EXPLORE")
