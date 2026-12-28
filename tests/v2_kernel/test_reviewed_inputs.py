"""An ordinary text order can name a reviewed source without predicting its contents."""

import json
from pathlib import Path

import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, ident, observed
from tests.v2_kernel.test_task_excerpts import plan, register


INTERNAL = "测量底稿仅给核算与其独审，两面墙各六格，留一格作标识。"
PUBLIC = "对外只写展览名和最终容量。"
REQUEST = f"请为冬季画展提供核算结论和征稿说明。{INTERNAL}{PUBLIC}由核准的结论决定对外容量。"
DECISION = "本次可接收十一幅。"


def make_plan(client):
    pid, _ = register(client, REQUEST)
    body = plan(client)
    body["nodes"][2]["title"] = "征稿"
    body["nodes"][3]["title"] = "核对容量"
    body["nodes"].append({**body["nodes"][3], "key": "editor", "title": "审稿"})
    body["tasks"] = [
        {"key": "measure", "title": "核算结论", "node": "a", "reviewer": "check",
         "description": {"excerpts": [INTERNAL]}},
        {"key": "publish", "title": "征稿说明", "node": "b", "reviewer": "editor",
         "description": {"excerpts": ["冬季画展", PUBLIC]}, "dependencies": ["measure"],
         "reviewed_inputs": {"measure": "capacity.txt"}},
    ]
    return pid, body


def start(client, pid, body):
    saved = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert saved.status_code == 201, saved.text
    return {task["title"]: task for task in saved.json()["tasks"]}


def take(client, pid, tmp_path, key, phase="worker"):
    seat = dispatch(client, pid, tmp_path, key=key).json()
    assert seat["phase"] == phase
    observed(client, pid, seat)
    cap = declare(client, seat["child_id"], ("text",))
    if phase == "reviewer":
        return seat
    response = claim(client, seat, cap, seat["child_id"], seat["dispatch_id"])
    assert response.status_code == 201, response.text
    return response.json()


def source_result(order):
    data = result(order)
    data["summary"] = "内部核算过程"
    data["artifacts"] = [{"name": "capacity.txt", "content": DECISION},
                         {"name": "private.txt", "content": INTERNAL}]
    data["evidence"] = [{"artifact_index": i, "statement": "核算说明仅供内部复核"} for i in range(2)]
    return data


def accept(client, seat, submitted):
    response = client.post(f"/api/v2/host/attempts/{seat['attempt_id']}/review", json={
        "identity": ident(seat["child_id"]), "idempotency_key": seat["dispatch_id"], "trace_id": "test-review",
        "conclusion": "PASSED", "evidence_refs": submitted["evidence_ids"]})
    assert response.status_code == 201, response.text
    return response.json()["review_id"]


def downstream(client, tmp_path):
    pid, body = make_plan(client)
    tasks = start(client, pid, body)
    first = take(client, pid, tmp_path, "measure")
    assert first["task_id"] == tasks["核算结论"]["task_id"]
    assert "capacity.txt" in first["task_input"]["description"]
    saved = client.post("/api/v2/host/results", json=source_result(first))
    assert saved.status_code == 201, saved.text
    review = take(client, pid, tmp_path, "verify", "reviewer")
    assert dispatch(client, pid, tmp_path, key="too-early").json()["dispatch"] is False
    review_id = accept(client, review, saved.json())
    second = take(client, pid, tmp_path, "copy")
    return pid, second, saved.json()["artifact_ids"], review_id


def read(client, order, artifact_id):
    body = {k: order[k] for k in ("identity", "lease_id", "fencing_token")}
    return client.post(f"/api/v2/host/attempts/{order['attempt_id']}/consume",
                       json={**body, "artifact_id": artifact_id})


