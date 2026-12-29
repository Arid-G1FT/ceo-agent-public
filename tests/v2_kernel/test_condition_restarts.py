"""A changed start condition must not duplicate a launch or strand a rejected edit."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, observed
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_condition_edges import claim_recheck, negative
from tests.v2_kernel.test_start_conditions import (
    NOTICE, READY, SOURCE, activation, prepared, proof, recheck, retry_after_failure,
    review, review_request, setup_plan, submit, supplement,
)


@pytest.mark.parametrize("state", ["unchecked", "not-started", "unknown", "started", "observed-directly"])
def test_first_conditional_launch_after_recheck(client, tmp_path, state):
    pid, mid, tasks, report, seat = prepared(client, tmp_path)
    accepted = review(client, seat, review_request(seat, report, proof(report)))
    old = dispatch(client, pid, tmp_path, key="first").json()
    assert old["task_id"] == tasks[NOTICE]["task_id"] and old["attempt_id"] is None
    if state not in ("unchecked", "observed-directly"):
        assert activation(client, pid, old).status_code == 200
    if state in ("started", "observed-directly"):
        observed(client, pid, old)
    note = supplement(client, mid, tasks[SOURCE], seat, accepted, READY + "已补充复测日期。")
    worker = recheck(client, pid, note).json()
    updated = submit(client, claim_recheck(client, pid, worker), note["content"])
    verifier = take(client, pid, tmp_path, "review-update", "reviewer")
    review(client, verifier, review_request(verifier, updated, proof(updated)))

    assert activation(client, pid, old).status_code == 409
    assert activation(client, pid, old, observe=True).status_code == 409
    cap = declare(client, old["child_id"], ("text",))
    assert claim(client, old, cap, old["child_id"], old["dispatch_id"]).status_code == 409
    assert not Store().list("host_work_orders", "task_id", old["task_id"])
    if state in ("started", "observed-directly"):
        assert negative(client, pid, old).status_code == 409
    if state in ("unknown", "not-started"):
        assert negative(client, pid, old, request_key="another").status_code == 403
    if state == "not-started":
        assert negative(client, pid, old).json()["status"] == "NOT_STARTED"
    fresh = dispatch(client, pid, tmp_path, key="after-update").json()
    if state in ("unknown", "started", "observed-directly"):
        assert not fresh["dispatch"], (state, fresh["status"], fresh.get("task_id") == old["task_id"])
    else:
        assert fresh["dispatch"] and fresh["task_id"] == old["task_id"]
        assert fresh["child_id"] != old["child_id"] and fresh["dispatch_id"] != old["dispatch_id"]
        assert activation(client, pid, old, observe=True).status_code == 409
        order = claim_recheck(client, pid, fresh)
        assert [item["artifact_id"] for item in order["upstream_artifacts"]] == updated["artifact_ids"][:1]
    assert not dispatch(client, pid, tmp_path, key="again").json()["dispatch"]


def submit_revision(client, order, original, suffix):
    assert read(client, order, original).json()["content"] == READY
    saved = client.post("/api/v2/host/results", json={**result(order),
        "artifacts": [{"name": "report.txt", "content": READY + suffix, "supersedes": original}]})
    assert saved.status_code == 201, saved.text
    return saved.json()


def test_rejected_revision_can_be_redone_from_the_accepted_original(client, tmp_path):
    pid, _, _, report, seat = prepared(client, tmp_path)
    review(client, seat, review_request(seat, report, proof(report)))
    original = report["artifact_ids"][0]
    author = take(client, pid, tmp_path, "author")
    draft = submit_revision(client, author, original, "开放说明初稿。")
    verifier = take(client, pid, tmp_path, "check-draft", "reviewer")
    failed = review(client, verifier, dict(review_request(verifier, draft), conclusion="CHANGES_REQUESTED",
                    findings=[{"severity": "major", "reason": "说明漏写开放范围。"}]))
    assert failed["conclusion"] == "UNVERIFIED"
    retry = retry_after_failure(client, pid, author, "correct-draft").json()
    assert retry["dispatch"], retry["status"]
    assert retry["task_id"] == author["task_id"] and retry["attempt_id"] == author["attempt_id"]
    next_order = claim_recheck(client, pid, retry)
    assert next_order["task_input"]["prior_review"]["review_id"] == failed["review_id"]
    assert [item["artifact_id"] for item in next_order["upstream_artifacts"]] == [original]
    revised = submit_revision(client, next_order, original, "开放范围为摄影角。")
    assert revised["artifact_ids"] != draft["artifact_ids"]
    checker = take(client, pid, tmp_path, "check-revision", "reviewer")
    assert checker["review"]["inputs"][0]["artifact_id"] == original
    review(client, checker, review_request(checker, revised))
    assert Store().get("projects", pid)["status"] == "COMPLETED"


def test_pending_and_accepted_successors_still_block_the_old_proof(client, tmp_path):
    pid, _, body = setup_plan(client)
    body["tasks"].append({"key": "edit", "title": "修订", "node": "a",
                          "description": "核对并修订原件。", "dependencies": ["check"]})
    tasks = start(client, pid, body)
    report = submit(client, take(client, pid, tmp_path, "check"), READY)
    seat = take(client, pid, tmp_path, "approve", "reviewer")
    review(client, seat, review_request(seat, report, proof(report)))
    seats = [dispatch(client, pid, tmp_path, key=f"work-{i}").json() for i in range(2)]
    target, = [s for s in seats if s["task_id"] == tasks[NOTICE]["task_id"]]
    edit, = [s for s in seats if s["task_id"] == tasks["修订"]["task_id"]]
    revised = submit_revision(client, claim_recheck(client, pid, edit), report["artifact_ids"][0], "更新日期。")
    assert activation(client, pid, target).status_code == 409
    checker = take(client, pid, tmp_path, "check-changes", "reviewer")
    review(client, checker, review_request(checker, revised))
    assert activation(client, pid, target).status_code == 409
    assert not Store().list("host_work_orders", "task_id", target["task_id"])
