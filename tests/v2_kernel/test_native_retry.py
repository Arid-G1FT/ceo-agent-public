"""Native retry keeps the original task, route and review records without reopening a seat."""
from pathlib import Path

import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_condition_availability import ask, peer_call
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, ident, observed
from tests.v2_kernel.test_qa_cancel import cancel_qa
from tests.v2_kernel.test_qa_chain import middle_qa
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_condition_edges import claim_recheck, negative
from tests.v2_kernel.test_start_conditions import (
    NOTICE, READY, SOURCE, activation, proof, recheck, report_block, retry_after_failure, review,
    review_request, setup_plan, submit, supplement,
)
from tests.v2_kernel.test_unchecked_start import gated, initial


ROUTE = {"model": "fixture", "provider": "offline", "reasoning_effort": "high"}


@pytest.mark.parametrize("phase", ["worker", "reviewer"])
def test_non_start_and_recovery_bind_the_original_route(client, tmp_path, phase):
    pid = initial(client)
    if phase == "reviewer":
        submit(client, take(client, pid, tmp_path, "source"), READY)
    old = gated(client, pid, "reserve", native_route=ROUTE).json()
    assert old.get("native_route") == ROUTE and old["phase"] == phase
    assert activation(client, pid, old).status_code == 200
    assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
    assert gated(client, pid, "paused", native_route=ROUTE).status_code == 409
    assert client.post(f"/api/v1/projects/{pid}/resume").status_code == 200
    assert not gated(client, pid, "unknown", native_route=ROUTE).json()["dispatch"]
    assert gated(client, pid, "unconfirmed", reconcile_dispatch_id=old["dispatch_id"]).status_code == 409
    assert negative(client, pid, old).json()["status"] == "NOT_STARTED"
    assert activation(client, pid, old, observe=True).status_code == 409

    def replace(key, **fields):
        for field in ROUTE:
            changed = {**ROUTE, field: "other"}
            assert gated(client, pid, key + field, native_route=changed, **fields).status_code == 403
        assert gated(client, pid, key + "missing", **fields).status_code == 403
        fresh = gated(client, pid, key, native_route=ROUTE, **fields).json()
        assert fresh["dispatch"] and fresh["native_route"] == ROUTE and fresh["phase"] == phase
        assert fresh["task_id"] == old["task_id"] and fresh["contract_id"] == old["contract_id"]
        assert not gated(client, pid, key + "again", native_route=ROUTE).json()["dispatch"]
        return fresh

    resumed = replace("resumed")
    assert resumed["child_id"] != old["child_id"]
    if phase == "worker":
        order = claim_recheck(client, pid, resumed)
        report_block(client, order)
        fresh = replace("retry", retry_task_id=order["task_id"], retry_attempt_id=order["attempt_id"])
        assert claim_recheck(client, pid, fresh)["task_input"]["previous_attempt_id"] == order["attempt_id"]
    else:
        assert activation(client, pid, resumed).status_code == 200
        observed(client, pid, resumed)
        fresh = replace("recover", recover_reviewer_dispatch_id=resumed["dispatch_id"],
                        recover_reviewer_child_id=resumed["child_id"], recover_reviewer_attempt_id=resumed["attempt_id"])
        assert fresh["review"] == resumed["review"]
        assert activation(client, pid, resumed, observe=True).status_code == 409
    assert not Store().list("decisions", "project_id", pid)


@pytest.mark.parametrize("route", [{}, {**ROUTE, "provider": ""}, {**ROUTE, "reasoning_effort": ""},
                                  {**ROUTE, "provider": "other", "role": "owner"}])
def test_malformed_native_route_does_not_reserve(client, route):
    pid = initial(client)
    assert gated(client, pid, "bad", native_route=route).status_code == 422
    assert not Store().list("settings", "native_dispatch_project", pid)


