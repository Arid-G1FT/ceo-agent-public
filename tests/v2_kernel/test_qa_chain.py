"""B depends on A. A correction must not discard C's review of B or launch B twice."""
import pytest
from services.control_plane.store import Store
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import dispatch, ident, observed
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_condition_edges import claim_recheck, negative
from tests.v2_kernel.test_start_conditions import (
    NOTICE, READY, RULE, SOURCE, activation, plan, proof, recheck, register, report_block, retry_after_failure,
    review, review_request, submit, supplement,
)


def ask_rework(client, pid, request, key):
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-next", json={
        "identity": ident("root"), "request_key": key, "rework": request})


def middle_qa(client, tmp_path, mode):
    rule = "说明中的地点经核实后才可起草标签清单。"
    pid, mid = register(client, f"请提交核验记录。{RULE}{rule}另附日期。"
                                "请把 inspection.txt 交给撰稿组。请把 report.txt 交给标签组。")
    body = plan(client)
    body["nodes"][2]["title"] = "撰稿组"
    body["nodes"].append({**body["nodes"][1], "key": "labels", "title": "标签组"})
    body["tasks"] = [
        {"key": "a", "title": SOURCE, "node": "a", "description": RULE},
        {"key": "b", "title": NOTICE, "node": "b", "description": {"excerpts": [RULE, rule]},
         "dependencies": ["a"], "start_conditions": {"a": RULE}, "reviewed_inputs": {"a": "inspection.txt"}},
        {"key": "c", "title": "标签清单", "node": "labels", "description": {"excerpts": [rule]},
         "dependencies": ["b"], "start_conditions": {"b": rule}, "reviewed_inputs": {"b": "report.txt"}},
    ]
    tasks = start(client, pid, body)
    a = submit(client, take(client, pid, tmp_path, "a1"), READY, name="inspection.txt")
    ra = take(client, pid, tmp_path, "a1-review", "reviewer")
    accepted_a = review(client, ra, review_request(ra, a, proof(a)))
    first = take(client, pid, tmp_path, "b1")
    assert read(client, first, a["artifact_ids"][0]).json()["content"] == READY
    quote = "说明中的地点已核实。"
    b = submit(client, first, quote)
    rb = take(client, pid, tmp_path, "b1-review", "reviewer")
    condition, = rb["review"]["start_conditions"]
    accepted_b = review(client, rb, dict(review_request(rb, b), confirmed_conditions={
        condition["condition_id"]: {"evidence_id": b["evidence_ids"][0], "quote": quote}}))
    qa = take(client, pid, tmp_path, "c")
    consumed = read(client, qa, b["artifact_ids"][0]).json()
    assert consumed["attempt_id"] == first["attempt_id"] and consumed["review_id"] == accepted_b["review_id"]
    saved = client.post("/api/v2/host/results", json=result(qa))
    assert saved.status_code == 201
    rc = take(client, pid, tmp_path, "c-review", "reviewer")
    failed = review(client, rc, dict(review_request(rc, saved.json()), conclusion="UNVERIFIED",
                    findings=[{"severity": "major", "reason": "开放说明缺少日期，需补正。"}]))
    ref = {"task_id": first["task_id"], "attempt_id": first["attempt_id"], "review_id": accepted_b["review_id"],
           "qa_attempt_id": qa["attempt_id"], "qa_review_id": failed["review_id"]}
    old = ask_rework(client, pid, ref, "reserve").json()
    assert old["dispatch"] and old["status"] == "RESERVED"
    assert old["rework"] == {**ref, "qa_task_id": qa["task_id"], "findings": failed["findings"],
                             "evidence_refs": failed["evidence_refs"]}
    if mode == "intact":
        return pid, ref, old, a, None
    if mode == "first-update":
        return pid, ref, old, a, mid
    if mode == "b-only":
        note = supplement(client, mid, tasks[NOTICE], rb, accepted_b, "请改用新的日期。", key="b-note")
        return pid, ref, old, a, note
    if mode in ("unknown", "started", "stopped"):
        assert activation(client, pid, old).status_code == 200
        if mode == "started":
            observed(client, pid, old)
    correction = supplement(client, mid, tasks[SOURCE], ra, accepted_a, READY + "附复查时间。", key="a-note")
    assert activation(client, pid, old).status_code == 409
    assert activation(client, pid, old, observe=True).status_code == 409
    if mode == "stopped":
        assert negative(client, pid, old).json()["status"] == "NOT_STARTED"
    changed = recheck(client, pid, correction, "a2").json()
    a2 = submit(client, claim_recheck(client, pid, changed), correction["content"], name="inspection.txt")
    note = None
    if mode == "newer":
        note = supplement(client, mid, tasks[NOTICE], rb, accepted_b, "请改用新的日期。", key="b-note")
    check = take(client, pid, tmp_path, "a2-review", "reviewer")
    premature = ask_rework(client, pid, ref, "premature")
    assert premature.status_code == 409 or not premature.json()["dispatch"]
    review(client, check, review_request(check, a2, proof(a2)))
    return pid, ref, old, a2, note


