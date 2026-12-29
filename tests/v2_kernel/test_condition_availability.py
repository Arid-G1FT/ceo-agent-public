"""A cancelled edit and a retired launch have different effects on availability."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_condition_restarts import submit_revision
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, observed
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_condition_edges import claim_recheck, negative
from tests.v2_kernel.test_start_conditions import (
    NOTICE, READY, SOURCE, activation, proof, recheck, report_block, retry_after_failure,
    review, review_request, setup_plan, submit, supplement,
)


@pytest.mark.parametrize("stage", ["pending", "declined", "accepted"])
def test_cancel_parallel_revision_keeps_only_an_unreplaced_proof(client, tmp_path, stage):
    pid, _, body = setup_plan(client)
    body["tasks"].append({"key": "edit", "title": "修订", "node": "a",
                          "description": "核对并修订原件。", "dependencies": ["check"]})
    tasks = start(client, pid, body)
    report = submit(client, take(client, pid, tmp_path, "check"), READY)
    seat = take(client, pid, tmp_path, "approve", "reviewer")
    accepted = review(client, seat, review_request(seat, report, proof(report)))
    seats = [dispatch(client, pid, tmp_path, key=f"work-{i}").json() for i in range(2)]
    target, = [s for s in seats if s["task_id"] == tasks[NOTICE]["task_id"]]
    edit, = [s for s in seats if s["task_id"] == tasks["修订"]["task_id"]]
    original = report["artifact_ids"][0]
    revision = submit_revision(client, claim_recheck(client, pid, edit), original, "更新日期。")
    assert activation(client, pid, target).status_code == 409
    checker = take(client, pid, tmp_path, "check-edit", "reviewer")
    decision = review_request(checker, revision)
    if stage != "pending":
        if stage == "declined":
            decision["conclusion"] = "CHANGES_REQUESTED"
        receipt = review(client, checker, decision)
        assert receipt["conclusion"] == ("PASSED" if stage == "accepted" else "UNVERIFIED")
    cancelled = client.post(f"/api/v1/tasks/{edit['task_id']}/cancel")
    attempt = Store().get("attempts", revision["attempt_id"])
    if stage == "accepted":
        assert cancelled.status_code == 409 and attempt["status"] == "SUBMITTED"
        assert activation(client, pid, target).status_code == 409
        return
    assert cancelled.status_code == 200 and cancelled.json()["status"] == attempt["status"] == "CANCELLED"
    assert Store().get("artifacts", revision["artifact_ids"][0])["supersedes"] == original
    if stage == "pending":
        review(client, checker, decision, 409)
    else:
        assert negative(client, pid, target).json()["status"] == "NOT_STARTED"
        target = dispatch(client, pid, tmp_path, key="fresh-notice").json()
        assert target["dispatch"], target["status"]
    preflight = activation(client, pid, target)
    assert preflight.status_code == 200, preflight.text
    observed(client, pid, target)
    cap = declare(client, target["child_id"], ("text",))
    order = claim(client, target, cap, target["child_id"], target["dispatch_id"]).json()
    assert [item["artifact_id"] for item in order["upstream_artifacts"]] == [original]
    assert read(client, order, original).json()["review_id"] == accepted["review_id"]


def peer_call(client, order, action, **data):
    lease = {k: order[k] for k in ("identity", "lease_id", "fencing_token")}
    return client.post(f"/api/v2/host/attempts/{order['attempt_id']}/{action}", json={**lease, **data})


def ask(client, sender, target):
    return peer_call(client, sender, "send", recipient_task_id=target["task_id"],
                     client_message_id="question", topic="核对", content="请确认开放范围。")


def peer_after_update(client, tmp_path, state, existing=False, *, during=None, retry_asker=False):
    pid, mid, body = setup_plan(client, named=False)
    body["tasks"].append({"key": "other", "title": "标签清单", "node": "a", "description": "整理标签。"})
    tasks = start(client, pid, body)
    orders = [take(client, pid, tmp_path, f"work-{i}") for i in range(2)]
    check, = [o for o in orders if o["task_id"] == tasks[SOURCE]["task_id"]]
    sender, = [o for o in orders if o["task_id"] == tasks["标签清单"]["task_id"]]
    report = submit(client, check, READY)
    seat = take(client, pid, tmp_path, "approve", "reviewer")
    accepted = review(client, seat, review_request(seat, report, proof(report)))
    old = dispatch(client, pid, tmp_path, key="notice").json()
    assert old["task_id"] == tasks[NOTICE]["task_id"]
    active = None
    if state == "claimed":
        active = claim_recheck(client, pid, old)
    else:
        assert activation(client, pid, old).status_code == 200
        if state == "started":
            observed(client, pid, old)
    prior = ask(client, sender, old).json()["collaboration_id"] if existing else None
    if during:
        prior = ask(client, active, sender).json()["collaboration_id"]
        if retry_asker:
            report_block(client, active)
            retry = retry_after_failure(client, pid, active, "resume-asker").json()
            resumed = claim_recheck(client, pid, retry)
            assert resumed["task_id"] == active["task_id"] and resumed["attempt_id"] != active["attempt_id"]
            assert peer_call(client, active, "resolve", collaboration_id=prior, adoption="旧领取").status_code == 409
            active = resumed
    note = supplement(client, mid, tasks[SOURCE], seat, accepted, READY + "已补充日期。")
    worker = recheck(client, pid, note).json()
    check_again = claim_recheck(client, pid, worker)
    if during:
        if during == "cancelled":
            assert client.post(f"/api/v1/tasks/{worker['task_id']}/cancel").status_code == 200
        return pid, sender, old, active, prior
    updated = submit(client, check_again, note["content"])
    verifier = take(client, pid, tmp_path, "review-new", "reviewer")
    review(client, verifier, review_request(verifier, updated, proof(updated)))
    if state == "not-started":
        assert negative(client, pid, old).json()["status"] == "NOT_STARTED"
    if state in ("unknown", "started"):
        assert not dispatch(client, pid, tmp_path, key="no-repeat").json()["dispatch"]
        cap = declare(client, old["child_id"], ("text",))
        assert claim(client, old, cap, old["child_id"], old["dispatch_id"]).status_code == 409
    return pid, sender, old, active, prior


@pytest.mark.parametrize("state", ["unknown", "started"])
@pytest.mark.parametrize("existing", [False, True])
def test_retired_unclaimable_peer_never_holds_sender(client, tmp_path, state, existing):
    pid, sender, old, _, prior = peer_after_update(client, tmp_path, state, existing)
    peers = peer_call(client, sender, "peers").json()["items"]
    listed = any(item["task_id"] == old["task_id"] for item in peers)
    if existing:
        posted = client.post("/api/v2/host/results", json=result(sender))
        thread = Store().get("collaborations", prior)
        assert (listed, posted.status_code) == (False, 201)
        if state == "started":
            assert thread["status"] == "ESCALATED"
        else:
            assert thread["status"] == "UNANSWERED" and not thread.get("adoption")
            assert not Store().list("decisions", "project_id", pid)
            seat = take(client, pid, tmp_path, "sender-review", "reviewer")
            review(client, seat, review_request(seat, posted.json()))
            pending = dispatch(client, pid, tmp_path, key="still-retired").json()
            assert not pending["dispatch"]
            assert [r["collaboration_id"] for r in pending["follow_up"]] == [prior]
            assert negative(client, pid, old).json()["status"] == "NOT_STARTED"
            current = take(client, pid, tmp_path, "recipient")
            assert current["task_id"] == old["task_id"]
            saved = client.post("/api/v2/host/results", json=result(current))
            assert saved.status_code == 201
            final = take(client, pid, tmp_path, "final-review", "reviewer")
            review(client, final, review_request(final, saved.json()))
            assert Store().get("projects", pid)["status"] == "COMPLETED"
            assert not Store().list("decisions", "project_id", pid)
    else:
        sent = ask(client, sender, old)
        posted = client.post("/api/v2/host/results", json=result(sender))
        assert (listed, sent.status_code, posted.status_code) == (False, 403, 201)
        assert not Store().list("collaboration_messages", "project_id", pid)


@pytest.mark.parametrize("state", ["claimed", "not-started"])
def test_reachable_peer_can_still_reply_after_recheck(client, tmp_path, state):
    pid, sender, old, active, _ = peer_after_update(client, tmp_path, state)
    peers = peer_call(client, sender, "peers").json()["items"]
    assert any(item["task_id"] == old["task_id"] for item in peers)
    cid = ask(client, sender, old).json()["collaboration_id"]
    assert client.post("/api/v2/host/results", json=result(sender)).status_code == 409
    if active is None:
        active = take(client, pid, tmp_path, "replacement")
    assert active["task_id"] == old["task_id"]
    reply = peer_call(client, active, "send", recipient_task_id=sender["task_id"],
                      client_message_id="reply", collaboration_id=cid, content="开放范围为摄影角。")
    assert reply.status_code == 200
    closed = peer_call(client, sender, "resolve", collaboration_id=cid, adoption="已注明摄影角。")
    assert closed.json()["status"] == "RESOLVED"
    assert client.post("/api/v2/host/results", json=result(sender)).status_code == 201


@pytest.mark.parametrize("during", ["rechecking", "cancelled"])
@pytest.mark.parametrize("retry_asker", [False, True])
def test_live_question_has_a_return_path_while_source_is_being_rechecked(client, tmp_path, during, retry_asker):
    _, colleague, _, asker, cid = peer_after_update(client, tmp_path, "claimed", during=during, retry_asker=retry_asker)
    assert ask(client, colleague, asker).status_code == 403
    assert peer_call(client, colleague, "send", recipient_task_id=asker["task_id"],
                     client_message_id="new-file", collaboration_id=cid, content="见附件。",
                     artifact_id="unrelated").status_code == 403
    reply = peer_call(client, colleague, "send", recipient_task_id=asker["task_id"],
                      client_message_id="reply", collaboration_id=cid, content="请按原领取范围完成。")
    assert reply.status_code == 200, reply.text
    resolved = peer_call(client, asker, "resolve", collaboration_id=cid, adoption="已核对原有范围。")
    assert resolved.json()["status"] == "RESOLVED"
    for order in (asker, colleague):
        assert client.post("/api/v2/host/results", json=result(order)).status_code == 201


@pytest.mark.parametrize("working", [False, True])
@pytest.mark.parametrize("cancelled", [False, True])
def test_ordinary_peer_sharing_a_reopened_inspection(client, tmp_path, working, cancelled):
    from tests.v2_kernel.test_start_conditions import PENDING

    pid, mid, body = setup_plan(client)
    body["tasks"].extend([
        {"key": "archive", "node": "b", "title": "标签清单", "dependencies": ["check"],
         "description": {"excerpts": ["摄影角"]}, "reviewed_inputs": {"check": "report.txt"}},
        {"key": "other", "node": "a", "title": "咨询", "description": "回答问题。"},
    ])
    tasks = start(client, pid, body)
    first = [take(client, pid, tmp_path, f"initial-{i}") for i in range(2)]
    check, = [o for o in first if o["task_id"] == tasks[SOURCE]["task_id"]]
    colleague, = [o for o in first if o["task_id"] == tasks["咨询"]["task_id"]]
    report = submit(client, check, PENDING)
    seat = take(client, pid, tmp_path, "review", "reviewer")
    receipt = review(client, seat, review_request(seat, report))
    archive = tasks["标签清单"]
    if working:
        archive = take(client, pid, tmp_path, "archive")
        assert read(client, archive, report["artifact_ids"][0]).json()["content"] == PENDING
    sender, target = (archive, colleague) if working else (colleague, archive)
    cid = ask(client, sender, target).json()["collaboration_id"]
    note = supplement(client, mid, tasks[SOURCE], seat, receipt)
    worker = recheck(client, pid, note).json()
    claim_recheck(client, pid, worker)
    if cancelled:
        assert client.post(f"/api/v1/tasks/{worker['task_id']}/cancel").status_code == 200
    assert all(p["task_id"] != archive["task_id"] for p in peer_call(client, colleague, "peers").json()["items"])
    if working:
        assert ask(client, colleague, archive).status_code == 403
        reply = peer_call(client, colleague, "send", recipient_task_id=archive["task_id"],
                          client_message_id="reply", collaboration_id=cid, content="按已有范围。")
        assert reply.status_code == 200, reply.text
        assert peer_call(client, archive, "resolve", collaboration_id=cid, adoption="已核对。").json()["status"] == "RESOLVED"
        assert client.post("/api/v2/host/results", json=result(archive)).status_code == 201
    posted = client.post("/api/v2/host/results", json=result(colleague))
    assert posted.status_code == 201, posted.text
    expected = "RESOLVED" if working else "ESCALATED" if cancelled else "UNANSWERED"
    if expected == "UNANSWERED":
        assert not Store().list("decisions", "project_id", pid)
    assert Store().get("collaborations", cid)["status"] == expected
