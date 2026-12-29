"""Cancelling the failed QA leaf ends its authority for any unclaimed rework."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel import test_qa_chain as chain
from tests.v2_kernel.test_condition_availability import ask, peer_call
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, observed
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_condition_edges import claim_recheck, negative
from tests.v2_kernel.test_start_conditions import (
    activation, report_block, retry_after_failure, review, review_request, submit,
)


def cancel_qa(client, seat):
    ref = seat["rework"]
    response = client.post(f"/api/v1/tasks/{ref['qa_task_id']}/cancel")
    assert response.status_code == 200 and response.json()["status"] == "CANCELLED"
    assert Store().get("attempts", ref["qa_attempt_id"])["status"] == "CANCELLED"
    assert Store().get("reviews", ref["qa_review_id"])["findings"] == ref["findings"]


@pytest.mark.parametrize("cancelled", [False, True])
def test_stopped_rework_needs_live_qa_for_recovery(client, tmp_path, cancelled):
    pid, ref, old, a, _ = chain.middle_qa(client, tmp_path, "intact")
    assert negative(client, pid, old).json()["status"] == "NOT_STARTED"
    if cancelled:
        cancel_qa(client, old)
    response = dispatch(client, pid, tmp_path, key="resume")
    assert response.status_code == 200
    fresh = response.json()
    if cancelled:
        assert not fresh["dispatch"], "recovered rework after QA task and attempt were cancelled"
        assert chain.ask_rework(client, pid, ref, "again").status_code == 409
        retry = retry_after_failure(client, pid, ref, "plain")
        assert retry.status_code == 409 or (retry.status_code == 200 and not retry.json()["dispatch"])
        assert Store().get("tasks", ref["task_id"])["attempt_ids"] == [ref["attempt_id"]]
    else:
        assert fresh["dispatch"] and fresh["rework"] == old["rework"]
        assert fresh["dispatch_id"] != old["dispatch_id"] and fresh["child_id"] != old["child_id"]
        assert not dispatch(client, pid, tmp_path, key="twice").json()["dispatch"]
        order = claim_recheck(client, pid, fresh)
        assert read(client, order, a["artifact_ids"][0]).status_code == 200
    assert activation(client, pid, old, observe=True).status_code == 409


@pytest.mark.parametrize("when", ["reserved", "preflight", "observed"])
def test_qa_cancellation_blocks_each_unclaimed_stage(client, tmp_path, when):
    pid, ref, seat, _, _ = chain.middle_qa(client, tmp_path, "intact")
    if when != "reserved":
        assert activation(client, pid, seat).status_code == 200
    if when == "observed":
        observed(client, pid, seat)
        cap = declare(client, seat["child_id"], ("text",))
    cancel_qa(client, seat)
    if when == "observed":
        response = claim(client, seat, cap, seat["child_id"], seat["dispatch_id"])
    else:
        response = activation(client, pid, seat, observe=when == "preflight")
    assert response.status_code == 409
    assert Store().get("tasks", ref["task_id"])["attempt_ids"] == [ref["attempt_id"]]
    assert not dispatch(client, pid, tmp_path, key="avoid-replay").json()["dispatch"]


@pytest.mark.parametrize("stopped", [False, True])
def test_invalid_qa_does_not_preempt_a_ready_peer(client, tmp_path, monkeypatch, stopped):
    held = []

    def with_peer(client, pid, body):
        extra = {"key": "other", "node": "a", "title": "日期清单", "description": "另附日期。"}
        tasks = start(client, pid, {**body, "tasks": [*body["tasks"], extra]})
        # Dispatch sorts by task ID. Park both initial seats, then release only A during setup.
        seats = [dispatch(client, pid, tmp_path, key=f"park-{i}").json() for i in range(2)]
        by_id = {s["task_id"]: s for s in seats}
        held.append(by_id[tasks[extra["title"]]["task_id"]])
        assert negative(client, pid, by_id[tasks[chain.SOURCE]["task_id"]]).json()["status"] == "NOT_STARTED"
        return tasks

    monkeypatch.setattr(chain, "start", with_peer)
    pid, ref, seat, _, _ = chain.middle_qa(client, tmp_path, "intact")
    if stopped:
        assert negative(client, pid, seat).json()["status"] == "NOT_STARTED"
    cancel_qa(client, seat)
    assert negative(client, pid, held[0]).json()["status"] == "NOT_STARTED"
    response = dispatch(client, pid, tmp_path, key="peer")
    assert response.status_code == 200 and response.json()["dispatch"]
    peer = response.json()
    assert peer["task_id"] != ref["task_id"] and "rework" not in peer
    assert claim_recheck(client, pid, peer)["task_input"]["title"] == "日期清单"


def test_qa_cancelled_after_claim_preserves_the_issued_order(client, tmp_path):
    pid, ref, seat, a, _ = chain.middle_qa(client, tmp_path, "intact")
    order = claim_recheck(client, pid, seat)
    cancel_qa(client, seat)
    cap = Store().get("attempts", order["attempt_id"])["capability_id"]
    replay = claim(client, seat, cap, seat["child_id"], seat["dispatch_id"])
    assert replay.status_code == 201 and replay.json()["attempt_id"] == order["attempt_id"]
    assert read(client, order, a["artifact_ids"][0]).status_code == 200
    saved = submit(client, order, "已核实地点，按原返工要求补上日期。")
    checker = take(client, pid, tmp_path, "b2-review", "reviewer")
    assert review(client, checker, review_request(checker, saved))["conclusion"] == "PASSED"
    assert Store().get("tasks", ref["task_id"])["attempt_ids"] == [ref["attempt_id"], order["attempt_id"]]
    assert Store().get("attempts", ref["qa_attempt_id"])["status"] == "CANCELLED"


@pytest.mark.parametrize("kind", ["RECHECK", "REWORK"])
def test_retired_order_reports_the_explicit_recovery_route(client, tmp_path, kind):
    if kind == "RECHECK":
        from tests.v2_kernel.test_start_condition_edges import reserve_middle
        pid, _, old, _ = reserve_middle(client, tmp_path, "reserved")
    else:
        pid, _, old, _, _ = chain.middle_qa(client, tmp_path, "reserved")
    reply = negative(client, pid, old).json()
    assert reply["status"] == "NOT_STARTED" and reply["continuation"] == kind
    assert negative(client, pid, old).json() == reply
    assert not dispatch(client, pid, tmp_path, key="implicit").json()["dispatch"]



@pytest.mark.parametrize("state", ["live", "cancelled-reserved", "cancelled-observed", "cancelled-stopped"])
def test_qa_retry_basis_controls_pending_peer_question(client, tmp_path, monkeypatch, state):
    senders = []

    def with_sender(client, pid, body):
        extra = {"key": "peer", "node": "a", "title": "日期清单", "description": "另附日期。"}
        tasks = start(client, pid, {**body, "tasks": [*body["tasks"], extra]})
        seats = [dispatch(client, pid, tmp_path, key=f"reserve-{i}").json() for i in range(2)]
        by_id = {seat["task_id"]: seat for seat in seats}
        senders.append(claim_recheck(client, pid, by_id[tasks[extra["title"]]["task_id"]]))
        assert negative(client, pid, by_id[tasks[chain.SOURCE]["task_id"]]).json()["status"] == "NOT_STARTED"
        return tasks

    monkeypatch.setattr(chain, "start", with_sender)
    pid, _, original, _, _ = chain.middle_qa(client, tmp_path, "intact")
    sender, = senders
    worker = claim_recheck(client, pid, original)
    question = ask(client, sender, worker)
    assert question.status_code == 200, question.text
    cid = question.json()["collaboration_id"]
    db = Store()
    assert db.get("collaborations", cid)["status"] == "OPEN"
    report_block(client, worker)
    retry = retry_after_failure(client, pid, worker, "retry-with-question")
    assert retry.status_code == 200 and retry.json()["dispatch"], retry.text
    seat = retry.json()
    assert seat["status"] == "RESERVED" and seat["attempt_id"] == worker["attempt_id"]
    if state == "cancelled-observed":
        assert activation(client, pid, seat).status_code == 200
        observed(client, pid, seat)
    elif state == "cancelled-stopped":
        assert negative(client, pid, seat).json()["status"] == "NOT_STARTED"

    if state == "live":
        pending = client.post("/api/v2/host/results", json=result(sender))
        assert pending.status_code == 409 and pending.json()["detail"] == "direct clarification still open"
        assert db.get("collaborations", cid)["status"] == "OPEN"
        replacement = claim_recheck(client, pid, seat)
        reply = peer_call(client, replacement, "send", recipient_task_id=sender["task_id"],
                          client_message_id="date", collaboration_id=cid, content="日期为 12 月 29 日。")
        assert reply.status_code == 200, reply.text
        resolved = peer_call(client, sender, "resolve", collaboration_id=cid, adoption="已补上日期。")
        assert resolved.status_code == 200 and resolved.json()["status"] == "RESOLVED", resolved.text
    else:
        cancel_qa(client, original)
        if state == "cancelled-observed":
            sid = seat["child_id"]
            rejected = claim(client, seat, declare(client, sid, ("text",)), sid, seat["dispatch_id"])
        elif state == "cancelled-stopped":
            rejected = dispatch(client, pid, tmp_path, key="try-recovery")
            assert rejected.status_code == 200 and not rejected.json()["dispatch"], rejected.text
        else:
            rejected = activation(client, pid, seat)
        if state != "cancelled-stopped":
            assert rejected.status_code == 409 and rejected.json()["detail"] == "QA basis for rework is no longer current"
        assert db.get("tasks", worker["task_id"])["attempt_ids"][-1] == worker["attempt_id"]
        assert peer_call(client, sender, "resolve", collaboration_id=cid, adoption="已补上日期。").status_code == 409

    posted = client.post("/api/v2/host/results", json=result(sender))
    assert posted.status_code == 201, posted.text
    thread = db.get("collaborations", cid)
    if state != "live":
        assert thread["status"] == "UNANSWERED" and not thread.get("adoption")
        assert len(db.list("collaboration_messages", "collaboration_id", cid)) == 1
    reviewer = take(client, pid, tmp_path, "review-sender", "reviewer")
    assert reviewer["task_id"] == sender["task_id"]
    assert review(client, reviewer, review_request(reviewer, posted.json()))["conclusion"] == "PASSED"
    assert db.get("tasks", sender["task_id"])["status"] == "DONE"
    assert not db.list("decisions", "project_id", pid)
