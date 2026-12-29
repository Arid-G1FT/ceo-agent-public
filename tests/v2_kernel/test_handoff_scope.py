"""The approved handoff is bound to one job and its reviewed original."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client
from tests.v2_kernel.test_recipient_scope import ordinary_peer
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_conditions import (
    NOTICE, PRIVATE, READY, REQUEST, RULE, SOURCE, proof, review, review_request, setup_plan, submit,
)


def deliver(client, tmp_path, pid, tasks, name="report.txt", *, conditional=True):
    saved = submit(client, take(client, pid, tmp_path, "source"), READY, name=name)
    seat = take(client, pid, tmp_path, "verify", "reviewer")
    decision = review(client, seat, review_request(seat, saved, proof(saved) if conditional else None))
    orders = [take(client, pid, tmp_path, f"work-{i}") for i in range(2)]
    writer, = [o for o in orders if o["task_id"] == tasks[NOTICE]["task_id"]]
    peer, = [o for o in orders if o["task_id"] == tasks["标签清单"]["task_id"]]
    return saved["artifact_ids"], decision["review_id"], writer, peer


def send(client, sender, recipient, item=None):
    data = {k: sender[k] for k in ("identity", "lease_id", "fencing_token")}
    data.update(recipient_task_id=recipient["task_id"], content="核对日期。", topic="时间",
                client_message_id=item or "question", artifact_id=item)
    return client.post(f"/api/v2/host/attempts/{sender['attempt_id']}/send", json=data)


@pytest.mark.parametrize("name,phrase", [
    ("场地 核验.txt", "请把《场地 核验.txt》只交给撰稿组。"),
    ("Final report.txt", "请把“Final report.txt”仅交给撰稿组。"),
    ("Final report.txt", "请把 Final report.txt 只交给撰稿组。"),
    ("场地核验（第 1 版）.txt", "请将《场地核验（第 1 版）.txt》只交给撰稿组。"),
    ("report.txt", "请把「report.txt」只交给撰稿组。"),
    ("Final, notes 2.txt", "请把 `Final, notes 2.txt` 只交给撰稿组。"),
    ("report.txt", "请把 report.txt 只交给撰稿组。请给标签清单编号。"),
    ("记录，日期 1.2.txt", "请给标签清单编号。\n请把《记录，日期 1.2.txt》\r\n只交给\n撰稿组！"),
    ("文件  第 2 版.txt", "请仅向撰稿组交接「文件  第 2 版.txt」；另附日期。"),
    ("A, B. Final.txt", '请将 "A, B. Final.txt"，只交给撰稿组。'),
    ("notes + dates.txt", "只交给撰稿组：『notes + dates.txt』。"),
])
def test_exact_filename_for_claim_history_and_peer_delivery(client, tmp_path, name, phrase):
    pid, _, body = setup_plan(client, handoff=phrase)
    ordinary_peer(body)
    body["tasks"][1]["reviewed_inputs"]["check"] = name
    tasks = start(client, pid, body)
    (first, other), review_id, writer, peer = deliver(client, tmp_path, pid, tasks, name)
    ref, = writer["upstream_artifacts"]
    assert ref["artifact_id"] == first and ref["name"] == name
    assert [a["artifact_id"] for a in peer["upstream_artifacts"]] == [other]
    consumed = read(client, writer, first).json()
    assert consumed["review_id"] == review_id and consumed["content"] == READY
    assert all(consumed[k] == v for k, v in ref.items())
    assert read(client, writer, other).status_code == 403
    assert read(client, peer, other).json()["content"] == PRIVATE
    assert read(client, peer, first).status_code == 403
    assert send(client, writer, peer, first).status_code == 403
    db = Store()
    assert not db.list("collaboration_messages", "project_id", pid)
    message = send(client, writer, peer)
    assert message.status_code == 200
    # An old message may predate enforcement. Only the current work order grants this file.
    with db.transaction():
        db.update("collaboration_messages", message.json()["message_id"], {"attachment": ref})
    assert read(client, peer, first).status_code == 403
    assert [item["artifact_id"] for item in db.get("host_work_orders", peer["attempt_id"])["inputs"]] == [other]


@pytest.mark.parametrize("mark", ["!", "！"])
def test_start_sentence_terminator_keeps_exact_rule_and_handoff(client, tmp_path, mark):
    rule = RULE[:-1] + mark
    pid, _, body = setup_plan(client, request=REQUEST.replace(RULE, rule))
    for task in body["tasks"]:
        task["description"]["excerpts"][0] = rule
    body["tasks"][1]["start_conditions"]["check"] = rule
    start(client, pid, body)
    saved = submit(client, take(client, pid, tmp_path, "source"), READY)
    seat = take(client, pid, tmp_path, "review", "reviewer")
    condition, = seat["review"]["start_conditions"]
    assert condition["requirement"] == rule
    data = review_request(seat, saved)
    data["confirmed_conditions"] = {condition["condition_id"]: proof(saved)}
    review(client, seat, data)
    writer = take(client, pid, tmp_path, "author")
    assert [read(client, writer, i).status_code for i in saved["artifact_ids"]] == [200, 403]


@pytest.mark.parametrize("case", ["unknown", "role", "source", "conflict", "omitted", "mismatch", "unclear_chain"])
def test_unresolved_direction_holds_only_its_original(client, tmp_path, case):
    direction = {
        "unknown": "请把 report.txt 只交给校对组。",
        "source": "请把《未登记的任务》的 report.txt 仅交给撰稿组。",
        "conflict": "请把 report.txt 只交给撰稿组。只向标签组交接 report.txt。",
        "unclear_chain": "每项只向下一项交接 report.txt，其他文件限本项使用。",
    }.get(case, "请把 report.txt 只交给撰稿组。")
    pid, _, body = setup_plan(client, handoff=direction, named=case != "omitted")
    ordinary_peer(body)
    if case == "role":
        body["nodes"][1]["title"] = "撰稿组"
    if case == "mismatch":
        body["tasks"][1]["reviewed_inputs"]["check"] = "other.txt"
    tasks = start(client, pid, body)
    assert not tasks[NOTICE].get("reviewed_inputs")
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "交接冲突" in web and "report.txt" in web and "暂扣" in web
    assert "交接前项全部原件" not in web
    (first, other), _, writer, peer = deliver(client, tmp_path, pid, tasks)
    assert not writer["upstream_artifacts"]
    assert [a["artifact_id"] for a in peer["upstream_artifacts"]] == [other]
    assert all(read(client, order, first).status_code == 403 for order in (writer, peer))
    assert read(client, peer, other).json()["content"] == PRIVATE


@pytest.mark.parametrize("reverse", [False, True])
def test_conflict_does_not_revoke_a_different_selected_file(client, tmp_path, reverse):
    clauses = ["请把 report.txt 只交给撰稿组。", "请把 other.txt 仅交给标签组。", "请把 other.txt 只交给撰稿组。"]
    pid, _, body = setup_plan(client, handoff="".join(reversed(clauses) if reverse else clauses))
    ordinary_peer(body)
    body["tasks"][-1].update(description={"excerpts": ["另做标签清单。"]}, reviewed_inputs={"check": "other.txt"})
    tasks = start(client, pid, body)
    (first, other), _, writer, peer = deliver(client, tmp_path, pid, tasks)
    assert read(client, writer, first).json()["content"] == READY
    assert not peer["upstream_artifacts"]
    assert read(client, writer, other).status_code == read(client, peer, other).status_code == 403
    assert read(client, peer, first).status_code == 403
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "交接原件：report.txt" in web and "暂扣" in web and "other.txt" in web


def test_held_ordinary_selection_never_expands_to_siblings(client, tmp_path):
    pid, _, body = setup_plan(client, conditional=False, handoff="请把 report.txt 只交给未登记组。")
    ordinary_peer(body)
    tasks = start(client, pid, body)
    (first, other), _, writer, peer = deliver(client, tmp_path, pid, tasks, conditional=False)
    assert not writer["upstream_artifacts"]
    assert read(client, peer, first).status_code == 403
    assert read(client, peer, other).json()["content"] == PRIVATE
    assert send(client, peer, writer, other).status_code == 403
    ref, = peer["upstream_artifacts"]
    message = send(client, peer, writer)
    assert message.status_code == 200
    db = Store()
    with db.transaction():
        db.update("collaboration_messages", message.json()["message_id"], {"attachment": ref})
    assert read(client, writer, other).status_code == 403


@pytest.mark.parametrize("explicit,origin", [
    pytest.param(False, "", id="False"), pytest.param(True, "《核验记录》的", id="True"),
    pytest.param(True, "`核验记录`\n的\n", id="wrapped"),
])
def test_same_filename_is_scoped_to_the_named_source_or_held(client, tmp_path, explicit, origin):
    # The source title occurs exactly once, separate from a duplicate task excerpt error.
    request = REQUEST.removeprefix("摄影角要交核验记录。") if explicit else REQUEST
    pid, _, body = setup_plan(client, handoff=f"请只向撰稿组交接{origin}《report.txt》。", request=request)
    ordinary_peer(body)
    for task in body["tasks"][1:]:
        task["dependencies"].append("second")
    body["tasks"].append({"key": "second", "title": "资料汇编", "node": "a", "description": "整理资料。"})
    tasks = start(client, pid, body)
    sources = [take(client, pid, tmp_path, f"prepare-{i}") for i in range(2)]
    primary = tasks[SOURCE]["task_id"]
    saved = {o["task_id"]: submit(client, o, READY if o["task_id"] == primary else "同名旁件。") for o in sources}
    decisions = {}
    for i in range(2):
        seat = take(client, pid, tmp_path, f"approve-{i}", "reviewer")
        key = seat["task_id"]
        checks = proof(saved[key]) if key == primary else None
        decisions[key] = review(client, seat, review_request(seat, saved[key], checks))
    orders = [take(client, pid, tmp_path, f"receive-{i}") for i in range(2)]
    writer, = [o for o in orders if o["task_id"] == tasks[NOTICE]["task_id"]]
    peer, = [o for o in orders if o["task_id"] != writer["task_id"]]
    first, sibling = saved[primary]["artifact_ids"]
    second, extra = saved[tasks["资料汇编"]["task_id"]]["artifact_ids"]
    assert read(client, writer, second).status_code == read(client, peer, first).status_code == 403
    assert read(client, peer, sibling).status_code == read(client, peer, extra).status_code == 200
    if explicit:
        assert read(client, writer, first).json()["review_id"] == decisions[primary]["review_id"]
        assert read(client, peer, second).json()["content"] == "同名旁件。"
    else:
        assert read(client, writer, first).status_code == read(client, peer, second).status_code == 403
        assert "交接冲突" in client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text


def test_rechecked_exclusive_original_is_pinned_even_for_an_ordinary_recipient(client, tmp_path):
    from tests.v2_kernel.test_start_condition_edges import claim_recheck
    from tests.v2_kernel.test_start_conditions import PENDING, recheck, supplement

    pid, mid, body = setup_plan(client, named=False, handoff="请把《场地 记录.txt》只交给标签组。")
    ordinary_peer(body)
    tasks = start(client, pid, body)
    old = submit(client, take(client, pid, tmp_path, "inspect"), PENDING, name="场地 记录.txt")
    first = take(client, pid, tmp_path, "verify", "reviewer")
    passed = review(client, first, review_request(first, old))
    note = supplement(client, mid, tasks[SOURCE], first, passed)
    worker = claim_recheck(client, pid, recheck(client, pid, note).json())
    fresh = submit(client, worker, READY, name="场地 记录.txt")
    second = take(client, pid, tmp_path, "verify-new", "reviewer")
    reviewed = review(client, second, review_request(second, fresh, proof(fresh)))
    orders = [take(client, pid, tmp_path, f"after-{i}") for i in range(2)]
    labels, = [o for o in orders if o["task_id"] == tasks["标签清单"]["task_id"]]
    writer, = [o for o in orders if o["task_id"] == tasks[NOTICE]["task_id"]]
    message = send(client, writer, labels)
    assert message.status_code == 200
    db = Store()
    earlier = db.get("artifacts", old["artifact_ids"][0])
    ref = {k: earlier[k] for k in ("artifact_id", "version", "sha256", "name")}
    with db.transaction():
        db.update("collaboration_messages", message.json()["message_id"], {"attachment": ref})
    assert read(client, labels, ref["artifact_id"]).status_code == 403
    assert read(client, writer, fresh["artifact_ids"][0]).status_code == 403
    item = read(client, labels, fresh["artifact_ids"][0]).json()
    assert item["content"] == READY and item["review_id"] == reviewed["review_id"]
    assert item["attempt_id"] == worker["attempt_id"]


def test_preclaim_peer_cannot_attach_a_restricted_original(client, tmp_path):
    pid, _, body = setup_plan(client, handoff="请把《场地 核验.txt》只交给撰稿组。")
    body["tasks"][1]["reviewed_inputs"]["check"] = "场地 核验.txt"
    ordinary_peer(body)
    tasks = start(client, pid, body)
    saved = submit(client, take(client, pid, tmp_path, "inspect"), READY, name="场地 核验.txt")
    seat = take(client, pid, tmp_path, "verify", "reviewer")
    review(client, seat, review_request(seat, saved))
    labels = take(client, pid, tmp_path, "work")
    assert labels["task_id"] == tasks["标签清单"]["task_id"]
    assert not Store().list("host_work_orders", "task_id", tasks[NOTICE]["task_id"])
    assert read(client, labels, saved["artifact_ids"][0]).status_code == 403
    assert send(client, labels, tasks[NOTICE], saved["artifact_ids"][1]).status_code == 403
    assert not Store().list("collaboration_messages", "project_id", pid)


@pytest.mark.parametrize("reverse", [False, True])
def test_separate_quoted_withdrawal_keeps_the_other_grant(client, reverse):
    clauses = ["请把 report.txt 只交给撰稿组。", "请把《场地 附件.txt》只交给标签组。", "《场地 附件.txt》不得转交。"]
    pid, _, body = setup_plan(client, handoff="".join(reversed(clauses) if reverse else clauses))
    ordinary_peer(body)
    tasks = start(client, pid, body)
    assert tasks[NOTICE].get("reviewed_inputs") == {tasks[SOURCE]["task_id"]: "report.txt"}
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "交接原件：report.txt" in web and "场地 附件.txt" in web and "暂扣" in web
    assert web.count("交接冲突") == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_exclusive_recipient_prevails_over_a_broader_request(client, tmp_path, reverse):
    clauses = ["请把 report.txt 交给标签组。", "请把 report.txt 仅交给撰稿组。"]
    pid, _, body = setup_plan(client, handoff="".join(reversed(clauses) if reverse else clauses))
    ordinary_peer(body)
    if reverse:
        body["tasks"].reverse()
    tasks = start(client, pid, body)
    (first, other), _, writer, peer = deliver(client, tmp_path, pid, tasks)
    assert read(client, writer, first).json()["content"] == READY
    assert read(client, peer, first).status_code == 403
    assert read(client, peer, other).json()["content"] == PRIVATE


def test_frozen_conflict_does_not_prevent_independent_work(client, tmp_path):
    pid, _, body = setup_plan(client, handoff="请把《场地 & 附件.txt》只交给未登记组。")
    body["tasks"].append({"key": "parallel", "title": "整理时间", "node": "a", "description": "先列日期。"})
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 201, response.text
    info = response.json()["kickoff_report"]
    url = info["url"]
    web = client.get(url).text
    assert "交接冲突" in web and "暂扣" in web and "场地 &amp; 附件.txt" in web
    assert client.get(url + "?view=metadata").json()["revision"] == info["revision"]
    orders = [take(client, pid, tmp_path, f"start-{i}") for i in range(2)]
    assert {o["task_input"]["title"] for o in orders} == {SOURCE, "整理时间"}
    assert client.get(url).text == web


@pytest.mark.parametrize("phrase,assigned", [
    ("请把《report.txt》只交给撰稿组、标签组。", False),
    ("请把《report.txt》只交给撰稿组？", False),
    ("请把《report.txt》仅交给：撰稿组。", True),
    ("只交给撰稿组：\n《report.txt》。", True),
    ("请只把 report.txt 交给撰稿组。", True),
    ("《report.txt》：只交给撰稿组。", True),
    ("《report.txt》:\n只交给撰稿组。", True),
    ("《report.txt》\n：仅交给撰稿组！", True),
    ("请把 report.txt\r\n : \r\n只交给撰稿组。", True),
    ("只交给撰稿组\n：\n《report.txt》。", True),
    ("《report.txt》：只交给撰稿组？", False),
    ("《report.txt》\n:\n只交给撰稿组?", False),
    ("只交给撰稿组：《report.txt》？", False),
    ("《report.txt》：只交给撰稿组、标签组。", False),
    ("请只把\nreport.txt 交给撰稿组。", True),
    ("请把 report.txt，\n仅交给撰稿组。", True),
    ("请把 report.txt\n，\n仅交给撰稿组。", True),
    ("请把 report.txt 只交给\n：\n撰稿组。", True),
])
def test_receiver_punctuation_does_not_drop_exclusivity(client, tmp_path, phrase, assigned):
    pid, _, body = setup_plan(client, handoff=phrase)
    ordinary_peer(body)
    tasks = start(client, pid, body)
    (first, other), _, writer, peer = deliver(client, tmp_path, pid, tasks)
    assert read(client, peer, first).status_code == 403
    assert read(client, peer, other).status_code == 200
    assert read(client, writer, first).status_code == (200 if assigned else 403)
    assert read(client, writer, other).status_code == 403
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert ("交接冲突" in web and "暂扣" in web) is (not assigned)


@pytest.mark.parametrize("same_node,exclusive,allowed", [
    (True, False, True),
    (False, False, False),
    (True, True, False),
])
def test_multiple_orders_require_one_role_and_matching_explicit_inputs(
        client, tmp_path, same_node, exclusive, allowed):
    verb = "只交给" if exclusive else "交给"
    pid, _, body = setup_plan(client, handoff=f"请把 report.txt {verb}撰稿组。")
    ordinary_peer(body)
    archive = body["tasks"][-1]
    if same_node:
        archive["node"] = "b"
    else:
        body["nodes"][-1]["title"] = "撰稿组"
    archive.update(description={"excerpts": ["摄影角"]}, reviewed_inputs={"check": "report.txt"})
    tasks = start(client, pid, body)
    (first, other), review_id, writer, peer = deliver(client, tmp_path, pid, tasks)
    for order in (writer, peer):
        assert [a["artifact_id"] for a in order["upstream_artifacts"]] == ([first] if allowed else [])
        received = read(client, order, first)
        assert received.status_code == (200 if allowed else 403)
        if allowed:
            assert received.json()["review_id"] == review_id
        assert read(client, order, other).status_code == 403
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert ("交接冲突" in web) is (not allowed)


@pytest.mark.parametrize("phrase,allowed", [
    ("请把 `report.txt` 只交给撰稿组。", True),
    ("请将《核验记录》\n的《report.txt》仅交给撰稿组；另附日期。", True),
    ("请将“核验记录” 的\r\n「report.txt」仅交给撰稿组；另附日期。", True),
    ("请只向撰稿组交接`核验记录`\n的\n`report.txt`。", True),
    ("请将\n『核验记录』\n的\n`report.txt`\n仅\n交给\n“撰稿组”。", True),
    ("请把 `report.txt 只交给撰稿组。", False),
    ("请把《report.txt 只交给撰稿组。", False),
    ("请把 report.txt` 只交给撰稿组。", False),
    ("请将《核验记录》的“report.txt」仅交给撰稿组。", False),
    ("请将《核验记录的「report.txt」仅交给撰稿组。", False),
    ("请将《核验记录》\n的`report.txt`仅交给撰稿组？", False),
])
def test_wrapped_original_heading(client, tmp_path, phrase, allowed):
    request = REQUEST.removeprefix("摄影角要交核验记录。") if SOURCE in phrase else REQUEST
    pid, _, body = setup_plan(client, handoff=phrase, request=request)
    ordinary_peer(body)
    tasks = start(client, pid, body)
    (first, other), _, writer, peer = deliver(client, tmp_path, pid, tasks)
    assert [a["artifact_id"] for a in peer["upstream_artifacts"]] == [other]
    assert read(client, peer, first).status_code == 403
    assert read(client, peer, other).status_code == 200
    assert read(client, writer, first).status_code == (200 if allowed else 403)
    assert read(client, writer, other).status_code == 403
    page = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "report.txt" in page and ("交接冲突" in page) is (not allowed)


@pytest.mark.parametrize("wrapper", ["《》", "``"])
@pytest.mark.parametrize("closed", [False, True])
def test_possessive_inside_a_filename_is_not_a_source(client, tmp_path, wrapper, closed):
    name = "本期的报告.txt"
    field = wrapper[0] + name + (wrapper[1] if closed else "")
    pid, _, body = setup_plan(client, handoff=f"请把 {field} 只交给撰稿组。")
    ordinary_peer(body)
    body["tasks"][1]["reviewed_inputs"]["check"] = name
    tasks = start(client, pid, body)
    (first, other), _, writer, peer = deliver(client, tmp_path, pid, tasks, name)
    assert read(client, peer, first).status_code == read(client, writer, other).status_code == 403
    assert read(client, peer, other).status_code == 200
    assert read(client, writer, first).status_code == (200 if closed else 403)
