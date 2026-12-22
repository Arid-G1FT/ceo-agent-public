"""P4. Approval must identify the exact plan, handoff and authority across all Host paths."""
import copy
import json

import pytest
from fastapi import HTTPException

from tests.addendum.plan_case import Pilot


@pytest.fixture
def p(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    return Pilot(lab, target=1)


def test_many_experts_one_executor_and_replay(p):
    p.panel()
    for who in ("design", "ops"):
        p.do("FIRST", p.note(), who)
    for who in ("design", "ops"):
        p.do("DEBATE", p.note(action="COUNTER"), who)
    decision = p.approved()
    summary = p.view()["summary"]
    assert summary["baseline"] == p.base["summary"] and len(summary["new_choices"]) == 1
    assert summary["experiment"] and summary["risks"] and summary["ask"]
    assert len(summary["dissent"]) == 2 and summary["execution_count"] == 1
    receipt = p.run("activate", decision=decision)
    assert p.run("activate", decision=decision) == receipt
    assert p.view()["stage"] == "ACTIVE" and len(receipt["tasks"]) == 1
    tid = receipt["tasks"][0]["task_id"]
    assert len(p.lab.db.list("tasks", "project_id", p.pid)) == 1
    p.lab.claim(tid, p.people["ops"], status=403)
    work = p.lab.claim(tid, p.people["developer"])
    assert work["task_input"]["planning"]["decision"] == decision
    assert p.lab.claim(tid, p.people["developer"]) == work
    assert work["charter"]["rules"]["tools"] == ["text"]
    assert "SENSITIVE_LEAD_NOTE" not in json.dumps(work)
    res = p.lab.submit(work)
    p.lab.review(res, reviewer="other-review")
    assert p.lab.db.get("projects", p.pid)["status"] == "COMPLETED"
    assert p.view()["summary"] == summary


def test_no_roundtable_many_executors_dependencies_and_boundaries(p):
    p.skip()
    receipt = p.activate(receivers=("developer", "worker"))
    first, last = [t["task_id"] for t in receipt["tasks"]]
    p.lab.claim(last, p.people["worker"], status=409)
    assert p.lab.client.patch(f"/api/v1/tasks/{first}", json={"description": "override"}).status_code == 409
    p.lab.post(f"/api/v1/projects/{p.pid}/tasks", {"title": "added"}, 409)
    p.lab.post(f"/api/v1/tasks/{first}/attempts", {"provider": "fake"}, 409)
    assert p.lab.client.patch(f"/api/v1/projects/{p.pid}", json={"metadata": {}}).status_code == 409
    from services.control_plane import organization
    with pytest.raises(HTTPException):
        organization.run("charter-amend", {"task_id": first, "expected_version": 1, "spec": {"tools": []}})
    p.lab.review(p.lab.submit(p.lab.claim(first, p.people["developer"])))
    second = p.lab.claim(last, p.people["worker"])
    assert second["upstream_artifacts"]
    assert p.view()["summary"]["execution_count"] == 2


def test_stale_approval_self_review_incomplete_evidence_and_review_return(p):
    p.skip()
    proposal = p.proposal()
    p.do("PROPOSE", proposal)
    with pytest.raises(HTTPException):
        p.book("REVIEW_PLAN", "lead")
    assert not p.review_plan(originals_verified=False)["accepted"]
    assert not p.review_plan(evidence=[])["accepted"]
    assert not p.review_plan(proposal="0" * 64)["accepted"]
    assert p.review_plan(verdict="RETURN", reason="不满足约束")["stage"] == "PROPOSE"
    assert p.lab.db.get("projects", p.pid)["status"] == "DRAFT"
    p.do("PROPOSE", proposal)
    assert p.review_plan()["accepted"]
    old = p.view()["decision"]
    with pytest.raises(HTTPException):
        p.run("activate", decision=old)
    p.run("approve", decision=old)
    p.run("return", decision=old, reason="调整交付")
    with pytest.raises(HTTPException):
        p.run("activate", decision=old)
    new = p.approved(receivers=("worker",))
    assert new != old
    with pytest.raises(HTTPException):
        p.run("approve", decision=old)
    with pytest.raises(HTTPException):
        p.run("activate", decision=old)
    assert p.run("activate", decision=new)["tasks"][0]["title"] == "step0"


def test_rejected_options_never_dispatch_but_rejection_reports_can_complete(p):
    p.spec["max_paths"] = 1
    p.baseline()
    rejected = p.explore(counterexample="规则丢失")
    p.do("TRIAGE", p.triage())
    bad = p.proposal()
    bad["assignments"]["step0"]["directions"] = [rejected]
    assert not p.finish(p.book("PROPOSE"), bad)["accepted"]
    proposal = p.proposal()
    proposal["plan"]["tasks"][0]["description"] = "交付有证据的否决报告"
    p.do("PROPOSE", proposal)
    p.review_plan()
    decision = p.view()["decision"]
    p.run("approve", decision=decision)
    receipt = p.run("activate", decision=decision)
    order = p.lab.claim(receipt["tasks"][0]["task_id"], p.people["developer"])
    assert order["task_input"]["planning"]["directions"] == []
    assert p.lab.review(p.lab.submit(order, "counterexample report"))["conclusion"] == "PASSED"


def test_proposal_cannot_expand_authority_or_dispatch_a_cycle(p):
    p.skip()
    valid = p.proposal()
    for name in ("receiver", "permissions", "budget", "cycle", "network", "missing_handoff", "required_evidence"):
        body = copy.deepcopy(valid)
        if name == "receiver":
            body["assignments"]["step0"]["receiver"] = p.ids["judge"]
        elif name == "permissions":
            body["plan"]["nodes"][0]["permissions"] = ["release"]
        elif name == "budget":
            body["plan"]["nodes"][0]["budget"]["tokens"] = 9999999
        elif name == "cycle":
            body["plan"]["tasks"][0]["dependencies"] = ["step0"]
        elif name == "network":
            body["plan"]["tasks"][0]["charter"]["network"] = "host_policy"
        elif name == "missing_handoff":
            body["assignments"] = {}
        else:
            body["evidence"] = ["foreign"]
        assert not p.finish(p.book("PROPOSE"), body)["accepted"], name
    assert not p.lab.db.list("responsibility_nodes", "project_id", p.pid)


def test_revoke_blocks_fresh_claim_idempotent_reclaim_and_submission(p):
    p.skip()
    receipt = p.activate(receivers=("developer", "worker"), dependencies=False)
    first, last = [t["task_id"] for t in receipt["tasks"]]
    order = p.lab.claim(first, p.people["developer"])
    p.run("revoke", reason="withdraw approval")
    p.lab.claim(first, p.people["developer"], status=403)
    p.lab.claim(last, p.people["worker"], status=403)
    p.lab.submit(order, status=403)
    assert not p.lab.db.get("attempts", order["attempt_id"])["artifact_ids"]


def test_proposal_digest_and_claim_verify_originals_even_on_reclaim(p):
    p.skip()
    receipt = p.activate()
    tid = receipt["tasks"][0]["task_id"]
    p.lab.claim(tid, p.people["developer"])
    p.lab.db.update("tasks", tid, {"description": "rewritten"})
    p.lab.claim(tid, p.people["developer"], status=409)


def test_review_original_required_for_old_and_new_leases(p):
    p.skip()
    receipt = p.activate(receivers=("developer", "worker"), dependencies=False)
    first, last = [t["task_id"] for t in receipt["tasks"]]
    work = p.lab.claim(first, p.people["developer"])
    review = p.lab.db.get("planning_cases", p.pid)["review"]
    with p.lab.db.connect() as conn:
        conn.execute("""UPDATE planning_records SET data=json_set(data,'$.stamp','bad') WHERE id=?""", (review,))
    p.lab.claim(first, p.people["developer"], status=409)
    p.lab.claim(last, p.people["worker"], status=409)
    p.lab.submit(work, status=409)
    assert not p.lab.db.get("attempts", work["attempt_id"])["artifact_ids"]


def test_bound_execution_cannot_be_redirected_by_editing_only_the_index(p):
    p.skip()
    tid = p.activate()["tasks"][0]["task_id"]
    state = p.lab.db.get("planning_cases", p.pid)
    state["bindings"][tid]["handoff"]["receiver"] = p.ids["worker"]
    p.lab.db.put("planning_cases", state)
    p.lab.claim(tid, p.people["worker"], status=409)
    assert not p.lab.db.get("tasks", tid)["attempt_ids"]


def test_required_native_control_needs_current_evidence_before_activation(p):
    from datetime import timedelta

    from packages.contracts.schemas import now
    from services.control_plane import governance

    p.skip()
    proposal = p.proposal()
    proposal["plan"]["tasks"][0]["charter"]["require"] = ["native_network"]
    assert not p.finish(p.book("PROPOSE"), proposal)["accepted"]
    governance.attest(p.lab.db, p.ids["developer"], {"native_network": "d" * 64}, now()+timedelta(hours=1), "trial")
    p.do("PROPOSE", proposal)
    assert p.review_plan()["accepted"]
    decision = p.view()["decision"]
    p.run("approve", decision=decision)
    governance.withdraw(p.lab.db, p.ids["developer"])
    with pytest.raises(HTTPException):
        p.run("activate", decision=decision)
    assert not p.lab.db.list("tasks", "project_id", p.pid)


def test_generic_decision_cannot_suspend_a_host_order_or_create_owner_holds(p, monkeypatch):
    monkeypatch.setattr("services.control_plane.main.execute_kimi", lambda *args: pytest.fail("unexpected provider"))
    p.skip()
    tid = p.activate()["tasks"][0]["task_id"]
    work = p.lab.claim(tid, p.people["developer"])
    aid = work["attempt_id"]
    before = p.lab.db.get("attempts", aid)
    p.lab.post("/api/v1/decisions", {"project_id": p.pid, "attempt_id": aid,
                                  "requested_action": {"capability": "provider.resume"}}, 409)
    p.lab.post("/api/v1/decisions", {"project_id": p.pid, "requested_action": {"planning_observation": "x"}}, 409)
    assert p.lab.db.get("attempts", aid) == before
    assert p.lab.claim(tid, p.people["developer"]) == work
    assert not p.lab.db.list("decisions", "project_id", p.pid)
    assert not p.lab.db.list("suspensions", "attempt_id", aid)


def test_legacy_suspended_host_record_never_grants_or_resumes_a_provider(p, monkeypatch):
    from datetime import timedelta

    from packages.contracts.schemas import Decision, Suspension, now

    monkeypatch.setattr("services.control_plane.main.execute_kimi", lambda *args: pytest.fail("unexpected provider"))
    p.skip()
    tid = p.activate()["tasks"][0]["task_id"]
    aid = p.lab.claim(tid, p.people["developer"])["attempt_id"]
    db = p.lab.db
    attempt = db.get("attempts", aid)
    decision = db.insert("decisions", Decision(project_id=p.pid, decision_type="APPROVAL", attempt_id=aid,
                         requested_action={"capability": "provider.resume"}, reason="legacy"))
    did = decision["decision_id"]
    hold = db.insert("suspensions", Suspension(attempt_id=aid, execution_round_seq=attempt["execution_round_seq"],
        reason_type="PERMISSION_REQUIRED", waiting_ref=did, provider_session_ref=attempt["session_id"],
        context_manifest_id="legacy", artifact_refs=[], remaining_step_summary="legacy",
        resume_status="PENDING", fencing_token=attempt["fencing_token"], expires_at=now()+timedelta(hours=1)))
    db.update("attempts", aid, {"status": "SUSPENDED", "suspension_id": hold["suspension_id"]})
    db.update("tasks", tid, {"status": "BLOCKED"})
    p.run("revoke", reason="withdraw")
    p.lab.post(f"/api/v1/decisions/{did}/approve", {}, 409)
    assert db.get("attempts", aid)["fencing_token"] == attempt["fencing_token"]
    assert db.get("decisions", did)["status"] == "PENDING"
    assert not db.list("grants", "decision_id", did)