def test_reviewed_inputs_are_pending_at_kickoff(client):
    pid, body = make_plan(client)
    tasks = start(client, pid, body)
    copy = tasks["征稿说明"]["description"]
    assert PUBLIC in copy and "capacity.txt" in copy and "复核" in copy
    assert INTERNAL not in copy and DECISION not in copy
    report = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "capacity.txt" in report and DECISION not in report
    frozen = next(e for e in Store().events(pid)["items"] if e["event_type"] == "HOST_PLAN_VALIDATED")
    assert frozen["payload"]["kickoff"]["tasks"][1]["reviewed_inputs"] == {"measure": "capacity.txt"}


def test_reviewed_inputs_require_read_and_show_only_designated_original(client, tmp_path):
    pid, order, (allowed, private), review_id = downstream(client, tmp_path)
    assert [item["artifact_id"] for item in order["upstream_artifacts"]] == [allowed]
    assert read(client, order, private).status_code == 403
    submission = result(order)
    submission["artifacts"][0]["content"] = "冬季画展征稿，欢迎提交作品。"

    def post():
        return client.post("/api/v2/host/results", json=submission)

    blocked = post()
    assert blocked.status_code == 409 and "consume" in blocked.text
    db = Store()
    assert not db.list("host_results", "attempt_id", order["attempt_id"])
    assert db.get("attempts", order["attempt_id"])["status"] == "RUNNING"
    original = read(client, order, allowed).json()
    assert original["content"] == DECISION and original["review_id"] == review_id
    assert read(client, order, allowed).json() == original
    saved = post()
    assert saved.status_code == 201 and post().json() == saved.json()
    assert len(saved.json()["inputs"]) == 1
    seat = take(client, pid, tmp_path, "editor", "reviewer")
    reviewed, = seat["review"]["inputs"]
    assert reviewed["content"] == DECISION and reviewed["review_id"] == review_id
    assert all(reviewed[k] == original[k] for k in ("artifact_id", "version", "sha256", "name"))
    visible = json.dumps([order, seat], ensure_ascii=False)
    assert all(v not in visible for v in (private, "private.txt", INTERNAL, "内部核算过程", "核算说明仅供内部复核"))
    accept(client, seat, saved.json())
    assert db.get("projects", pid)["status"] == "COMPLETED"


@pytest.mark.parametrize("fault", [
    "free_text", "invented_quote", "no_dependency", "other_parent", "partial", "duplicate",
    "wrong_name", "same_name", "missing_root", "source_files", "consumer_files",
])
def test_reviewed_inputs_invalid_source_keeps_the_draft(client, fault):
    pid, body = make_plan(client)
    source, copy = body["tasks"]
    if fault == "free_text":
        copy["description"] = "按已经核准的十一幅写稿"
    elif fault == "invented_quote":
        copy["description"]["excerpts"].append(DECISION)
    elif fault == "no_dependency":
        copy["dependencies"] = []
    elif fault == "other_parent":
        copy["reviewed_inputs"] = {"elsewhere": "capacity.txt"}
    elif fault in ("partial", "same_name"):
        body["tasks"].append({**source, "key": "also", "title": "附加", "description": "补充条件"})
        copy["dependencies"].append("also")
        if fault == "same_name":
            copy["reviewed_inputs"]["also"] = "capacity.txt"
    elif fault == "duplicate":
        copy["dependencies"].append("measure")
    elif fault == "wrong_name":
        copy["reviewed_inputs"]["measure"] = "../capacity.txt"
    elif fault == "missing_root":
        del body["root_capability_id"]
    else:
        target = source if fault == "source_files" else copy
        target["charter"] = {"tools": ["text"], "read": ["extra.md"]}
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 422
    assert DECISION not in response.text and INTERNAL not in response.text
    db = Store()
    assert db.get("projects", pid)["status"] == "DRAFT"
    assert not db.list("tasks") and not db.list("responsibility_nodes")