@pytest.mark.parametrize("mode", ["intact", "reserved", "stopped", "newer", "b-only"])
def test_qa_rework_is_resumable_once_with_current_inputs(client, tmp_path, mode):
    pid, ref, old, current, note = middle_qa(client, tmp_path, mode)
    seat = old
    if mode != "intact":
        assert activation(client, pid, old).status_code == 409
        assert activation(client, pid, old, observe=True).status_code == 409
        wrong = dict(ref, qa_review_id=ref["review_id"])
        assert ask_rework(client, pid, wrong, "wrong").status_code == 409
        receipt = negative(client, pid, old).json()
        assert receipt["continuation"] == ("RECHECK" if note else "REWORK")
        assert negative(client, pid, old).json() == receipt
        if note:
            assert ask_rework(client, pid, ref, "stale").status_code == 409
            response = recheck(client, pid, note, "resume")
        else:
            response = ask_rework(client, pid, ref, "resume")
        assert response.status_code == 200 and response.json()["dispatch"], response.text
        seat = response.json()
        assert "continuation" not in negative(client, pid, old).json()
        assert seat["dispatch_id"] != old["dispatch_id"] and seat["child_id"] != old["child_id"]
        if mode != "b-only":
            assert seat["condition_proofs"] != old["condition_proofs"]
        assert not dispatch(client, pid, tmp_path, key="resume").json()["dispatch"]
    assert seat["rework"] == old["rework"] and seat["attempt_id"] == ref["attempt_id"]
    assert ask_rework(client, pid, ref, "duplicate").status_code == 409
    assert not dispatch(client, pid, tmp_path, key="no-second").json()["dispatch"]
    order = claim_recheck(client, pid, seat)
    if note:
        assert order["task_input"]["supplement"] == {k: note[k] for k in ("message_id", "content")}
    assert [a["artifact_id"] for a in order["upstream_artifacts"]] == current["artifact_ids"][:1]
    assert read(client, order, current["artifact_ids"][0]).status_code == 200
    assert Store().get("reviews", ref["qa_review_id"])["findings"] == old["rework"]["findings"]


@pytest.mark.parametrize("mode", ["reserved", "unknown", "started"])
def test_plain_retry_cannot_drop_qa_or_duplicate_launch(client, tmp_path, mode):
    pid, ref, old, _, _ = middle_qa(client, tmp_path, mode)
    ordinary = dispatch(client, pid, tmp_path, key="ordinary")
    assert ordinary.status_code == 200 and not ordinary.json()["dispatch"]
    if mode != "reserved":
        assert ask_rework(client, pid, ref, "still-uncertain").status_code == 409
    retry = retry_after_failure(client, pid, ref, "plain")
    assert retry.status_code == 409 or (retry.status_code == 200 and not retry.json()["dispatch"])


@pytest.mark.parametrize("stage", ["reserved", "paused", "checked", "observed"])
def test_first_supplement_retires_the_unclaimed_retry_of_a_blocked_qa_order(client, tmp_path, stage):
    pid, ref, seat, _, mid = middle_qa(client, tmp_path, "first-update")
    started = claim_recheck(client, pid, seat)
    report_block(client, started)
    old = retry_after_failure(client, pid, started, "retry").json()
    assert old["dispatch"] and not old.get("supplement_id") and not old.get("rework")
    if stage == "paused":
        assert negative(client, pid, old).json()["status"] == "NOT_STARTED"
    if stage in ("checked", "observed"):
        assert activation(client, pid, old).status_code == 200
    if stage == "observed":
        observed(client, pid, old)
    original = Store().get("tasks", ref["task_id"])
    note = supplement(client, mid, original, ref, ref, "原说明中的地点需重新确认。", key="first-update")
    if stage == "observed":
        from tests.v2_kernel.test_host_native_dispatch import claim, declare
        cap = declare(client, old["child_id"], ("text",))
        assert claim(client, old, cap, old["child_id"], old["dispatch_id"]).status_code == 409
        assert not dispatch(client, pid, tmp_path, key="cannot-replay").json()["dispatch"]
        return
    assert activation(client, pid, old, observe=stage == "checked").status_code == 409
    assert not dispatch(client, pid, tmp_path, key="no-blind-replay").json()["dispatch"]
    if stage == "checked":
        assert negative(client, pid, old).json()["status"] == "NOT_STARTED"
    fresh = recheck(client, pid, note).json()
    assert fresh["dispatch"] and fresh["attempt_id"] == started["attempt_id"]
    order = claim_recheck(client, pid, fresh)
    assert order["task_input"]["supplement"] == {k: note[k] for k in ("message_id", "content")}