@pytest.mark.parametrize("stage", ["unknown", "not-started", "started", "cancelled"])
def test_unanswered_retry_is_reconciled_without_an_owner_decision(client, tmp_path, stage):
    pid, mid, body = setup_plan(client, named=False)
    body["tasks"].append({"key": "other", "title": "标签清单", "node": "a", "description": "整理标签。"})
    tasks = start(client, pid, body)
    first = [take(client, pid, tmp_path, f"work-{i}") for i in range(2)]
    source, = [o for o in first if o["task_id"] == tasks[SOURCE]["task_id"]]
    sender, = [o for o in first if o["task_id"] == tasks["标签清单"]["task_id"]]
    report = submit(client, source, READY)
    seat = take(client, pid, tmp_path, "approve", "reviewer")
    accepted = review(client, seat, review_request(seat, report, proof(report)))
    target = take(client, pid, tmp_path, "notice")
    assert target["task_id"] == tasks[NOTICE]["task_id"]
    cid = ask(client, sender, target).json()["collaboration_id"]
    report_block(client, target)
    old = retry_after_failure(client, pid, target, "reserve-retry").json()
    assert activation(client, pid, old).status_code == 200
    if stage == "started":
        observed(client, pid, old)
    note = supplement(client, mid, tasks[SOURCE], seat, accepted, READY + "已补充日期。")
    update = claim_recheck(client, pid, recheck(client, pid, note).json())
    current = submit(client, update, note["content"])
    qa = take(client, pid, tmp_path, "review-new", "reviewer")
    review(client, qa, review_request(qa, current, proof(current)))
    if stage == "not-started":
        assert negative(client, pid, old).json()["continuation"] == "RETRY"
    elif stage == "cancelled":
        assert client.post(f"/api/v1/tasks/{target['task_id']}/cancel").status_code == 200
    else:
        assert not retry_after_failure(client, pid, target, "no-duplicate").json()["dispatch"]
    assert all(t["task_id"] != target["task_id"] for t in peer_call(client, sender, "peers").json()["items"])
    posted = client.post("/api/v2/host/results", json=result(sender))
    assert posted.status_code == 201, posted.text
    db = Store()
    thread = db.get("collaborations", cid)
    assert not thread.get("adoption")
    if stage in ("started", "cancelled"):
        assert thread["status"] == "ESCALATED"
        assert len(db.list("decisions", "project_id", pid)) == 1
        return
    assert thread["status"] == "UNANSWERED"
    assert not db.list("decisions", "project_id", pid)
    verifier = take(client, pid, tmp_path, "sender-review", "reviewer")
    review(client, verifier, review_request(verifier, posted.json()))
    wait = dispatch(client, pid, tmp_path, key="no-implicit-retry").json()
    assert not wait["dispatch"] and [r["collaboration_id"] for r in wait["follow_up"]] == [cid]
    assert negative(client, pid, old).json()["continuation"] == "RETRY"
    replacement = retry_after_failure(client, pid, target, "retry-once").json()
    assert replacement["dispatch"] and replacement["dispatch_id"] != old["dispatch_id"]
    assert not retry_after_failure(client, pid, target, "replay").json()["dispatch"]
    finished = claim_recheck(client, pid, replacement)
    saved = client.post("/api/v2/host/results", json=result(finished))
    assert saved.status_code == 201
    final = take(client, pid, tmp_path, "review-notice", "reviewer")
    review(client, final, review_request(final, saved.json()))
    assert db.get("projects", pid)["status"] == "COMPLETED"
    assert not db.list("decisions", "project_id", pid)


