"""A named recipient does not give an ordinary peer access to a restricted original."""
import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client
from tests.v2_kernel.test_reviewed_inputs import read, start, take
from tests.v2_kernel.test_start_conditions import (
    NOTICE, READY, REQUEST, RULE, SOURCE, plan, proof, register, review, review_request, setup_plan, submit,
)


def ordinary_peer(body):
    body["nodes"].append({**body["nodes"][1], "title": "标签组", "key": "tags"})
    body["tasks"].append({"key": "labels", "node": "tags", "title": "标签清单",
                          "description": "另做标签清单。", "dependencies": ["check"]})


@pytest.mark.parametrize("phrase", [
    "请把 report.txt 只交给撰稿组。",
    "report.txt 只交给撰稿组。",
    "请把 report.txt 只交给撰稿组！",
    "请将《核验记录》的《report.txt》仅交给撰稿组；另附日期。",
    "请把 report.txt 只交给撰稿组\r\n另附日期。",
    "请把 report.txt 只交给撰稿组，标签清单请按名称排序。",
])
@pytest.mark.parametrize("named", [True, False])
def test_one_restricted_original_does_not_change_other_inputs(client, tmp_path, phrase, named):
    # A source named in the direction is already a title in the original.
    request = REQUEST.removeprefix("摄影角要交核验记录。") if "《核验记录》" in phrase else REQUEST
    pid, _, body = setup_plan(client, handoff=phrase, named=named, request=request)
    ordinary_peer(body)
    tasks = start(client, pid, body)
    submitted = submit(client, take(client, pid, tmp_path, "prepare"), READY)
    seat = take(client, pid, tmp_path, "verify", "reviewer")
    review(client, seat, review_request(seat, submitted, proof(submitted)))
    orders = [take(client, pid, tmp_path, f"write-{i}") for i in range(2)]
    writer, = (order for order in orders if order["task_id"] == tasks[NOTICE]["task_id"])
    labels, = (order for order in orders if order["task_id"] == tasks["标签清单"]["task_id"])
    first, other = submitted["artifact_ids"]
    assert [a["artifact_id"] for a in labels["upstream_artifacts"]] == [other]
    assert read(client, labels, first).status_code == 403
    assert read(client, labels, other).status_code == 200
    assert read(client, writer, first).status_code == (200 if named else 403)
    assert read(client, writer, other).status_code == 403
    report = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "report.txt" in report and "只交给撰稿组" in report
    assert "交接前项全部原件" not in report


@pytest.mark.parametrize("named", [True, False])
def test_one_restricted_original_rejects_duplicate_title(client, named):
    pid, _, body = setup_plan(client, handoff="请将《核验记录》的《report.txt》仅交给撰稿组；另附日期。", named=named)
    ordinary_peer(body)
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 422 and "ambiguous source excerpt" in response.json()["detail"]
    assert not Store().list("tasks", "project_id", pid)


@pytest.mark.parametrize("reverse", [True, False])
def test_independent_sorting_does_not_change_the_recipient(client, reverse):
    sentences = ["请把 report.txt 交给撰稿组。", "标签清单请按名称排序。"]
    pid, _, body = setup_plan(client, handoff="".join(reversed(sentences) if reverse else sentences))
    ordinary_peer(body)
    body["tasks"][-1]["description"] = sentences[1]
    tasks = start(client, pid, body)
    assert tasks[NOTICE]["reviewed_inputs"] == {tasks[SOURCE]["task_id"]: "report.txt"}


def test_ordinary_split_matches_the_files_in_each_recipient_card(client, tmp_path):
    text = "请把《report.txt》只交给撰稿组；请把 other.txt 只交给标签组。"
    pid, _, body = setup_plan(client, named=False, conditional=False, handoff=text)
    ordinary_peer(body)
    body["tasks"][0]["description"] = "核对场地。"
    tasks = start(client, pid, body)
    saved = submit(client, take(client, pid, tmp_path, "inspect"), READY)
    seat = take(client, pid, tmp_path, "review", "reviewer")
    review(client, seat, review_request(seat, saved))
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    for i in range(2):
        order = take(client, pid, tmp_path, f"write-{i}")
        writer = order["task_id"] == tasks[NOTICE]["task_id"]
        key, name = ("notice", "report.txt") if writer else ("labels", "other.txt")
        card = web.split(f"<strong>{key} · ")[1].split("</article>")[0]
        assert name in card and "交接前项全部原件" not in card
        assert [a["name"] for a in order["upstream_artifacts"]] == [name]
        assert [read(client, order, f).status_code for f in saved["artifact_ids"]] == (
            [200, 403] if writer else [403, 200])


def test_cannot_select_restricted_original_in_a_different_order(client):
    pid, _, body = setup_plan(client, handoff="请把 report.txt 只交给撰稿组。")
    ordinary_peer(body)
    body["tasks"][-1].update(description={"excerpts": ["另做标签清单。"]}, reviewed_inputs={"check": "report.txt"})
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 422
    assert "report.txt" not in response.text
    assert not Store().list("tasks", "project_id", pid)