@pytest.mark.parametrize("fault", ["absent", "ambiguous", "not_text", "over_budget"])
def test_reviewed_inputs_need_one_named_source(client, tmp_path, fault):
    pid, body = make_plan(client)
    start(client, pid, body)
    order = take(client, pid, tmp_path, "source")
    wrong = source_result(order)
    first, other = wrong["artifacts"]
    if fault == "absent":
        first["name"] = "wrong.txt"
    elif fault == "ambiguous":
        other["name"] = first["name"]
    elif fault == "not_text":
        first["content_type"] = "application/octet-stream"
    else:
        first["content"] = "字" * 22000
    assert client.post("/api/v2/host/results", json=wrong).status_code == 422
    assert not Store().list("artifacts")
    assert client.post("/api/v2/host/results", json=source_result(order)).status_code == 201


@pytest.mark.parametrize("fault", ["version", "review_id", "sha256", "wrong_attempt", "lost_receipt", "original_changed"])
def test_reviewed_inputs_block_changed_or_unverifiable_read(client, tmp_path, fault):
    _, order, (allowed, _), _ = downstream(client, tmp_path)
    assert read(client, order, allowed).status_code == 200
    db = Store()
    aid = order["attempt_id"]
    inputs = db.get("host_work_orders", aid)["inputs"]
    if fault == "original_changed":
        stored = Path(db.get("artifacts", allowed)["storage_path"]).resolve()
        assert stored.is_relative_to(tmp_path.resolve())
        stored.write_text("changed after reading", encoding="utf-8")
    elif fault == "lost_receipt":
        db.update("host_work_orders", aid, {"inputs": []})
    else:
        inputs[0]["attempt_id" if fault == "wrong_attempt" else fault] = "changed"
        db.update("host_work_orders", aid, {"inputs": inputs})
    response = client.post("/api/v2/host/results", json=result(order))
    assert response.status_code == 409
    assert db.get("attempts", aid)["status"] == "RUNNING"


def test_reviewed_inputs_allow_a_blocked_report_without_reading(client, tmp_path):
    _, order, _, _ = downstream(client, tmp_path)
    msg = {**result(order), "status": "BLOCKED", "artifacts": [], "evidence": []}
    assert client.post("/api/v2/host/results", json=msg).status_code == 201


def test_reviewed_inputs_do_not_change_order_only_dependencies(client, tmp_path):
    pid, body = make_plan(client)
    copy = body["tasks"][1]
    del copy["reviewed_inputs"]
    copy["description"] = "仅等前项完成，无须引用原件。"
    start(client, pid, body)
    one = take(client, pid, tmp_path, "first")
    saved = client.post("/api/v2/host/results", json=source_result(one))
    assert saved.status_code == 201
    accept(client, take(client, pid, tmp_path, "audit", "reviewer"), saved.json())
    two = take(client, pid, tmp_path, "later")
    assert len(two["upstream_artifacts"]) == 2
    assert client.post("/api/v2/host/results", json=result(two)).status_code == 201


@pytest.mark.parametrize("stage", ["before_dispatch", "before_approval"])
def test_reviewed_inputs_recheck_read_for_independent_review(client, tmp_path, stage):
    pid, order, (allowed, _), _ = downstream(client, tmp_path)
    assert read(client, order, allowed).status_code == 200
    saved = client.post("/api/v2/host/results", json=result(order))
    assert saved.status_code == 201
    if stage == "before_approval":
        seat = take(client, pid, tmp_path, "editor", "reviewer")
    db = Store()
    db.update("host_work_orders", order["attempt_id"], {"inputs": []})
    if stage == "before_dispatch":
        response = dispatch(client, pid, tmp_path, key="editor")
    else:
        response = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json={
            "identity": ident(seat["child_id"]), "idempotency_key": seat["dispatch_id"],
            "trace_id": "editor", "conclusion": "PASSED", "evidence_refs": saved.json()["evidence_ids"]})
    assert response.status_code == 409 and "consume" in response.text
    assert db.get("projects", pid)["status"] == "ACTIVE"
    assert not db.get("attempts", order["attempt_id"])["review_id"]


