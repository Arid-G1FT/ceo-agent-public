import pytest
from fastapi import HTTPException

from tests.addendum.plan_case import Pilot


@pytest.fixture
def p(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    pilot = Pilot(lab, target=1)
    pilot.skip()
    pilot.receipt = pilot.activate(receivers=("developer", "worker"), dependencies=False)
    pilot.a, pilot.b = [t["task_id"] for t in pilot.receipt["tasks"]]
    return pilot


def report(p, kind="NEW_EVIDENCE", key="change-1", **changes):
    return p.run("feedback", event={"id": key, "task_id": p.a, "trigger": kind, "condition": "规则版本变化",
                                    "effect": "待验证", "outcome": "UNMEASURED", "evidence": ["rule"], **changes})


def reopen(p, *people):
    return p.run("reopen", event_id="change-1", actors=[p.ids[k] for k in people])


def change(p, **changes):
    return {"updates": {p.a: {"description": "根据最新约束重验", "receiver": p.ids["lead"],
                              "tools": ["text"], "retest": "测试新旧规则", "handoff": "改派已批准的执行人",
                              **changes}}, "evidence": ["rule"], "reason": "校验失败"}


def test_clarify_does_not_replan_or_permit_false_success(p):
    reply = report(p, "CLARIFY")
    assert reply["route"] == "DIRECT_CLARIFICATION"
    with pytest.raises(HTTPException):
        reopen(p, "developer")
    with pytest.raises(HTTPException):
        report(p, "OUTCOME", "unproven", outcome="PASSED")
    with pytest.raises(HTTPException):
        report(p, "REWORK", "none")
    assert p.view()["stage"] == "ACTIVE" and not p.view()["holds"]
    p.lab.claim(p.a, p.people["developer"])


def test_approved_partial_change_preserves_unrelated_binding(p):
    event = report(p)
    assert report(p) == event
    with pytest.raises(HTTPException):
        report(p, effect="different")
    with pytest.raises(HTTPException):
        reopen(p, "ops", "worker")
    opening = reopen(p, "developer")
    assert reopen(p, "developer") == opening
    assert set(opening["impact"]) == {p.a}
    impact = opening["impact"][p.a]
    assert {"previous_decision", "attempts", "budget", "permissions", "artifacts", "version"} <= impact.keys()
    p.lab.claim(p.a, p.people["developer"], status=409)
    unaffected = p.lab.claim(p.b, p.people["worker"])
    assert unaffected["task_input"]["planning"]["version"] == 1
    advice = p.book("CHANGE_ADVICE", "developer")
    assert set(advice["context"]["impact"]) == {p.a}
    assert p.finish(advice, p.note())["accepted"]
    assert not p.finish(p.book("CHANGE_DRAFT"), change(p, tools=["files"]))["accepted"]
    assert not p.finish(p.book("CHANGE_DRAFT"), change(p, receiver=p.ids["judge"]))["accepted"]
    p.do("CHANGE_DRAFT", change(p))
    with pytest.raises(HTTPException):
        p.book("REVIEW_CHANGE", "lead")
    work = p.book("REVIEW_CHANGE", "judge")
    result = p.finish(work, {"verdict": "ACCEPT", "proposal": work["context"]["proposal"],
                             "originals_verified": True, "boundary_verified": True,
                             "budget_verified": True, "evidence": ["rule"], "reason": "范围受限"})
    assert result["stage"] == "CHANGE_APPROVAL"
    version = p.view()["change"]["decision"]
    with pytest.raises(HTTPException):
        p.run("reapprove", decision=p.receipt["decision"])
    receipt = p.run("reapprove", decision=version)
    assert p.run("reapprove", decision=version) == receipt
    assert reopen(p, "developer") == opening
    assert p.view()["stage"] == "ACTIVE" and not p.view()["holds"]
    p.lab.claim(p.a, p.people["developer"], status=403)
    order = p.lab.claim(p.a, p.people["lead"])
    spec = order["task_input"]["planning"]
    assert spec["version"] == 2 and spec["decision"] == version
    assert p.lab.claim(p.b, p.people["worker"]) == unaffected
    assert len(p.lab.db.list("tasks", "project_id", p.pid)) == 2
    assert order["task_input"]["description"] == "根据最新约束重验"
    assert spec["retest"]
    assert p.view()["summary"]["execution_count"] == 2
    assert p.view()["summary"]["current_handoffs"][p.a]["receiver"] == p.ids["lead"]
    review_id = p.view()["change"]["review"]
    with p.lab.db.connect() as conn:
        conn.execute("UPDATE planning_records SET data=json_set(data,'$.stamp','bad') WHERE id=?", (review_id,))
    p.lab.claim(p.a, p.people["lead"], status=409)
    assert p.lab.claim(p.b, p.people["worker"]) == unaffected


def test_running_work_is_held_and_escalated_without_replay(p):
    work = p.lab.claim(p.a, p.people["developer"])
    report(p, "COUNTEREXAMPLE")
    change1 = reopen(p, "developer")
    assert change1["stage"] == "BLOCKED_CHANGE"
    assert change1["impact"][p.a]["attempts"] == [work["attempt_id"]]
    assert p.lab.db.get("decisions", change1["decision_id"])["status"] == "PENDING"
    assert reopen(p, "developer") == change1
    assert len(p.lab.db.list("decisions", "project_id", p.pid)) == 1
    p.lab.claim(p.a, p.people["developer"], status=409)
    p.lab.submit(work, status=409)
    p.lab.command(work, "heartbeat", 409, source_ref="tick", lease_seconds=60)
    p.lab.claim(p.b, p.people["worker"])
    assert len(p.lab.db.get("tasks", p.a)["attempt_ids"]) == 1


def test_completed_outcome_requires_project_local_reviewed_artifact(p, monkeypatch):
    result = p.lab.submit(p.lab.claim(p.a, p.people["developer"]))
    proof = result["artifact_ids"][0]
    with pytest.raises(HTTPException):
        report(p, "OUTCOME", "first", outcome="PASSED", artifact=proof)
    p.lab.review(result)
    p.lab.review(p.lab.submit(p.lab.claim(p.b, p.people["worker"])))
    assert p.lab.db.get("projects", p.pid)["status"] == "COMPLETED"
    assert report(p, "NEW_EVIDENCE", "late-observation")["route"] == "RECORDED"
    with pytest.raises(HTTPException):
        p.run("reopen", event_id="late-observation", actors=[p.ids["lead"]])
    assert report(p, "OUTCOME", "observed", outcome="PASSED", artifact=proof,
                  effect="减少 12%")["route"] == "RECORDED"
    with pytest.raises(HTTPException):
        report(p, "OUTCOME", "foreign", task_id=p.b, outcome="PASSED", artifact=proof)
    monkeypatch.setenv("CEO_AGENT_PLANNING", "0")
    assert p.view()["feedback"]["observed"]["outcome"] == "PASSED"
    assert not p.view()["holds"]


def test_rework_signal_and_downstream_closure(p):
    other = Pilot(p.lab, target=1)
    other.skip()
    receipt = other.activate(receivers=("developer", "worker"))
    other.a, other.b = [t["task_id"] for t in receipt["tasks"]]
    for n in range(2):
        task = other.lab.claim(other.a, other.people["developer"], key=f"retry-{n}")
        other.lab.review(other.lab.submit(task), verdict="CHANGES_REQUESTED")
    assert report(other, "REWORK")["route"] == "RECONSIDER"
    impact = reopen(other, "developer")["impact"]
    assert set(impact) == {other.a, other.b}
    assert len(impact[other.a]["attempts"]) == len(impact[other.a]["artifacts"]) == 2
    assert not impact[other.b]["attempts"]


def test_blocked_decision_cannot_grant_or_reassign_from_generic_approval(p):
    order = p.lab.claim(p.a, p.people["developer"])
    report(p, "COUNTEREXAMPLE")
    blocked = reopen(p, "developer")
    did = blocked["decision_id"]
    claim = p.lab.db.get("decisions", did)
    assert claim["decision_type"] == "APPROVAL" and claim["requested_action"]["affected_tasks"] == [p.a]
    for action in ("approve", "reject"):
        p.lab.post(f"/api/v1/decisions/{did}/{action}", {}, 409)
    assert p.lab.db.get("decisions", did)["status"] == "PENDING"
    assert not p.lab.db.list("grants", "decision_id", did)
    args = dict(decision_id=did, reason="新证据证实旧方案仍符合要求", evidence=["test"])
    for change in ({"decision_id": "foreign"}, {"evidence": ["external"]}):
        with pytest.raises(HTTPException):
            p.run("keep", **{**args, **change})
    assert p.view()["holds"] and p.view()["stage"] == "BLOCKED_CHANGE"
    result = p.run("keep", **args)
    assert p.run("keep", **args) == result
    with pytest.raises(HTTPException):
        p.run("keep", **{**args, "reason": "changed"})
    assert result["retained"] == [p.a] and not p.view()["holds"]
    assert p.lab.db.get("decisions", did)["status"] == "APPROVED"
    assert not p.lab.db.list("grants", "decision_id", did)
    assert p.lab.claim(p.a, p.people["developer"]) == order
    assert len(p.lab.db.get("tasks", p.a)["attempt_ids"]) == 1


def test_keep_cannot_restart_changed_or_revoked_work(p):
    p.lab.claim(p.a, p.people["developer"])
    report(p, "COUNTEREXAMPLE")
    blocked = reopen(p, "developer")
    args = dict(decision_id=blocked["decision_id"], reason="核验完成", evidence=["test"])
    p.lab.db.update("tasks", p.a, {"description": "unauthorized new work"})
    with pytest.raises(HTTPException):
        p.run("keep", **args)
    assert p.view()["holds"]
    p.run("revoke", reason="close")
    with pytest.raises(HTTPException):
        p.run("keep", **args)
    assert p.view()["holds"]


def test_recalled_worker_only_sees_own_bound_sources_and_cannot_cite_lead_notes(p):
    report(p, condition="private note", evidence=["lead_only"])
    reopen(p, "developer")
    work = p.book("CHANGE_ADVICE", "developer")
    assert {m["id"] for m in work["materials"]} == {"brief"}
    assert "SENSITIVE_LEAD_NOTE" not in str(work) and "private note" not in str(work)
    assert not p.finish(work, p.note(evidence=["lead_only"]))["accepted"]
    p.do("CHANGE_ADVICE", p.note(), "developer")


def test_recall_only_discloses_relevant_tasks_and_explicit_additional_evidence(p):
    other = Pilot(p.lab, target=1)
    other.skip()
    result = other.activate(receivers=("developer", "worker"))
    other.a, other.b = [t["task_id"] for t in result["tasks"]]
    report(other, condition="rule revision", evidence=["rule"])
    actors = [other.ids["developer"], other.ids["worker"]]
    for share in ({actors[0]: ["lead_only"]}, {other.ids["ops"]: ["rule"]}):
        with pytest.raises(HTTPException):
            other.run("reopen", event_id="change-1", actors=actors, share=share)
    other.run("reopen", event_id="change-1", actors=actors, share={actors[0]: ["rule"]})
    with pytest.raises(HTTPException):
        other.run("reopen", event_id="change-1", actors=actors, share={actors[1]: ["rule"]})
    first = other.book("CHANGE_ADVICE", "developer")
    assert set(first["context"]["impact"]) == {other.a}
    assert {m["id"] for m in first["materials"]} == {"brief", "rule"}
    assert first["context"]["event"]["condition"] == "rule revision"
    assert other.finish(first, other.note(evidence=["rule"]))["accepted"]
    second = other.book("CHANGE_ADVICE", "worker")
    assert set(second["context"]["impact"]) == {other.b}
    assert {m["id"] for m in second["materials"]} == {"brief"} and "rule revision" not in str(second)


def test_reassignment_to_participating_expert_requires_explicit_continuity(p):
    other = Pilot(p.lab, target=1)
    other.panel()
    for role in ("design", "ops"):
        other.do("FIRST", other.note(), role)
    for role in ("design", "ops"):
        other.do("DEBATE", other.note(action="SUPPORT"), role)
    other.a = other.activate()["tasks"][0]["task_id"]
    report(other)
    reopen(other, "developer")
    other.do("CHANGE_ADVICE", other.note(), "developer")
    receiver = other.ids["design"]
    assert not other.finish(other.book("CHANGE_DRAFT"), change(other, receiver=receiver))["accepted"]
    other.do("CHANGE_DRAFT", change(other, receiver=receiver, continuing=True))
    review = other.book("REVIEW_CHANGE", "judge")
    assert other.finish(review, {"verdict": "ACCEPT", "proposal": review["context"]["proposal"],
                                 "originals_verified": True, "boundary_verified": True, "budget_verified": True,
                                 "evidence": ["brief"], "reason": "scope and continuity verified"})["accepted"]
    other.run("reapprove", decision=other.view()["change"]["decision"])
    order = p.lab.claim(other.a, other.people["design"])
    assert order["task_input"]["planning"]["continuing"] is True
