"""Version-specific QA, available peers and reviewable status-only work orders."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, ident, observed
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_conditions import (
    NOTICE, PENDING, READY, REQUEST, RULE, SOURCE, activation, dispatch, plan, prepared, proof,
    recheck, register, retry_after_failure, review, review_request, setup_plan, submit, supplement,
)


@pytest.mark.parametrize("replaced", [False, True])
def test_qa_rework_requires_the_version_actually_consumed(client, tmp_path, replaced):
    pid, mid, tasks, report, seat = prepared(client, tmp_path)
    source = tasks[SOURCE]
    accepted = review(client, seat, review_request(seat, report, proof(report)))
    qa = take(client, pid, tmp_path, "qa")
    consumed = read(client, qa, report["artifact_ids"][0]).json()
    assert consumed["attempt_id"] == seat["attempt_id"] and consumed["review_id"] == accepted["review_id"]
    saved = client.post("/api/v2/host/results", json=result(qa))
    assert saved.status_code == 201
    judge = take(client, pid, tmp_path, "judge", "reviewer")
    failed = review(client, judge, dict(review_request(judge, saved.json()), conclusion="UNVERIFIED",
                    findings=[{"severity": "major", "reason": "请重新核对原报告。"}]))
    if replaced:
        note = supplement(client, mid, source, seat, accepted, "更新第四座复测记录。")
        worker = recheck(client, pid, note).json()
        observed(client, pid, worker)
        cap = declare(client, worker["child_id"], ("text",))
        order = claim(client, worker, cap, worker["child_id"], worker["dispatch_id"]).json()
        updated = submit(client, order, READY + "附复测记录。")
        seat = take(client, pid, tmp_path, "verify-update", "reviewer")
        accepted = review(client, seat, review_request(seat, updated, proof(updated)))
        assert consumed["attempt_id"] != seat["attempt_id"] and consumed["review_id"] != accepted["review_id"]
    sid = source["task_id"]
    response = client.post(f"/api/v2/host/projects/{pid}/dispatch-next", json={
        "identity": ident("root"), "request_key": "qa-correction",
        "rework": {"task_id": sid, "attempt_id": seat["attempt_id"], "review_id": accepted["review_id"],
                   "qa_attempt_id": qa["attempt_id"], "qa_review_id": failed["review_id"]}})
    actual = (response.status_code, Store().get("tasks", sid)["status"])
    if replaced:
        assert actual == (409, "DONE")
        assert not any(s.get("rework") for s in Store().list("settings", "native_dispatch_project", pid))
    else:
        assert actual == (200, "UNVERIFIED") and response.json()["dispatch"]


@pytest.mark.parametrize("state", ["waiting", "withdrawn", "claimed"])
def test_clarification_never_waits_for_unclaimable_peers(client, tmp_path, state):
    pid, mid, body = setup_plan(client, named=False)
    body["tasks"].append({"key": "other", "title": "标签清单", "node": "b", "description": "整理标签"})
    tasks = start(client, pid, body)
    orders = [take(client, pid, tmp_path, f"work-{i}") for i in range(2)]
    check, = [order for order in orders if order["task_id"] == tasks[SOURCE]["task_id"]]
    other, = [order for order in orders if order != check]
    saved = submit(client, check, PENDING if state == "waiting" else READY)
    seat = take(client, pid, tmp_path, "verify", "reviewer")
    accepted = review(client, seat, review_request(seat, saved, None if state == "waiting" else proof(saved)))
    target = tasks[NOTICE]["task_id"]
    if state == "claimed":
        active = take(client, pid, tmp_path, "notice")
        assert active["task_id"] == target
    url = f"/api/v2/host/attempts/{other['attempt_id']}"
    lease = {k: other[k] for k in ("identity", "lease_id", "fencing_token")}
    message = {**lease, "recipient_task_id": target, "client_message_id": "ask", "topic": "核对", "content": "请确认。"}
    if state != "waiting":
        opened = client.post(url + "/send", json=message)
        assert opened.status_code == 200
        supplement(client, mid, tasks[SOURCE], seat, accepted, "撤回第四座复测记录。")
    peers = client.post(url + "/peers", json=lease).json()["items"]
    listed = any(item["task_id"] == target for item in peers)
    if state == "claimed":
        assert listed and client.post("/api/v2/host/results", json=result(other)).status_code == 409
        return
    if state == "waiting":
        sent = client.post(url + "/send", json=message)
        posted = client.post("/api/v2/host/results", json=result(other))
        assert (listed, sent.status_code, posted.status_code) == (False, 403, 201)
        assert not Store().list("collaborations", "project_id", pid)
        assert not Store().list("collaboration_messages", "project_id", pid)
    else:
        posted = client.post("/api/v2/host/results", json=result(other))
        thread = Store().get("collaborations", opened.json()["collaboration_id"])
        assert (listed, posted.status_code, thread["status"]) == (False, 201, "UNANSWERED")
        assert "adoption" not in thread and "decision_id" not in thread
        assert not Store().list("decisions", "project_id", pid)
        message = {"collaboration_id": thread["collaboration_id"], "status": "UNANSWERED",
                   "from_task": "标签清单", "to_task": NOTICE}
        # Only the root gets a reminder, never a copy of the question or attachment.
        check = dispatch(client, pid, tmp_path, key="follow-up").json()
        assert "follow_up" not in check and check["phase"] == "reviewer"
        assert activation(client, pid, check).status_code == 200
        reply = activation(client, pid, check, observe=True)
        assert reply.json()["follow_up"] == [message]
        assert activation(client, pid, check, observe=True).json() == reply.json()
        assert not Store().list("decisions", "project_id", pid)


def status_order(client, tmp_path, role):
    if role == "source":
        pid, _, body = setup_plan(client, named=False)
        start(client, pid, body)
    else:
        pid, _, _, saved, seat = prepared(client, tmp_path, named=False)
        review(client, seat, review_request(seat, saved, proof(saved)))
    return pid, take(client, pid, tmp_path, role)


@pytest.mark.parametrize("role", ["source", "consumer"])
def test_status_only_orders_can_correct_oversize_before_submit(client, tmp_path, role):
    pid, order = status_order(client, tmp_path, role)
    data = result(order)
    fits = "甲" * 21_333 + "x"
    assert len(fits.encode("utf-8")) == 64_000
    data["artifacts"][0]["content"] = fits + "x"
    rejected = client.post("/api/v2/host/results", json=data)
    assert rejected.status_code == 422
    assert order["task_input"]["review_output_max_bytes"] == 64_000
    assert Store().get("attempts", order["attempt_id"])["status"] == "RUNNING"
    assert not Store().list("artifacts", "attempt_id", order["attempt_id"])
    data["artifacts"][0]["content"] = fits
    corrected = client.post("/api/v2/host/results", json=data)
    assert corrected.status_code == 201
    seat = take(client, pid, tmp_path, "review-fit", "reviewer")
    assert seat["review"]["artifacts"][0]["content"] == fits
    decision = review(client, seat, review_request(seat, corrected.json()))
    assert decision["conclusion"] == "PASSED"


def claim_recheck(client, pid, seat):
    assert activation(client, pid, seat).json()["status"] == "READY"
    observed(client, pid, seat)
    cap = declare(client, seat["child_id"], ("text",))
    order = claim(client, seat, cap, seat["child_id"], seat["dispatch_id"])
    assert order.status_code == 201, order.text
    return order.json()


def reserve_middle(client, tmp_path, mode):
    rule_bc = "说明中的地点经核实后才可起草标签清单。"
    pid, mid = register(client, REQUEST + rule_bc + "请把 report.txt 交给撰稿组。")
    body = plan(client)
    body["nodes"][2]["title"] = "撰稿组"
    body["tasks"] = [
        {"key": "a", "title": SOURCE, "node": "a", "description": RULE},
        {"key": "b", "title": NOTICE, "node": "b", "description": {"excerpts": [RULE, rule_bc]},
         "dependencies": ["a"], "start_conditions": {"a": RULE}, "reviewed_inputs": {"a": "report.txt"}},
        {"key": "c", "title": "标签清单", "node": "a", "description": rule_bc,
         "dependencies": ["b"], "start_conditions": {"b": rule_bc}},
    ]
    tasks = start(client, pid, body)
    a = submit(client, take(client, pid, tmp_path, "a1"), READY)
    ra = take(client, pid, tmp_path, "a1-review", "reviewer")
    accepted_a = review(client, ra, review_request(ra, a, proof(a)))
    first_b = take(client, pid, tmp_path, "b1")
    assert read(client, first_b, a["artifact_ids"][0]).json()["content"] == READY
    b = submit(client, first_b, "开放说明的地点待核。")
    rb = take(client, pid, tmp_path, "b1-review", "reviewer")
    accepted_b = review(client, rb, review_request(rb, b))
    waiting = dispatch(client, pid, tmp_path, key="wait-for-b").json()
    assert waiting["status"] == "WAITING_FOR_EVIDENCE"
    assert waiting["waiting"][0]["task_id"] == tasks["标签清单"]["task_id"]
    note = supplement(client, mid, tasks[NOTICE], rb, accepted_b, "开放说明的地点已核实。", key="b-note")
    old = recheck(client, pid, note, "b-reserved").json()
    assert old["dispatch"] and old["task_id"] == first_b["task_id"] and old["status"] == "RESERVED"
    if mode == "intact":
        return pid, note, old, a
    if mode in ("unknown", "started"):
        assert activation(client, pid, old).status_code == 200
        if mode == "started":
            observed(client, pid, old)
    change = supplement(client, mid, tasks[SOURCE], ra, accepted_a, READY + "已补充核验时间。", key="a-note")
    assert Store().get("settings", old["setting_id"])["status"] == "SUPERSEDED"
    assert activation(client, pid, old).status_code == 409
    assert activation(client, pid, old, observe=True).status_code == 409
    assert recheck(client, pid, note, "b-too-early").status_code == 409
    a2 = recheck(client, pid, change, "a2").json()
    revised = submit(client, claim_recheck(client, pid, a2), change["content"])
    if mode == "newer":
        prior = note
        note = supplement(client, mid, tasks[NOTICE], rb, accepted_b, "开放说明的地点及日期已核实。", key="updated-b")
    verifier = take(client, pid, tmp_path, "a2-review", "reviewer")
    review(client, verifier, review_request(verifier, revised, proof(revised)))
    if mode == "newer":
        assert recheck(client, pid, prior, "outdated").status_code == 409
    return pid, note, old, revised


@pytest.mark.parametrize("mode", ["intact", "reserved", "newer"])
def test_middle_recheck_survives_changed_prerequisite(client, tmp_path, mode):
    pid, note, old, current = reserve_middle(client, tmp_path, mode)
    fresh = old
    if mode != "intact":
        resumed = recheck(client, pid, note, "b-resume")
        assert resumed.status_code == 200 and resumed.json()["dispatch"], resumed.text
        fresh = resumed.json()
        assert fresh["child_id"] != old["child_id"] and fresh["dispatch_id"] != old["dispatch_id"]
        assert fresh["condition_proofs"] != old["condition_proofs"]
        assert activation(client, pid, old).status_code == 409
        assert activation(client, pid, old, observe=True).status_code == 409
        assert not recheck(client, pid, note, "b-resume").json()["dispatch"]
    assert fresh["task_id"] == note["task_id"] and fresh["attempt_id"] == old["attempt_id"]
    assert fresh["recheck"] == {k: v for k, v in note.items() if k != "content"}
    assert recheck(client, pid, note, "b-duplicate").status_code == 409
    order = claim_recheck(client, pid, fresh)
    assert order["task_input"]["supplement"] == {k: note[k] for k in ("message_id", "content")}
    assert [item["artifact_id"] for item in order["upstream_artifacts"]] == current["artifact_ids"][:1]
    assert read(client, order, current["artifact_ids"][0]).status_code == 200
    updated = submit(client, order, note["content"])
    seat = take(client, pid, tmp_path, "b2-review", "reviewer")
    assert seat["review"]["supplement"] == order["task_input"]["supplement"]
    assert not dispatch(client, pid, tmp_path, key="c-too-early").json()["dispatch"]
    rule, = seat["review"]["start_conditions"]
    check = review_request(seat, updated)
    check["confirmed_conditions"] = {rule["condition_id"]: {
        "evidence_id": updated["evidence_ids"][0], "quote": note["content"]}}
    review(client, seat, check)
    assert recheck(client, pid, note, "b-replay").status_code == 409
    assert take(client, pid, tmp_path, "after-b2")["task_input"]["title"] == "标签清单"


@pytest.mark.parametrize("mode", ["reserved", "unknown", "started"])
def test_interrupted_middle_is_not_automatically_restarted(client, tmp_path, mode):
    pid, note, old, _ = reserve_middle(client, tmp_path, mode)
    normal = dispatch(client, pid, tmp_path, key="ordinary")
    assert normal.status_code == 200 and not normal.json()["dispatch"]
    assert retry_after_failure(client, pid, note, "ordinary-retry").status_code == 409
    assert activation(client, pid, old, observe=True).status_code == 409
    if mode != "reserved":
        assert recheck(client, pid, note, "uncertain-recheck").status_code == 409


def negative(client, pid, intent, **fields):
    payload = {"identity": ident("root"), "request_key": intent["request_key"],
               "dispatch_id": intent["dispatch_id"], "child_id": intent["child_id"]}
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-not-started", json={**payload, **fields})


@pytest.mark.parametrize("phase", ["worker", "reviewer"])
@pytest.mark.parametrize("reached", [False, True])
def test_preflight_failure_before_native_launch_can_be_reconciled_once(client, tmp_path, phase, reached):
    pid, _, body = setup_plan(client, conditional=False)
    start(client, pid, body)
    if phase == "reviewer":
        submit(client, take(client, pid, tmp_path, "source"), READY)
    old = dispatch(client, pid, tmp_path, key="first").json()
    assert old["phase"] == phase
    if reached:
        assert activation(client, pid, old).status_code == 200
    for wrong in ({"identity": ident("other")}, {"child_id": "foreign"}, {"request_key": "different"}):
        assert negative(client, pid, old, **wrong).status_code == 403
    assert not dispatch(client, pid, tmp_path, key="not-yet").json()["dispatch"]
    reply = {"status": "NOT_STARTED", "dispatch_id": old["dispatch_id"], "child_id": old["child_id"]}
    assert negative(client, pid, old).json() == reply
    assert negative(client, pid, old).json() == reply
    assert not dispatch(client, pid, tmp_path, key="first").json()["dispatch"]
    assert activation(client, pid, old, observe=True).status_code == 409
    fresh = dispatch(client, pid, tmp_path, key="replace").json()
    assert fresh["child_id"] != old["child_id"] and fresh["task_id"] == old["task_id"]
    assert fresh["phase"] == phase and fresh["attempt_id"] == old["attempt_id"]
    assert activation(client, pid, fresh).status_code == 200
    observed(client, pid, fresh)
    assert negative(client, pid, fresh).status_code == 409
    assert negative(client, pid, old).json() == reply
    assert not dispatch(client, pid, tmp_path, key="duplicate").json()["dispatch"]


def test_system_pause_before_start_allows_fresh_reservation_on_resume(client, tmp_path):
    pid, _, body = setup_plan(client, conditional=False)
    start(client, pid, body)
    old = dispatch(client, pid, tmp_path, key="first").json()
    pause = "/api/v1/system/pause"
    assert client.post(pause, json={"enabled": False}).json()["pause_new_execution"]
    assert activation(client, pid, old).status_code == 409
    assert dispatch(client, pid, tmp_path, key="paused").status_code == 409
    assert not client.post(pause, json={"enabled": True}).json()["pause_new_execution"]
    fresh = dispatch(client, pid, tmp_path, key="resumed").json()
    assert fresh["dispatch"] and fresh["child_id"] != old["child_id"]
    assert activation(client, pid, old, observe=True).status_code == 409
    assert activation(client, pid, fresh).status_code == 200


@pytest.mark.parametrize("observe", [False, True])
def test_new_inspection_pauses_an_unclaimed_ordinary_consumer(client, tmp_path, observe):
    pid, mid, body = setup_plan(client)
    body["tasks"].append({"key": "archive", "node": "b", "title": "标签清单",
                          "dependencies": ["check"], "description": "整理标签"})
    tasks = start(client, pid, body)
    original = submit(client, take(client, pid, tmp_path, "source"), PENDING)
    seat = take(client, pid, tmp_path, "review", "reviewer")
    receipt = review(client, seat, review_request(seat, original))
    waiting = dispatch(client, pid, tmp_path, key="ordinary").json()
    assert waiting["task_id"] == tasks["标签清单"]["task_id"]
    if observe:
        assert activation(client, pid, waiting).status_code == 200
    note = supplement(client, mid, tasks[SOURCE], seat, receipt)
    second = recheck(client, pid, note).json()
    assert second["dispatch"] and second["task_id"] == tasks[SOURCE]["task_id"]
    assert activation(client, pid, waiting, observe=observe).status_code == 409
    assert not Store().list("host_work_orders", "task_id", waiting["task_id"])
    assert not dispatch(client, pid, tmp_path, key="while-busy").json()["dispatch"]


@pytest.mark.parametrize("stop", ["pause", "negative"])
def test_newer_note_can_resume_after_an_unclaimed_prior_note_and_a_stop(client, tmp_path, stop):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING)
    receipt = review(client, seat, review_request(seat, submitted))
    source = tasks[SOURCE]
    first = supplement(client, mid, source, seat, receipt)
    old = recheck(client, pid, first).json()
    assert activation(client, pid, old).status_code == 200
    observed(client, pid, old)
    latest = supplement(client, mid, source, seat, receipt, "撤回第四座已检查的补充信息。", key="withdraw")
    replacement = recheck(client, pid, latest, "replace").json()
    if stop == "pause":
        assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
        assert activation(client, pid, replacement).status_code == 409
        assert client.post(f"/api/v1/projects/{pid}/resume").status_code == 200
    else:
        assert negative(client, pid, replacement).json()["status"] == "NOT_STARTED"
    resumed = dispatch(client, pid, tmp_path, key="resume-latest").json()
    assert resumed["dispatch"] and resumed["recheck"] == replacement["recheck"]
    assert not dispatch(client, pid, tmp_path, key="once").json()["dispatch"]
    assert recheck(client, pid, first, "replay").status_code == 409
    assert activation(client, pid, replacement).status_code == 409
    assert activation(client, pid, old, observe=True).status_code == 409
    order = claim_recheck(client, pid, resumed)
    assert order["task_input"]["supplement"] == {k: latest[k] for k in ("message_id", "content")}