def test_reviewed_inputs_count_source_bytes_in_review_limit(client, tmp_path):
    _, order, (allowed, _), _ = downstream(client, tmp_path)
    assert read(client, order, allowed).status_code == 200
    submission = result(order)
    space = 64000 - len(DECISION.encode())
    submission["artifacts"][0]["content"] = "x" * (space + 1)
    assert client.post("/api/v2/host/results", json=submission).status_code == 413
    submission["artifacts"][0]["content"] = "x" * space
    assert client.post("/api/v2/host/results", json=submission).status_code == 201


def test_reviewed_inputs_require_every_selected_parent(client, tmp_path):
    pid, body = make_plan(client)
    source, copy = body["tasks"]
    body["tasks"].append({**source, "key": "dates", "title": "活动日期", "description": "只给开放日期。"})
    copy["dependencies"].append("dates")
    copy["reviewed_inputs"]["dates"] = "dates.txt"
    tasks = start(client, pid, body)
    saved = {}
    for i in range(4):
        # The Kernel chooses whichever independent producer or review is ready.
        seat = dispatch(client, pid, tmp_path, key=f"up-{i}").json()
        tid = seat["task_id"]
        assert tid != tasks["征稿说明"]["task_id"]
        observed(client, pid, seat)
        cap = declare(client, seat["child_id"], ("text",))
        if seat["phase"] == "reviewer":
            accept(client, seat, saved[tid])
            continue
        receipt = claim(client, seat, cap, seat["child_id"], seat["dispatch_id"]).json()
        msg = source_result(receipt)
        if tid == tasks["活动日期"]["task_id"]:
            msg["artifacts"][0] = {"name": "dates.txt", "content": "周日开放。"}
        posted = client.post("/api/v2/host/results", json=msg)
        assert posted.status_code == 201
        saved[tid] = posted.json()
    ticket = take(client, pid, tmp_path, "copy")
    left, right = ticket["upstream_artifacts"]
    assert {left["name"], right["name"]} == {"capacity.txt", "dates.txt"}
    assert read(client, ticket, left["artifact_id"]).status_code == 200
    assert client.post("/api/v2/host/results", json=result(ticket)).status_code == 409
    assert read(client, ticket, right["artifact_id"]).status_code == 200
    assert client.post("/api/v2/host/results", json=result(ticket)).status_code == 201


def test_reviewed_inputs_report_binds_each_name_to_its_actual_producer(client):
    pid, body = make_plan(client)
    source, copy = body["tasks"]
    other = {**source, "key": "calendar", "title": "日期核对", "description": "给出开放日期。"}
    copy["dependencies"].append("calendar")
    copy["reviewed_inputs"]["calendar"] = "dates.txt"
    companion = {**copy, "key": "board", "title": "冬季画展", "description": {"excerpts": [PUBLIC]},
                 "reviewed_inputs": {"calendar": "capacity.txt", "measure": "dates.txt"}}
    body["tasks"] += [other, companion]
    start(client, pid, body)
    report = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    first = report.split("publish · 征稿说明</strong>")[1].split("</article>")[0]
    second = report.split("board · 冬季画展</strong>")[1].split("</article>")[0]
    assert "measure · 核算结论 → capacity.txt" in first and "calendar · 日期核对 → dates.txt" in first
    assert "measure · 核算结论 → dates.txt" in second and "calendar · 日期核对 → capacity.txt" in second
    assert INTERNAL not in first + second