@pytest.mark.parametrize("mode", ["direct", "paused", "new-note", "second-block"])
def test_plain_retry_retains_qa_feedback_as_data_not_rework_authority(client, tmp_path, mode):
    pid, ref, seat, source, mid = middle_qa(client, tmp_path, "first-update")
    original = seat["rework"]
    assert original["findings"] == [{"severity": "major", "reason": "开放说明缺少日期，需补正。"}]
    worker = claim_recheck(client, pid, seat)
    report_block(client, worker)
    retry = retry_after_failure(client, pid, worker, "plain").json()
    assert retry["dispatch"] and "rework" not in retry
    if mode == "paused":
        assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
        assert activation(client, pid, retry).status_code == 409
        assert client.post(f"/api/v1/projects/{pid}/resume").status_code == 200
        retry = dispatch(client, pid, tmp_path, key="resumed").json()
    if mode == "new-note":
        target = Store().get("tasks", ref["task_id"])
        note = supplement(client, mid, target, ref, ref, "请补上展览日期。", key="new")
        assert activation(client, pid, retry).status_code == 409
        retry = recheck(client, pid, note).json()
    if mode == "second-block":
        worker = claim_recheck(client, pid, retry)
        report_block(client, worker)
        retry = retry_after_failure(client, pid, worker, "next-plain").json()
    assert retry["task_id"] == ref["task_id"] and retry["attempt_id"] == worker["attempt_id"]
    assert retry["child_id"] != seat["child_id"] and retry["dispatch_id"] != seat["dispatch_id"]
    assert not retry_after_failure(client, pid, ref, "old-ref").json()["dispatch"]
    assert not retry_after_failure(client, pid, worker, "duplicate").json()["dispatch"]
    assert activation(client, pid, retry).status_code == 200
    observed(client, pid, retry)
    prior_id = worker["identity"]["agent_id"]
    prior_cap = Store().get("attempts", worker["attempt_id"])["capability_id"]
    assert claim(client, retry, prior_cap, prior_id, retry["dispatch_id"]).status_code == 403
    sid = retry["child_id"]
    cap = declare(client, sid, ("text",))
    response = claim(client, retry, cap, sid, retry["dispatch_id"])
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["task_input"]["previous_attempt_id"] == worker["attempt_id"]
    assert order["task_input"].get("prior_qa_review") == original
    assert order["identity"] == ident(sid) and order["node_id"] == worker["node_id"]
    assert order["responsibility"] == worker["responsibility"]
    assert order["upstream_artifacts"] == worker["upstream_artifacts"]
    assert claim(client, retry, cap, sid, retry["dispatch_id"]).json() == order
    assert read(client, order, source["artifact_ids"][0]).status_code == 200
    assert read(client, order, source["artifact_ids"][1]).status_code == 403
    assert read(client, order, Store().get("attempts", ref["qa_attempt_id"])["artifact_ids"][0]).status_code == 403
    assert Store().get("reviews", ref["qa_review_id"])["findings"] == original["findings"]


@pytest.mark.parametrize("change", ["cancel", "receipt", "version", "foreign"])
def test_new_claim_cannot_inherit_unverified_qa_feedback(client, tmp_path, change):
    pid, ref, seat, _, _ = middle_qa(client, tmp_path, "intact")
    worker = claim_recheck(client, pid, seat)
    report_block(client, worker)
    retry = retry_after_failure(client, pid, worker, "new").json()
    assert activation(client, pid, retry).status_code == 200
    observed(client, pid, retry)
    db = Store()
    if change == "cancel":
        cancel_qa(client, seat)
    elif change == "receipt":
        db.update("reviews", ref["qa_review_id"], {"findings": [{"severity": "major", "reason": "改写"}]})
    elif change == "version":
        aid = db.get("attempts", ref["attempt_id"])["artifact_ids"][0]
        Path(db.get("artifacts", aid)["storage_path"]).write_text("changed", encoding="utf-8")
    else:
        db.update("settings", seat["setting_id"], {"rework": {**seat["rework"], "task_id": "wrong"}})
    sid = retry["child_id"]
    cap = declare(client, sid, ("text",))
    assert claim(client, retry, cap, sid, retry["dispatch_id"]).status_code == 409
    assert db.get("tasks", ref["task_id"])["attempt_ids"][-1] == worker["attempt_id"]


def test_direct_request_for_a_date_survives_an_interrupted_retry(client, tmp_path):
    pid = initial(client)
    worker = take(client, pid, tmp_path, "write")
    saved = submit(client, worker, READY)
    check = take(client, pid, tmp_path, "review", "reviewer")
    failed = review(client, check, dict(review_request(check, saved), conclusion="CHANGES_REQUESTED",
                    findings=[{"severity": "major", "reason": "请注明检查日期。"}]))
    seat = retry_after_failure(client, pid, worker, "first-retry").json()
    blocked = claim_recheck(client, pid, seat)
    feedback = blocked["task_input"]["prior_review"]
    assert feedback["review_id"] == failed["review_id"] and feedback["findings"] == failed["findings"]
    report_block(client, blocked)
    resumed = claim_recheck(client, pid, retry_after_failure(client, pid, blocked, "second-retry").json())
    assert resumed["task_input"]["previous_attempt_id"] == blocked["attempt_id"]
    assert resumed["task_input"].get("prior_review") == feedback
    assert "prior_qa_review" not in resumed["task_input"]