@pytest.mark.parametrize("source", ["inspection-report.txt", "report.txt"])
def test_distinct_origin_and_full_filename_in_sequence(client, tmp_path, source):
    rule = "说明中的地点经核实后才可起草标签清单。"
    pid, _ = register(client, f"请提交核验记录。{RULE}{rule}另附日期。"
                              f"请把 {source} 只交给撰稿组。请把 report.txt 交给标签组。")
    body = plan(client)
    body["nodes"][2]["title"] = "撰稿组"
    body["nodes"].append({**body["nodes"][1], "key": "tags", "title": "标签组"})
    body["tasks"] = [
        {"key": "a", "title": SOURCE, "node": "a", "description": RULE},
        {"key": "b", "title": NOTICE, "node": "b", "description": {"excerpts": [RULE, rule]},
         "dependencies": ["a"], "start_conditions": {"a": RULE}, "reviewed_inputs": {"a": source}},
        {"key": "c", "title": "标签清单", "node": "tags", "description": {"excerpts": [rule]},
         "dependencies": ["b"], "start_conditions": {"b": rule}, "reviewed_inputs": {"b": "report.txt"}},
    ]
    tasks = start(client, pid, body)
    assert tasks[NOTICE].get("reviewed_inputs") == {tasks[SOURCE]["task_id"]: source}
    assert tasks["标签清单"].get("reviewed_inputs") == {tasks[NOTICE]["task_id"]: "report.txt"}
    report = submit(client, take(client, pid, tmp_path, "a"), READY, name=source)
    first = take(client, pid, tmp_path, "verify-a", "reviewer")
    review(client, first, review_request(first, report, proof(report)))
    writer = take(client, pid, tmp_path, "b")
    original = report["artifact_ids"][0]
    assert read(client, writer, original).json()["content"] == READY
    note = "说明中的地点已核实。"
    independent = submit(client, writer, note)
    second = take(client, pid, tmp_path, "verify-b", "reviewer")
    check, = second["review"]["start_conditions"]
    quote = {"evidence_id": independent["evidence_ids"][0], "quote": note}
    review(client, second, dict(review_request(second, independent), confirmed_conditions={check["condition_id"]: quote}))
    final = take(client, pid, tmp_path, "c")
    assert read(client, final, independent["artifact_ids"][0]).json()["content"] == note
    assert read(client, final, original).status_code == 403


@pytest.mark.parametrize("word", ["只交给", "交给"])
def test_named_input_is_not_permission_to_add_a_peer(client, tmp_path, word):
    pid, _, body = setup_plan(client, handoff=f"请把 report.txt {word}撰稿组。")
    ordinary_peer(body)
    body["tasks"][-1]["dependencies"] = []
    tasks = start(client, pid, body)
    orders = [take(client, pid, tmp_path, f"start-{i}") for i in range(2)]
    author, = (order for order in orders if order["task_id"] == tasks[SOURCE]["task_id"])
    other, = (order for order in orders if order["task_id"] != author["task_id"])
    saved = submit(client, author, READY)
    seat = take(client, pid, tmp_path, "inspect", "reviewer")
    review(client, seat, review_request(seat, saved, proof(saved)))
    writer = take(client, pid, tmp_path, "write")
    item = saved["artifact_ids"][0]
    assert read(client, writer, item).status_code == 200
    url = f"/api/v2/host/attempts/{writer['attempt_id']}/send"
    args = {key: writer[key] for key in ("identity", "lease_id", "fencing_token")}
    args.update(recipient_task_id=other["task_id"], topic="沟通", content="请核对日期。")
    message = client.post(url, json=dict(args, client_message_id="ask", artifact_id=item))
    assert message.status_code == 403
    assert read(client, other, item).status_code == 403
    assert client.post(url, json=dict(args, client_message_id="text-only")).status_code == 200


@pytest.mark.parametrize("reverse", [True, False])
def test_an_ordinary_handoff_does_not_displace_a_conditional_one(client, tmp_path, reverse):
    grants = ["请把 report.txt 交给撰稿组。", "请把 other.txt 交给标签组。"]
    pid, _, body = setup_plan(client, handoff="".join(reversed(grants) if reverse else grants))
    ordinary_peer(body)
    body["tasks"][-1].update(description={"excerpts": ["另做标签清单。"]}, reviewed_inputs={"check": "other.txt"})
    tasks = start(client, pid, body)
    saved = submit(client, take(client, pid, tmp_path, "prepare"), READY)
    seat = take(client, pid, tmp_path, "verify", "reviewer")
    review(client, seat, review_request(seat, saved, proof(saved)))
    for i in range(2):
        order = take(client, pid, tmp_path, f"write-{i}")
        index = 0 if order["task_id"] == tasks[NOTICE]["task_id"] else 1
        assert read(client, order, saved["artifact_ids"][index]).status_code == 200
        assert read(client, order, saved["artifact_ids"][1 - index]).status_code == 403


@pytest.mark.parametrize("exclusive", [False, True])
def test_explicit_limits_also_survive_an_ordinary_plan(client, tmp_path, exclusive):
    word = "只交给" if exclusive else "交给"
    pid, _, body = setup_plan(client, named=False, conditional=False, handoff=f"请把 report.txt {word}撰稿组。")
    ordinary_peer(body)
    body["tasks"][0]["description"] = "核对场地。"
    tasks = start(client, pid, body)
    saved = submit(client, take(client, pid, tmp_path, "prepare"), READY)
    seat = take(client, pid, tmp_path, "verify", "reviewer")
    review(client, seat, review_request(seat, saved))
    for i in range(2):
        order = take(client, pid, tmp_path, f"write-{i}")
        excluded = exclusive and order["task_id"] == tasks["标签清单"]["task_id"]
        statuses = [read(client, order, ref).status_code for ref in saved["artifact_ids"]]
        assert statuses == [403 if excluded else 200, 200]