@pytest.mark.parametrize("historic", [False, True])
def test_reviewed_inputs_peer_cannot_add_unselected_sibling(client, tmp_path, historic):
    pid, body = make_plan(client)
    body["nodes"].append({**body["nodes"][1], "key": "archive", "title": "归档"})
    body["tasks"].append({"key": "file", "title": "整理核算记录", "node": "archive", "reviewer": "check",
                          "description": "归档两份原件。", "dependencies": ["measure"]})
    tasks = start(client, pid, body)
    first = take(client, pid, tmp_path, "produce")
    saved = client.post("/api/v2/host/results", json=source_result(first)).json()
    accept(client, take(client, pid, tmp_path, "verify", "reviewer"), saved)
    orders = [take(client, pid, tmp_path, f"copy-{i}") for i in range(2)]
    strict, = [o for o in orders if o["task_id"] == tasks["征稿说明"]["task_id"]]
    peer, = [o for o in orders if o["task_id"] != strict["task_id"]]
    allowed, private = saved["artifact_ids"]
    assert read(client, peer, private).json()["content"] == INTERNAL
    assert read(client, strict, private).status_code == 403

    def send(aid):
        lease = {k: peer[k] for k in ("identity", "lease_id", "fencing_token")}
        return client.post(f"/api/v2/host/attempts/{peer['attempt_id']}/send", json={
            **lease, "recipient_task_id": strict["task_id"], "client_message_id": aid,
            "content": "请确认原件。", "topic": "材料核对", "artifact_id": aid})

    db = Store()
    if historic:
        message = send(allowed)
        assert message.status_code == 200, message.text
        # Recreate a message saved before the consumer's selection was enforced.
        ref, = [ref for ref in peer["upstream_artifacts"] if ref["artifact_id"] == private]
        with db.transaction():
            db.update("collaboration_messages", message.json()["message_id"], {"attachment": ref})
    else:
        assert send(private).status_code == 403
        assert not db.list("collaborations", "project_id", pid)
        assert not db.list("collaboration_messages", "project_id", pid)
        assert send(allowed).status_code == 200
    assert read(client, strict, private).status_code == 403
    assert read(client, strict, allowed).json()["content"] == DECISION
    receipt, = db.get("host_work_orders", strict["attempt_id"])["inputs"]
    assert receipt["artifact_id"] == allowed


def test_reviewed_inputs_rework_checks_only_selected_original_and_its_receipt(client, tmp_path):
    pid, order, (allowed, private), passed = downstream(client, tmp_path)
    db = Store()
    original = db.get("attempts", db.get("artifacts", allowed)["attempt_id"])
    assert read(client, order, private).status_code == 403
    receipt = read(client, order, allowed).json()
    saved = client.post("/api/v2/host/results", json=result(order))
    assert saved.status_code == 201
    seat = take(client, pid, tmp_path, "editor", "reviewer")
    rejected = client.post(f"/api/v2/host/attempts/{order['attempt_id']}/review", json={
        "identity": ident(seat["child_id"]), "idempotency_key": seat["dispatch_id"], "trace_id": "defect",
        "conclusion": "UNVERIFIED", "evidence_refs": saved.json()["evidence_ids"],
        "findings": [{"severity": "major", "reason": "请重新核算结论。"}]})
    assert rejected.status_code == 201, rejected.text

    def reopen():
        return client.post(f"/api/v2/host/projects/{pid}/dispatch-next", json={
            "identity": ident("root"), "request_key": "correct", "native_workspace": str(tmp_path.resolve()),
            "rework": {"task_id": original["task_id"], "attempt_id": original["attempt_id"], "review_id": passed,
                       "qa_attempt_id": order["attempt_id"], "qa_review_id": rejected.json()["review_id"]}})

    aid = order["attempt_id"]
    inputs = db.get("host_work_orders", aid)["inputs"]
    assert len(inputs) == 1 and inputs[0]["artifact_id"] == receipt["artifact_id"] == allowed
    db.update("host_work_orders", aid, {"inputs": []})
    assert reopen().status_code == 409
    assert db.get("tasks", original["task_id"])["status"] == "DONE"
    db.update("host_work_orders", aid, {"inputs": inputs})
    response = reopen()
    assert response.status_code == 200, response.text
    retry = response.json()
    assert retry["dispatch"] and retry["task_id"] == original["task_id"]
    assert retry["rework"]["findings"] == rejected.json()["findings"]
    assert db.get("attempts", original["attempt_id"]) == original
    assert db.get("host_work_orders", aid)["inputs"] == inputs