@pytest.mark.parametrize("stage", ["retry", "paused", "reserved", "preflight"])
def test_cancelled_qa_cannot_launch_an_unclaimed_retry(client, tmp_path, stage):
    pid, _, original, _, _ = middle_qa(client, tmp_path, "intact")
    blocked = claim_recheck(client, pid, original)
    report_block(client, blocked)
    if stage != "retry":
        seat = retry_after_failure(client, pid, blocked, "retry").json()
        if stage == "paused":
            assert negative(client, pid, seat).json()["status"] == "NOT_STARTED"
        elif stage == "preflight":
            assert activation(client, pid, seat).status_code == 200
    cancel_qa(client, original)
    if stage == "retry":
        assert retry_after_failure(client, pid, blocked, "after-cancel").status_code == 409
    elif stage == "paused":
        assert not dispatch(client, pid, tmp_path, key="resume").json()["dispatch"]
    else:
        assert activation(client, pid, seat, observe=stage == "preflight").status_code == 409
    assert Store().get("tasks", blocked["task_id"])["attempt_ids"][-1] == blocked["attempt_id"]


@pytest.mark.parametrize("conditional", [True, False])
@pytest.mark.parametrize("timing", ["stopped", "reserved", "observed", "claimed"])
def test_recoverable_retry_can_still_answer_after_system_pause(client, tmp_path, timing, conditional):
    pid, _, body = setup_plan(client, named=False, conditional=conditional)
    body["tasks"].append({"key": "other", "title": "标签清单", "node": "a", "description": "整理标签。"})
    tasks = start(client, pid, body)
    first = [take(client, pid, tmp_path, f"work-{i}") for i in range(2)]
    source, = [o for o in first if o["task_id"] == tasks[SOURCE]["task_id"]]
    sender, = [o for o in first if o["task_id"] == tasks["标签清单"]["task_id"]]
    report = submit(client, source, READY)
    seat = take(client, pid, tmp_path, "approve", "reviewer")
    review(client, seat, review_request(seat, report, proof(report) if conditional else None))
    target = take(client, pid, tmp_path, "notice")
    question = ask(client, sender, target).json()
    cid = question["collaboration_id"]
    report_block(client, target)
    old = gated(client, pid, "retry", retry_task_id=target["task_id"], retry_attempt_id=target["attempt_id"]).json()
    assert client.post("/api/v1/system/pause", json={"enabled": False}).json()["pause_new_execution"]
    assert activation(client, pid, old).status_code == 409
    assert gated(client, pid, "paused").status_code == 409
    assert not client.post("/api/v1/system/pause", json={"enabled": True}).json()["pause_new_execution"]
    db = Store()
    if timing == "stopped":
        stopped = db.get("settings", old["setting_id"])
        assert stopped["status"] == "RESERVED" and stopped["stopped_before_start"]
        posted = client.post("/api/v2/host/results", json=result(sender))
        assert (posted.status_code, db.get("collaborations", cid)["status"]) == (409, "OPEN")
        assert not db.list("decisions", "project_id", pid)
    retry = gated(client, pid, "resume").json()
    assert retry["task_id"] == target["task_id"] and retry["attempt_id"] == target["attempt_id"]
    assert retry["dispatch_id"] != old["dispatch_id"] and not gated(client, pid, "duplicate").json()["dispatch"]
    if timing == "observed":
        assert activation(client, pid, retry).status_code == 200
        observed(client, pid, retry)
    if timing != "claimed":
        assert client.post("/api/v2/host/results", json=result(sender)).status_code == 409
        assert db.get("collaborations", cid)["status"] == "OPEN"
        assert not db.list("decisions", "project_id", pid)
    if timing == "observed":
        sid = retry["child_id"]
        active = claim(client, retry, declare(client, sid, ("text",)), sid, retry["dispatch_id"]).json()
    else:
        active = claim_recheck(client, pid, retry)
    assert peer_call(client, active, "inbox").json()["received"] == [question]
    reply = peer_call(client, active, "send", recipient_task_id=sender["task_id"],
                      client_message_id="reply", collaboration_id=cid, content="摄影角。")
    assert reply.status_code == 200
    assert peer_call(client, sender, "resolve", collaboration_id=cid, adoption="已写摄影角。").json()["status"] == "RESOLVED"
    records = {}
    for order in (active, sender):
        saved = client.post("/api/v2/host/results", json=result(order))
        assert saved.status_code == 201
        records[order["task_id"]] = saved.json()
    for i in range(2):
        verifier = take(client, pid, tmp_path, f"review-{i}", "reviewer")
        review(client, verifier, review_request(verifier, records[verifier["task_id"]]))
    assert not db.list("decisions", "project_id", pid)
    assert db.get("projects", pid)["status"] == "COMPLETED"
