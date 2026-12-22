import json
from datetime import timedelta

import pytest
from fastapi import HTTPException

from packages.contracts.schemas import now
from tests.addendum.plan_case import Pilot


@pytest.fixture
def p(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    return Pilot(lab, target=1)


def test_conditional_skip_and_explicit_switch(p):
    p.spec["roundtable"] = False
    p.baseline()
    p.explore()
    assert not p.finish(p.book("TRIAGE"), p.triage("GAP", ("ops",)))["accepted"]
    assert p.do("TRIAGE", p.triage())["stage"] == "PROPOSE"
    view = p.view()
    assert view["panel"]["outcome"] == "SKIPPED" and view["panel"]["rationale"]
    assert "DRAFT" == p.lab.db.get("projects", p.pid)["status"]
    with pytest.raises(HTTPException):
        p.book("FIRST", "ops")


def test_dynamic_members_need_distinct_information(p):
    p.baseline()
    p.explore()
    for reply in (p.triage("SKIP", ("design",)), p.triage("GAP"), p.triage("CONFLICT", ("ops",)),
                  p.triage("CONCENTRATED", ("ops", "ops")),
                  p.triage("GAP", ("worker",)), p.triage("GAP", ("ops",), evidence=["test"])):
        assert not p.finish(p.book("TRIAGE"), reply)["accepted"]
    assert p.do("TRIAGE", p.triage("GAP", ("design",)))["stage"] == "FIRST"
    assert p.do("FIRST", p.note(evidence=["rule"]), "design")["stage"] == "DEBATE"
    assert p.do("DEBATE", p.note(action="SUPPORT"), "design")["stage"] == "PROPOSE"
    assert p.view()["panel"]["participants"] == 1


def test_first_drafts_sealed_then_cross_examined_anonymously(p):
    p.panel()
    ticket = p.book("FIRST", "design", key="design-once")
    assert set(m["id"] for m in ticket["materials"]) == {"brief", "rule"}
    assert all(s not in json.dumps(ticket) for s in ("SECRET_RECOMMENDATION", "SENSITIVE_LEAD_NOTE", p.ids["ops"]))
    assert not p.finish(ticket, p.note(evidence=["test"]))["accepted"]
    first = p.do("FIRST", p.note(position="SEALED", idea=p.idea("source-check")), "design")
    assert first["stage"] == "FIRST" and "SEALED" not in json.dumps(p.view())
    assert "sourcecheck" not in str(p.view()["cards"])
    with pytest.raises(HTTPException):
        p.book("DEBATE", "design")
    second = p.book("FIRST", "ops")
    assert "SEALED" not in json.dumps(second) and "SECRET_RECOMMENDATION" not in json.dumps(second)
    assert p.finish(second, p.note(idea=p.idea("validator")))["stage"] == "DEBATE"
    debate = p.book("DEBATE", "design")
    assert all(k not in json.dumps(debate["context"]) for k in (p.ids["ops"], first["ticket"], "SECRET_RECOMMENDATION"))
    options = debate["context"]["options"]
    parents = [k for k, row in options.items() if row.get("idea") and row["idea"]["mechanism_key"] in
               ("source-check", "validator")]
    assert len(parents) == 2
    combo = p.finish(debate, p.note(action="COMBINE", targets=parents, idea=p.idea("paired")))
    assert combo["accepted"]
    p.do("DEBATE", p.note(action="QUESTION"), "ops")
    for _ in range(3):
        assert p.assess()["accepted"]
    summary = p.view()
    assert summary["stage"] == "PROPOSE"
    assert set(summary["cards"][combo["ticket"]]["parents"]) == {first["ticket"], second["ticket"]}
    assert summary["panel"]["outcome"] == "HELD"
    assert len(summary["selected"]) == 4


def test_counterexample_stays_open_until_suitable_evidence(p):
    p.panel()
    p.do("FIRST", p.note(evidence=["rule"]), "design")
    first = p.do("FIRST", p.note(evidence=["test"], blocking=True, issue="TEST"), "ops")
    p.do("DEBATE", p.note(action="SUPPORT"), "design")
    p.do("DEBATE", p.note(action="SUPPORT"), "ops")
    assert p.view()["unresolved"] == [first["ticket"]]
    with pytest.raises(HTTPException):
        p.book("PROPOSE")
    for method, refs in (("VOTE", ["brief"]), ("EXPERIMENT", ["brief"]), ("EVIDENCE", ["test"])):
        with pytest.raises((HTTPException, ValueError)):
            p.run("resolve", objection=first["ticket"], method=method, evidence=refs, rationale="多数通过")
    p.run("resolve", objection=first["ticket"], method="EXPERIMENT", evidence=["test"],
          rationale="补传后回放，必要规则已全部覆盖")
    assert not p.view()["unresolved"]
    assert p.view()["objections"][0]["reopen"]


def test_unavailable_expert_preserves_blocker_and_no_votes(p):
    p.baseline()
    p.explore()
    p.do("TRIAGE", p.triage("GAP", ("design",), critical=True))
    with pytest.raises(HTTPException):
        p.run("unavailable", actor=p.ids["ops"], reason="not assigned")
    p.run("unavailable", actor=p.ids["design"], reason="no available session")
    view = p.view()
    assert view["stage"] == "PROPOSE" and view["panel"]["outcome"] == "DEGRADED"
    assert view["panel"]["participants"] == 0 and view["unresolved"]
    with pytest.raises(HTTPException):
        p.book("PROPOSE")


def test_elapsed_search_charges_but_cannot_register_late_idea(p, monkeypatch):
    p.baseline()
    issued = p.book("EXPLORE")
    monkeypatch.setattr("services.control_plane.planning.now", lambda: now() + timedelta(minutes=61))
    receipt = p.finish(issued, p.idea())
    assert receipt["outcome"] == "SEARCH_EXPIRED" and not receipt["accepted"]
    assert p.view()["stage"] == "TRIAGE" and not p.view()["cards"]
    assert p.view()["budget"]["tokens"] == 20


def test_blocking_first_draft_keeps_queue_discoverable_until_resolution(p):
    p.panel()
    first = p.do("FIRST", p.note(idea=p.idea("verify"), blocking=True), "design")
    p.do("FIRST", p.note(), "ops")
    for who in ("design", "ops"):
        p.do("DEBATE", p.note(action="QUESTION"), who)
    task = p.view()["next"]
    assert task and task["kind"] == "ASSESS"
    assert p.assess()["accepted"]
    assert p.view()["next"] is None
    p.run("resolve", objection=first["ticket"], method="EVIDENCE", evidence=["rule"], rationale="变更已核验")
    assert p.view()["next"]["kind"] == "PROPOSE"


def test_expired_search_cannot_reissue_open_work_but_accepts_usage(p, monkeypatch):
    p.baseline()
    request = p.view()["next"]
    booking = p.run("reserve", **request)
    monkeypatch.setattr("services.control_plane.planning.now", lambda: now() + timedelta(minutes=61))
    assert p.view()["pending"] == booking["ticket"] and p.view()["next"] is None
    with pytest.raises(HTTPException):
        p.run("reserve", **request)
    assert p.finish(booking, p.idea())["outcome"] == "SEARCH_EXPIRED"
    assert p.view()["budget"]["reserved"] == 0 and p.view()["stage"] == "TRIAGE"


def test_manually_named_key_must_not_deadlock_next_step(p):
    p.start()
    assert p.finish(p.book("BASELINE", key="work-2"), p.base)["accepted"]
    request = p.view()["next"]
    assert request["key"] != "work-2"
    assert p.run("reserve", **request)["kind"] == "EXPLORE"