@pytest.mark.parametrize("multiple", [False, True])
def test_reviewed_inputs_reserve_room_before_accepting_last_source(client, tmp_path, multiple):
    pid, body = make_plan(client)
    source, copy = body["tasks"]
    if multiple:
        body["nodes"].append({**body["nodes"][1], "key": "schedule", "title": "排期"})
        body["tasks"].append({**source, "key": "dates", "title": "核对日期", "node": "schedule",
                              "description": "确认日期。"})
        copy["dependencies"].append("dates")
        copy["reviewed_inputs"]["dates"] = "dates.txt"
    tasks = start(client, pid, body)
    workers = [take(client, pid, tmp_path, f"prep-{i}") for i in range(2 if multiple else 1)]

    def deliver(worker, data):
        payload = result(worker)
        name = "capacity.txt" if worker["task_id"] == tasks["核算结论"]["task_id"] else "dates.txt"
        payload["artifacts"] = [{"name": name, "content": data}]
        return client.post("/api/v2/host/results", json=payload)

    saved = {}
    if multiple:
        # Submitted but not yet reviewed. Concurrent producers share the same review budget.
        earlier = deliver(workers[0], "甲" * 10000)
        assert earlier.status_code == 201
        saved[workers[0]["attempt_id"]] = earlier.json()
    last = workers[-1]
    size = 34000 if multiple else 64000
    too_large = deliver(last, "a" * size)
    assert too_large.status_code == 422 and "downstream" in too_large.text
    db = Store()
    assert db.get("attempts", last["attempt_id"])["status"] == "RUNNING"
    assert not db.list("artifacts", "attempt_id", last["attempt_id"])
    fits = deliver(last, "a" * (size - 1))
    assert fits.status_code == 201, fits.text
    saved[last["attempt_id"]] = fits.json()
    for i in range(len(workers)):
        seat = take(client, pid, tmp_path, f"check-{i}", "reviewer")
        accept(client, seat, saved[seat["attempt_id"]])
    final = take(client, pid, tmp_path, "publish")
    assert final["task_input"]["review_output_max_bytes"] == 1
    assert "handoff_sizes" not in final
    for ref in final["upstream_artifacts"]:
        assert read(client, final, ref["artifact_id"]).status_code == 200
    payload = result(final)
    payload["artifacts"][0]["content"] = "甲"
    assert client.post("/api/v2/host/results", json=payload).status_code == 413
    payload["artifacts"][0]["content"] = "x"
    posted = client.post("/api/v2/host/results", json=payload)
    assert posted.status_code == 201, posted.text
    accept(client, take(client, pid, tmp_path, "approve", "reviewer"), posted.json())
    assert db.get("projects", pid)["status"] == "COMPLETED"


@pytest.mark.parametrize("active_recipient", [False, True])
def test_reviewed_inputs_cancel_only_releases_that_recipients_space(client, tmp_path, active_recipient):
    pid, body = make_plan(client)
    if active_recipient:
        copy = body["tasks"][1]
        body["tasks"].append({**copy, "key": "board", "title": "冬季画展", "description": {"excerpts": [PUBLIC]}})
    tasks = start(client, pid, body)
    original = take(client, pid, tmp_path, "source")
    cancelled = client.post(f"/api/v1/tasks/{tasks['征稿说明']['task_id']}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    payload = result(original)
    payload["artifacts"] = [{"name": "capacity.txt", "content": "a" * 64000}]
    response = client.post("/api/v2/host/results", json=payload)
    if active_recipient:
        assert response.status_code == 422 and "downstream" in response.text
        assert Store().get("attempts", original["attempt_id"])["status"] == "RUNNING"
    else:
        assert response.status_code == 201, response.text
        accept(client, take(client, pid, tmp_path, "check", "reviewer"), response.json())
        assert Store().get("tasks", original["task_id"])["status"] == "DONE"
