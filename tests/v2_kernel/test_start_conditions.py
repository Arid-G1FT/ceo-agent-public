"""A truthful inspection can pass without making it safe to start the next job."""
import json
from pathlib import Path

import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, ident, observed
from tests.v2_kernel.test_reviewed_inputs import start, take
from tests.v2_kernel.test_task_excerpts import plan, register


RULE = "四座展架均已检查且接待桌位置已核才可开始起草开放说明。"
ORDINARY = "请起草开放说明。"
PENDING = "只完成三座，第四座固定扣仍需复查。接待桌位置已核。"
READY = "四座展架均已核验，第四座固定扣已复查，接待桌位置已核。"
REQUEST = f"摄影角要交核验记录。{RULE}仅核验员可以看到内部记录。另做标签清单。"
SOURCE = "核验记录"
NOTICE = "开放说明"
PRIVATE = "内部记录编号 P17。"


def setup_plan(client, *, named=True, conditional=True, handoff=None, request=None):
    statement = ORDINARY if request is None and not conditional else RULE
    if request is None:
        request = REQUEST.replace(RULE, statement)
    if handoff is None:
        handoff = "请把 report.txt 交给撰稿组。" if named and conditional else ""
    pid, mid = register(client, request + handoff)
    body = plan(client)
    body["nodes"][2]["title"] = "撰稿组"
    source = {"key": "check", "node": "a", "title": SOURCE,
              "description": {"excerpts": [statement, "仅核验员可以看到内部记录。"]}}
    notice = {"key": "notice", "node": "b", "title": NOTICE,
              "dependencies": ["check"], "description": statement}
    if named:
        notice.update(description={"excerpts": [statement]}, reviewed_inputs={"check": "report.txt"})
    if conditional:
        notice["start_conditions"] = {"check": RULE}
    body["tasks"] = [source, notice]
    return pid, mid, body


def submit(client, order, content, *, name="report.txt"):
    data = result(order)
    data["artifacts"] = [{"name": name, "content": content}, {"name": "other.txt", "content": PRIVATE}]
    data["evidence"] = [{"artifact_index": i, "statement": f"第 {i + 1} 份核验记录"} for i in range(2)]
    response = client.post("/api/v2/host/results", json=data)
    assert response.status_code == 201, response.text
    return response.json()


def review_request(seat, submission, proof=None):
    data = {"identity": ident(seat["child_id"]), "idempotency_key": seat["dispatch_id"],
            "trace_id": "independent-review", "conclusion": "PASSED", "evidence_refs": submission["evidence_ids"]}
    if proof:
        condition, = seat["review"]["start_conditions"]
        assert condition["requirement"] == RULE
        data["confirmed_conditions"] = {condition["condition_id"]: proof}
    return data


def review(client, seat, data, expected=201):
    response = client.post(f"/api/v2/host/attempts/{seat['attempt_id']}/review", json=data)
    assert response.status_code == expected, response.text
    return response.json()


def prepared(client, tmp_path, content=READY, **kwargs):
    pid, mid, body = setup_plan(client, **kwargs)
    tasks = start(client, pid, body)
    first = take(client, pid, tmp_path, "measure")
    submission = submit(client, first, content)
    seat = take(client, pid, tmp_path, "verify", "reviewer")
    return pid, mid, tasks, submission, seat


def proof(submission):
    return {"evidence_id": submission["evidence_ids"][0], "quote": READY}


def activation(client, pid, intent, *, observe=False):
    body = {"identity": ident("root"), "dispatch_id": intent["dispatch_id"], "child_id": intent["child_id"]}
    if observe:
        body["message_id"] = "native"
    route = "dispatch-observed" if observe else "dispatch-ready"
    return client.post(f"/api/v2/host/projects/{pid}/{route}", json=body)


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("content", [PENDING, READY])
def test_acceptance_alone_never_confirms_readiness(client, tmp_path, content, named):
    pid, _, tasks, submitted, seat = prepared(client, tmp_path, content, named=named)
    report = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "开工前需独审确认" in report and RULE in report
    decision = review(client, seat, review_request(seat, submitted))
    assert decision["conclusion"] == "PASSED"
    assert Store().get("tasks", tasks[SOURCE]["task_id"])["status"] == "DONE"
    for verb in ("pause", "resume"):
        assert client.post(f"/api/v1/projects/{pid}/{verb}").status_code == 200
    response = dispatch(client, pid, tmp_path, key="not-yet").json()
    assert not response["dispatch"] and response["status"] == "WAITING_FOR_EVIDENCE"
    pending, = response["waiting"]
    assert pending["requirement"] == RULE and pending["task_id"] == tasks[NOTICE]["task_id"]
    assert pending["source_task_id"] == tasks[SOURCE]["task_id"] and pending["review_id"] == decision["review_id"]
    assert pending["responsible"] and pending["reviewer"] and PRIVATE not in json.dumps(response, ensure_ascii=False)
    assert not Store().list("host_work_orders", "task_id", pending["task_id"])
    assert not any(s["task_id"] == pending["task_id"] for s in Store().list("settings", "native_dispatch_project", pid))


@pytest.mark.parametrize("handoff,allowed", [
    ("", False),
    ("原件 report.txt 留在核验组。", False),
    ("请把 report.txt 交给校对组。", False),
    ("请把 other.txt 交给撰稿组。", False),
    ("请勿把 report.txt 交给撰稿组。", False),
    ("请把 report.txt 交给撰稿组。原件 report.txt 留在核验组。", False),
    ("例句：\n请把 report.txt 交给撰稿组。", False),
    ("“请把 report.txt 交给撰稿组。”", False),
    ("待本人确认后，把 report.txt 交给撰稿组。", False),
    ("请把 report.txt 交给撰稿组。交接前须先经我本人确认。", False),
    ("请把 report.txt 交给撰稿组。更正，原件只留核验组，撰稿组仅收通知。", False),
    ("请把 report.txt 交给撰稿组。上面这句话撤回。", False),
    ("请把 report.txt 交给撰稿组。前述交接只是待讨论的方案。", False),
    ("请把 report.txt 交给撰稿组。\n不过，得等我签字才能给。", False),
    ("下面是客户邮件原文。请把 report.txt 交给撰稿组。", False),
    ("以下仅是另一个项目的例子。请把 report.txt 交给撰稿组。", False),
    ("下句还要等我本人批准。请把 report.txt 交给撰稿组。", False),
    ("「第一句。请把 report.txt 交给撰稿组。第二句。」", False),
    ("待本人确认后，把《report.txt》交给撰稿组！", False),
    ("请把 report.txt 交给撰稿组，先等我签字。", False),
    ("请把 report.txt 交给撰稿组？", False),
    ("请把《report.txt》交给撰稿组。", True),
    ("请把 report.txt 交给 撰稿组。", True),
    ("请把 report.txt 交给撰稿组。内部记录不得转交。", True),
    ("请把 report.txt 交给撰稿组。other.txt 不得转交。", True),
    ("请把 report.txt 交给撰稿组。另一个文件 other.txt 不得转交。", True),
    ("其他事项先照旧。请把 report.txt 交给撰稿组。这一份不得转交。", False),
    ("请把 report.txt 交给撰稿组。所有文件不得转交。", False),
    ("下面只复述来信。请提交会议摘要。请把 report.txt 交给撰稿组。", False),
    ("请把 report.txt 交给撰稿组。只交文字。", True),
    ("请把 report.txt 交给撰稿组。另做标签清单。", True),
    ("请把 report.txt 交给撰稿组。另附日期。", True),
    ("请把 report.txt 交给撰稿组。另做标签清单。还要我批准。", False),
    ("请把 report.txt 交给撰稿组。另做标签清单。撤回刚才的交接。", False),
    ("请把 report.txt 交给撰稿组。", True),
    ("将 report.txt 交给撰稿组。", True),
    ("每项只向下一项交接 report.txt，其他文件限本项使用。", True),
])
def test_only_user_named_material_reaches_the_actual_recipient(client, tmp_path, handoff, allowed):
    from tests.v2_kernel.test_reviewed_inputs import read

    pid, _, tasks, submitted, seat = prepared(client, tmp_path, handoff=handoff)
    review(client, seat, review_request(seat, submitted, proof(submitted)))
    target = take(client, pid, tmp_path, "write")
    assert target["task_input"]["start_conditions_met"] is True
    first, other = submitted["artifact_ids"]
    response = read(client, target, first)
    assert response.status_code == (200 if allowed else 403)
    if allowed:
        assert response.json()["content"] == READY
    assert read(client, target, other).status_code == 403
    names = ["report.txt"] if allowed else []
    assert [item["name"] for item in target["upstream_artifacts"]] == names
    assert tasks[SOURCE].get("handoff_names", []) == names
    assert tasks[NOTICE].get("reviewed_inputs", {}) == ({tasks[SOURCE]["task_id"]: "report.txt"} if allowed else {})
    assert ("report.txt" in tasks[SOURCE]["description"]) == allowed
    assert ("report.txt" in target["task_input"]["description"]) == allowed
    assert seat["review"]["start_conditions"][0]["artifact_name"] == ("report.txt" if allowed else None)
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "接收人：撰稿组" in web and "开工前需独审确认" in web and RULE in web
    assert ("交接原件：report.txt" if allowed else "只通知开工条件已满足，不交接原件") in web


@pytest.mark.parametrize("ambiguity", ["roles", "tasks", "source", "branch", "unrelated", "misdirected"])
def test_never_guess_the_intended_source_or_recipient(client, ambiguity):
    handoff = {
        "branch": "每项只向下一项交接 report.txt，其他文件限本项使用。",
        "unrelated": "每项只向下一项交接 report.txt，其他文件限本项使用。",
        "misdirected": "请把《标签清单》的 report.txt 交给撰稿组。",
    }.get(ambiguity, "请把 report.txt 交给撰稿组。")
    pid, _, body = setup_plan(client, handoff=handoff)
    if ambiguity == "roles":
        body["nodes"][1]["title"] = "撰稿组"
    else:
        body["tasks"].append({"key": "labels", "title": "标签清单", "description": "核对标签",
                              "node": "b" if ambiguity == "tasks" else "a",
                              "dependencies": ["check"] if ambiguity == "branch" else []})
        if ambiguity in ("source", "misdirected"):
            body["tasks"][1]["dependencies"].append("labels")
    tasks = start(client, pid, body)
    assert "reviewed_inputs" not in tasks[NOTICE]
    assert "handoff_names" not in tasks[SOURCE]


def test_repeated_source_title_in_correspondence_still_requires_disambiguation(client):
    pid, _, body = setup_plan(client, handoff="下面只复述来信。请提交核验记录摘要。请把 report.txt 交给撰稿组。")
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 422 and "ambiguous source excerpt" in response.json()["detail"]
    assert not Store().list("tasks", "project_id", pid)


def test_plan_receipt_and_kickoff_show_the_same_automatic_reviewer_and_recipient(client):
    pid, _, body = setup_plan(client)
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 201, response.text
    receipt = response.json()
    url = receipt["kickoff_report"]["url"]
    assert receipt["kickoff_report"]["revision"] == client.get(url + "?view=metadata").json()["revision"]
    web = client.get(url).text
    assert "<strong>notice · 开放说明</strong>" in web and "<strong>check · 开放说明</strong>" not in web
    reviewer, = [n for n in receipt["nodes"] if n["runtime_profile"] == "independent_reviewer"]
    source, target = receipt["tasks"]
    assert source["reviewer_node_id"] == target["reviewer_node_id"] == reviewer["node_id"]
    assert target["start_conditions"] == {source["task_id"]: RULE}
    assert target["reviewed_inputs"] == {source["task_id"]: "report.txt"}
    assert f'独立复核：{reviewer["title"]} · check' in web
    assert "reviewer_node_id" not in Store().get("tasks", source["task_id"])


def test_handoff_matches_the_exact_file_and_role_including_punctuation(client, tmp_path):
    from tests.v2_kernel.test_reviewed_inputs import read

    name = "场地核验（定稿）.txt"
    pid, _, body = setup_plan(client, handoff=f"请把 {name} 交给撰稿组。")
    body["tasks"][1]["reviewed_inputs"]["check"] = name
    start(client, pid, body)
    first = take(client, pid, tmp_path, "inspect")
    submitted = submit(client, first, READY, name=name)
    seat = take(client, pid, tmp_path, "check", "reviewer")
    review(client, seat, review_request(seat, submitted, proof(submitted)))
    target = take(client, pid, tmp_path, "write")
    assert [item["name"] for item in target["upstream_artifacts"]] == [name]
    assert read(client, target, submitted["artifact_ids"][0]).json()["content"] == READY
    assert read(client, target, submitted["artifact_ids"][1]).status_code == 403


def test_ordinary_unrestricted_material_is_visible_in_the_plan(client):
    pid, _, body = setup_plan(client, named=False, conditional=False)
    start(client, pid, body)
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "未登记额外开工条件" in web and "前项全部原件" in web


def test_independent_confirmation_only_releases_named_input(client, tmp_path):
    pid, _, tasks, submitted, seat = prepared(client, tmp_path)
    data = review_request(seat, submitted, proof(submitted))
    receipt = review(client, seat, data)
    assert receipt["conclusion"] == "PASSED" and review(client, seat, data) == receipt
    intent = dispatch(client, pid, tmp_path, key="now").json()
    assert intent["task_id"] == tasks[NOTICE]["task_id"]
    assert PRIVATE not in json.dumps(intent, ensure_ascii=False)
    assert not dispatch(client, pid, tmp_path, key="now").json()["dispatch"]
    assert not dispatch(client, pid, tmp_path, key="again").json()["dispatch"]
    assert activation(client, pid, intent).json()["status"] == "READY"
    observed(client, pid, intent)
    cap = declare(client, intent["child_id"], ("text",))
    assignment = claim(client, intent, cap, intent["child_id"], intent["dispatch_id"]).json()
    assert [ref["name"] for ref in assignment["upstream_artifacts"]] == ["report.txt"]


@pytest.mark.parametrize("fault", ["wrong-evidence", "sibling", "wrong-quote", "wrong-condition", "unverified"])
def test_bad_proof_cannot_record_a_positive_or_lose_the_review(client, tmp_path, fault):
    pid, _, tasks, submitted, seat = prepared(client, tmp_path)
    data = review_request(seat, submitted, proof(submitted))
    key, = data["confirmed_conditions"]
    item = data["confirmed_conditions"][key]
    if fault == "wrong-evidence":
        item["evidence_id"] = "foreign"
    if fault == "sibling":
        item.update(evidence_id=submitted["evidence_ids"][1], quote=PRIVATE)
    if fault == "wrong-quote":
        item["quote"] = "已经签收"
    if fault == "wrong-condition":
        data["confirmed_conditions"] = {"other-task": item}
    if fault == "unverified":
        data["unverified"] = ["接待桌未核实"]
    review(client, seat, data, 409)
    assert not Store().list("reviews", "attempt_id", seat["attempt_id"])
    review(client, seat, review_request(seat, submitted))
    assert not dispatch(client, pid, tmp_path).json()["dispatch"]


@pytest.mark.parametrize("rule,expected", [
    ("另做标签清单。", 422),
    ("请制作开放说明。", 422),
    ("开放说明里列明日期。", 422),
    ("核实时间后才可起草标签清单。", 422),
    ("无需等待核验完成后再写开放说明。", 422),
    ("不用等核验完成后再写开放说明。", 422),
    ("无须等核验完成后再写开放说明。", 422),
    ("不必等核验完成后才可起草开放说明。", 422),
    ("没有必要等核验通过后再写开放说明。", 422),
    ("没必要等核验通过后再写开放说明。", 422),
    ("核验通过后才能开工。", 201),
    ("只有核对完地点，才可以开始起草开放说明。", 201),
    ("接待桌位置确认后再写开放说明。", 201),
    ("Start writing 开放说明 only after verifying the address.", 201),
])
def test_producer_and_recipient_must_share_an_explicit_start_prerequisite(client, rule, expected):
    pid, _ = register(client, "请提交核验记录。" + rule)
    body = plan(client)
    body["tasks"] = [
        {"key": "source", "node": "a", "title": SOURCE, "description": rule},
        {"key": "target", "node": "b", "title": NOTICE, "description": rule,
         "dependencies": ["source"], "start_conditions": {"source": rule}},
    ]
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == expected, response.text
    if expected == 422:
        assert not Store().list("tasks", "project_id", pid)
        assert Store().get("projects", pid)["status"] == "DRAFT"


@pytest.mark.parametrize("tail,expected", [
    ("更正，不用等核验结果，直接写开放说明。", 422),
    ("更正，不用等核验结果，直接开工。", 422),
    ("更正，不必等待核验结果。", 422),
    ("这个条件取消，马上写开放说明。", 422),
    ("交付时间另行通知。这个条件取消，马上写开放说明。", 422),
    ("更正，开放说明不必再等核验结果。", 422),
    ("上面的等待要求撤销，直接开工。", 422),
    ("撤回这条等待要求，直接开工。", 422),
    ("取消这个开工条件。", 422),
    ("上一句只是示例。", 422),
    ("标签清单不用等核验结果，先做清单。", 201),
    ("标签清单无需等待核验结果，开放说明仍要等。", 201),
    ("标签清单不用等开放说明。", 201),
    ("不用等开放说明。", 201),
    ("更正，不用等核验结果，直接写标签清单。", 201),
    ("撤回标签清单的等待要求。", 201),
    ("这个条件不要取消。", 201),
    ("交付时间另行通知。", 201),
    ("请按日期顺序填写开放说明。", 201),
    ("撤回开放说明中的日期要求。", 201),
    ("另做标签清单。", 201),
    ("撤回标签清单的排序要求。", 201),
])
def test_waiting_rule_must_still_apply(client, tail, expected):
    rule = "核验通过后才能开工。"
    pid, _ = register(client, "请提交核验记录。" + rule + tail)
    body = plan(client)
    body["tasks"] = [
        {"key": "source", "node": "a", "title": SOURCE, "description": rule},
        {"key": "target", "node": "b", "title": NOTICE, "description": rule,
         "dependencies": ["source"], "start_conditions": {"source": rule}},
    ]
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == expected, response.text
    if expected == 422:
        assert not Store().list("tasks", "project_id", pid)
        assert Store().get("projects", pid)["status"] == "DRAFT"
    else:
        source, target = response.json()["tasks"]
        assert target["start_conditions"] == {source["task_id"]: rule}


def test_withdrawn_wait_leaves_an_ordinary_dependency(client, tmp_path):
    correction = "更正，不用等核验结果，直接写开放说明。"
    pid, _, body = setup_plan(client, named=False, conditional=False, request=REQUEST + correction)
    body["tasks"][1]["description"] = correction
    tasks = start(client, pid, body)
    report = submit(client, take(client, pid, tmp_path, "inspect"), PENDING)
    seat = take(client, pid, tmp_path, "review", "reviewer")
    assert "start_conditions" not in seat["review"]
    review(client, seat, review_request(seat, report))
    writer = take(client, pid, tmp_path, "write")
    assert writer["task_id"] == tasks[NOTICE]["task_id"]
    assert "start_conditions_met" not in writer["task_input"]
    assert {a["artifact_id"] for a in writer["upstream_artifacts"]} == set(report["artifact_ids"])


@pytest.mark.parametrize("conditional", [True, False])
def test_unsupported_correction_channel_only_blocks_conditional_plans(client, conditional):
    statement = RULE if conditional else ORDINARY
    pid, _ = register(client, REQUEST.replace(RULE, statement), harness="codex")
    body = plan(client)
    body["tasks"] = [
        {"key": "source", "node": "a", "title": SOURCE, "description": statement},
        {"key": "target", "node": "b", "title": NOTICE, "description": statement, "dependencies": ["source"]},
    ]
    if conditional:
        body["tasks"][1]["start_conditions"] = {"source": RULE}
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == (422 if conditional else 201), response.text
    if conditional:
        assert not Store().list("tasks", "project_id", pid)
        assert Store().get("projects", pid)["status"] == "DRAFT"


@pytest.mark.parametrize("mode", ["excerpts", "plain", "selected", "handoff", "exclusive", "request-only"])
def test_plan_cannot_omit_an_active_original_prerequisite(client, mode):
    direction = {"handoff": "请把 report.txt 交给撰稿组。", "exclusive": "请把 report.txt 只交给撰稿组。"}
    pid, _, body = setup_plan(client, request=REQUEST, named=mode == "selected", handoff=direction.get(mode))
    source, target = body["tasks"]
    del target["start_conditions"]
    if mode == "plain":
        source["description"] = RULE
    if mode in direction:
        from tests.v2_kernel.test_recipient_scope import ordinary_peer

        ordinary_peer(body)
        source["description"] = "核对场地。"
    if mode == "request-only":
        source["description"] = "核对场地。"
        target["description"] = ORDINARY
    reply = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert reply.status_code == 422
    assert "start_conditions" in reply.json()["detail"] and RULE not in reply.text
    db = Store()
    assert db.get("projects", pid)["status"] == "DRAFT"
    assert not db.list("tasks", "project_id", pid)
    assert not db.list("settings", "native_dispatch_project", pid)


@pytest.mark.parametrize("graph,statement,expected", [
    ("none", RULE, 422),
    ("unrelated", RULE, 422),
    ("excerpts", RULE, 422),
    ("none", "核验记录显示四座都已核实后再写开放说明。", 422),
    ("none", ORDINARY, 201),
    ("none", "先完成核验记录，然后再写开放说明。", 201),
    ("none", "《核验记录》通过独审后再写《开放说明》。", 201),
    ("none", "核验通过后才能开工。", 201),
    ("duplicate", RULE, 201),
    ("none", "例如，" + RULE, 201),
    ("none", "“请提交核验记录；" + RULE + "”", 201),
    ("none", RULE + "更正，不用等核验结果，直接写开放说明。", 201),
])
def test_named_gate_without_declaring_a_dependency(client, graph, statement, expected):
    pid, _, body = setup_plan(client, named=False, conditional=False, request=REQUEST.replace(RULE, statement))
    source, target = body["tasks"]
    if graph != "excerpts":
        source["description"] = "核对场地。"
    target.update(description=ORDINARY, dependencies=[])
    if graph == "unrelated":
        body["tasks"].append({"key": "labels", "title": "标签清单", "node": "b", "description": "整理清单。",
                              "dependencies": ["check"]})
    if graph == "duplicate":
        body["tasks"].append({**target, "key": "duplicate"})
    reply = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert reply.status_code == expected
    if expected == 201:
        assert all(not task.get("start_conditions") for task in reply.json()["tasks"])
    else:
        assert "start_conditions" in reply.json()["detail"] and statement not in reply.text
        db = Store()
        assert db.get("projects", pid)["status"] == "DRAFT"
        assert not db.list("tasks", "project_id", pid)
        assert not db.list("settings", "native_dispatch_project", pid)


@pytest.mark.parametrize("before,rule,after", [
    ("请提交核验记录。", "核验记录完成后再确认现场，" + RULE, ""),
    ("请提交核验记录；", RULE, ""),
    ("请提交核验记录;", RULE, ""),
    ("请提交核验记录。", RULE[:-1] + "；", "另做标签清单。"),
    ("请提交核验记录。", RULE.replace(NOTICE, "《开放说明》"), ""),
])
def test_omitted_gate_and_its_exact_binding(client, tmp_path, before, rule, after):
    pid, _ = register(client, before + rule + after)
    body = plan(client)
    body["tasks"] = [
        {"key": "check", "node": "a", "title": SOURCE, "description": rule},
        {"key": "notice", "node": "b", "title": NOTICE, "description": rule, "dependencies": ["check"]},
    ]
    reply = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert reply.status_code == 422 and "start_conditions" in reply.json()["detail"]
    db = Store()
    assert db.get("projects", pid)["status"] == "DRAFT"
    assert not db.list("tasks", "project_id", pid)
    assert not db.list("settings", "native_dispatch_project", pid)

    body["tasks"][1]["start_conditions"] = {"check": rule}
    tasks = start(client, pid, body)
    assert tasks[NOTICE]["start_conditions"] == {tasks[SOURCE]["task_id"]: rule}
    report = submit(client, take(client, pid, tmp_path, "inspect"), PENDING)
    seat = take(client, pid, tmp_path, "review", "reviewer")
    review(client, seat, review_request(seat, report))
    outcome = dispatch(client, pid, tmp_path, key="still-waiting").json()
    assert outcome["status"] == "WAITING_FOR_EVIDENCE" and not outcome["dispatch"]
    assert outcome["waiting"][0]["requirement"] == rule


@pytest.mark.parametrize("text,expected", [
    ("接待桌位置确认后再写开放说明。", 422),
    ("开放说明的开工前提是接待桌位置已核。", 422),
    ("Start writing 开放说明 only after verifying the address.", 422),
    ("先完成核验记录，然后再写开放说明。", 201),
    ("请先写核验记录，然后再起草开放说明。", 201),
    ("等核验记录完成后再写开放说明。", 201),
    ("核验记录写完之后，再起草开放说明。", 201),
    ("完成核验记录后再写开放说明。", 201),
    ("核验记录通过独审后再写开放说明。", 201),
    ("核验记录显示四座都已核实后再写开放说明。", 422),
    ("请分别提交核验记录和开放说明。", 201),
    ("无需等待核验完成后再写开放说明。", 201),
    ("例如，" + RULE, 201),
    ("这只是一个例子，" + RULE, 201),
    ("以下只是例子：\n" + RULE, 201),
    ("“旧版说明。" + RULE + "另做清单。”", 201),
    (RULE + "上一句只是示例。", 201),
    (RULE + "更正，不用等核验结果，直接写开放说明。", 201),
    ("接待桌位置已核才可开始起草标签清单。", 201),
])
def test_only_an_explicit_current_prerequisite_requires_a_binding(client, text, expected):
    pid, _ = register(client, "请提交核验记录。" + text)
    body = plan(client)
    body["tasks"] = [
        {"key": "source", "node": "a", "title": SOURCE, "description": "核对场地。"},
        {"key": "target", "node": "b", "title": NOTICE, "description": ORDINARY, "dependencies": ["source"]},
    ]
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == expected
    if expected == 201:
        assert not response.json()["tasks"][1].get("start_conditions")
    else:
        assert "start_conditions" in response.json()["detail"]
        assert not Store().list("tasks", "project_id", pid)


@pytest.mark.parametrize("rule,other", [(RULE, NOTICE), ("核验通过后才能开工。", "标签清单")])
def test_a_prerequisite_without_a_unique_recipient_is_not_assigned_by_guesswork(client, rule, other):
    pid, _ = register(client, "请提交核验记录。" + rule)
    body = plan(client)
    body["tasks"] = [
        {"key": "source", "node": "a", "title": SOURCE, "description": "核对场地。"},
        {"key": "target", "node": "b", "title": NOTICE, "description": ORDINARY, "dependencies": ["source"]},
        {"key": "other", "node": "b", "title": other, "description": "整理清单。", "dependencies": ["source"]},
    ]
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 201
    assert all(not t.get("start_conditions") for t in response.json()["tasks"])


def test_one_condition_cannot_mask_another_for_the_same_job(client):
    additional = "只有活动日期核实后才可起草开放说明。"
    pid, _, body = setup_plan(client, named=False, request=REQUEST + additional)
    target = body["tasks"][1]
    target.update(description=RULE + additional, dependencies=["check", "date"])
    body["tasks"].append({"key": "date", "title": "日期", "node": "a", "description": additional})
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 422 and "start_conditions" in response.json()["detail"]
    assert not Store().list("tasks", "project_id", pid)
    target["start_conditions"]["date"] = additional
    tasks = start(client, pid, body)
    assert tasks[NOTICE]["start_conditions"] == {tasks[SOURCE]["task_id"]: RULE, tasks["日期"]["task_id"]: additional}


@pytest.mark.parametrize("fault", ["invented", "partial", "different-source", "unknown", "no-source-quote", "no-root"])
def test_only_explicit_original_prerequisites_can_be_frozen(client, fault):
    pid, _, body = setup_plan(client)
    source, target = body["tasks"]
    rules = target["start_conditions"]
    if fault in ("invented", "partial"):
        rules["check"] = "同意发布。" if fault == "invented" else RULE[10:]
    elif fault == "different-source":
        source["start_conditions"] = {"notice": RULE}
    elif fault == "unknown":
        rules["unknown"] = RULE
    elif fault == "no-source-quote":
        source["description"] = {"excerpts": ["仅核验员可以看到内部记录。"]}
    elif fault == "no-root":
        del body["root_capability_id"]
    response = client.post(f"/api/v2/host/projects/{pid}/plan", json=body)
    assert response.status_code == 422 and not Store().list("tasks", "project_id", pid)


@pytest.mark.parametrize("phase", ["worker", "reviewer"])
@pytest.mark.parametrize("system", [False, True])
def test_pause_keeps_a_late_start_receipt_without_authorizing_work(client, tmp_path, phase, system):
    from tests.v2_kernel.test_host_native_dispatch import plan as ordinary_plan

    pid, task = ordinary_plan(client, tmp_path, declare(client, "root"), reviewer_files=True)
    if phase == "reviewer":
        worker = dispatch(client, pid, tmp_path).json()
        observed(client, pid, worker)
        cap = declare(client, worker["child_id"])
        order = claim(client, task, cap, worker["child_id"], worker["dispatch_id"]).json()
        saved = client.post("/api/v2/host/results", json=result(order))
        assert saved.status_code == 201
    url = f"/api/v2/host/projects/{pid}/dispatch-next"
    request = {"identity": ident("root"), "request_key": "checked", "require_preflight": True,
               "native_workspace": str(tmp_path.resolve())}
    seat = client.post(url, json=request).json()
    assert seat["phase"] == phase and activation(client, pid, seat).json()["status"] == "READY"
    cap = declare(client, seat["child_id"])
    if system:
        assert client.post("/api/v1/system/pause", json={"enabled": False}).json()["pause_new_execution"]
    else:
        assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
    assert activation(client, pid, seat).status_code == 409
    assert activation(client, pid, dict(seat, child_id="wrong"), observe=True).status_code == 403
    received = activation(client, pid, seat, observe=True)
    assert received.status_code == 200 and received.json()["status"] == "STARTED", received.text
    assert received.json()["model_step"] == "PAUSED"
    assert activation(client, pid, seat, observe=True).json() == received.json()
    assert dispatch(client, pid, tmp_path, key="paused").status_code == 409
    if system:
        assert not client.get("/api/v1/system/status").json()["execution_enabled"]
    else:
        assert Store().get("projects", pid)["status"] == "PAUSED"
    if phase == "worker":
        assert claim(client, task, cap, seat["child_id"], seat["dispatch_id"]).status_code == 409
        assert not Store().list("host_work_orders", "task_id", task["task_id"])
    else:
        review_url = f"/api/v2/host/attempts/{order['attempt_id']}/review"
        review = {"identity": ident(seat["child_id"]), "idempotency_key": seat["dispatch_id"],
                  "trace_id": "paused", "conclusion": "PASSED", "evidence_refs": saved.json()["evidence_ids"]}
        assert client.post(review_url, json=review).status_code == 409
        replace = dict(request, request_key="replace", recover_reviewer_dispatch_id=seat["dispatch_id"],
                       recover_reviewer_child_id=seat["child_id"], recover_reviewer_attempt_id=order["attempt_id"])
        assert client.post(url, json=replace).status_code == 409
    if system:
        assert not client.post("/api/v1/system/pause", json={"enabled": True}).json()["pause_new_execution"]
    else:
        assert client.post(f"/api/v1/projects/{pid}/resume").status_code == 200
    resumed = activation(client, pid, seat, observe=True)
    assert resumed.json() == dict(received.json(), model_step="READY")
    assert not dispatch(client, pid, tmp_path, key="after-pause").json()["dispatch"]
    if phase == "reviewer":
        fresh = client.post(url, json=replace).json()
        assert fresh["child_id"] != seat["child_id"] and fresh["review"] == seat["review"]
        assert client.post(review_url, json=review).status_code == 403
    else:
        assert claim(client, task, cap, seat["child_id"], seat["dispatch_id"]).status_code == 201


def test_pause_between_reservation_and_observation_blocks_native_start(client, tmp_path):
    pid, _, body = setup_plan(client, conditional=False)
    start(client, pid, body)
    intent = dispatch(client, pid, tmp_path).json()
    assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
    assert activation(client, pid, intent, observe=True).status_code == 409
    assert activation(client, pid, intent).status_code == 409
    assert Store().get("settings", intent["setting_id"])["status"] == "RESERVED"
    assert not Store().list("host_work_orders", "task_id", intent["task_id"])


@pytest.mark.parametrize("change", ["proof", "evidence", "original", "replacement", "receipt", "missing-stamps"])
@pytest.mark.parametrize("when", ["before-reserve", "before-start", "before-claim"])
def test_proof_is_current_through_every_step(client, tmp_path, change, when):
    pid, _, tasks, submitted, seat = prepared(client, tmp_path)
    data = review_request(seat, submitted, proof(submitted))
    receipt = review(client, seat, data)
    db = Store()
    if when != "before-reserve":
        intent = dispatch(client, pid, tmp_path, key="reserved").json()
        if when == "before-claim":
            observed(client, pid, intent)
            cap = declare(client, intent["child_id"], ("text",))
    rid = receipt["review_id"]
    if change == "proof":
        db.update("reviews", rid, {"confirmed_conditions": {}})
    if change == "evidence":
        db.update("evidence", submitted["evidence_ids"][0], {"statement": "撤回"})
    if change == "original":
        Path(db.get("artifacts", submitted["artifact_ids"][0])["storage_path"]).write_text(PENDING, encoding="utf-8")
    if change == "replacement":
        db.update("tasks", tasks[SOURCE]["task_id"], {"attempt_ids": []})
    if change == "receipt":
        db.update("host_reviews", rid, {"response": {}})
    if change == "missing-stamps":
        db.update("host_reviews", rid, {"artifact_stamps": {}})
    if when == "before-reserve":
        response = dispatch(client, pid, tmp_path, key="blocked")
        assert response.status_code == 200 and not response.json()["dispatch"]
    elif when == "before-start":
        assert activation(client, pid, intent).status_code == 409
        assert activation(client, pid, intent, observe=True).status_code == 409
    else:
        assert claim(client, intent, cap, intent["child_id"], intent["dispatch_id"]).status_code == 409
    assert not db.list("host_work_orders", "task_id", tasks[NOTICE]["task_id"])


def supplement(client, mid, source, seat, receipt, content=READY, *, key="additional"):
    original = Store().get("coordinator_messages", mid)
    note = client.post("/api/v2/coordinator/messages", json={
        "session_id": original["session_id"], "thread_id": original["thread_id"],
        "inspection_for": note_binding(source, seat, receipt),
        "content": content, "dedupe_key": key + "-" + mid})
    assert note.status_code == 503, note.text
    return {"task_id": source["task_id"], "attempt_id": seat["attempt_id"], "review_id": receipt["review_id"],
            "message_id": note.json()["detail"]["message_id"], "content": content}


def recheck(client, pid, request, key="recheck"):
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-next", json={
        "identity": ident("root"), "request_key": key, "recheck": request})


@pytest.mark.parametrize("named", [False, True])
def test_later_material_requires_a_new_worker_and_a_new_independent_proof(client, tmp_path, named):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING, named=named)
    original = review_request(seat, submitted)
    receipt = review(client, seat, original)
    db = Store()
    target = tasks[NOTICE]["task_id"]
    assert db.get("tasks", tasks[SOURCE]["task_id"])["status"] == "DONE"
    waiting = dispatch(client, pid, tmp_path, key="after-report").json()
    assert not waiting["dispatch"] and waiting["status"] == "WAITING_FOR_EVIDENCE"
    assert waiting["waiting"][0]["task_id"] == target
    missing = {"dispatch_id": "no-reservation", "child_id": "not-assigned"}
    assert activation(client, pid, missing).status_code == 404
    assert activation(client, pid, missing, observe=True).status_code == 404
    unassigned = declare(client, missing["child_id"], ("text",))
    assert claim(client, tasks[NOTICE], unassigned, missing["child_id"], missing["dispatch_id"]).status_code == 403
    assert not any(s["task_id"] == target for s in db.list("settings", "native_dispatch_project", pid))
    assert not db.list("host_work_orders", "task_id", target)
    request = supplement(client, mid, tasks[SOURCE], seat, receipt)
    assert recheck(client, pid, dict(request, content=READY[:-3])).status_code == 409
    assert recheck(client, pid, dict(request, message_id=mid)).status_code == 409
    new = recheck(client, pid, request).json()
    assert new["phase"] == "worker" and new["task_id"] == tasks[SOURCE]["task_id"]
    assert not recheck(client, pid, request).json()["dispatch"]
    assert not dispatch(client, pid, tmp_path, key="before-new-inspection").json()["dispatch"]
    assert review(client, seat, original) == receipt
    assert Store().get("tasks", new["task_id"])["status"] != "DONE"
    observed(client, pid, new)
    cap = declare(client, new["child_id"], ("text",))
    order = claim(client, new, cap, new["child_id"], new["dispatch_id"]).json()
    assert order["task_input"]["supplement"]["content"] == READY
    second = submit(client, order, READY)
    next_seat = take(client, pid, tmp_path, "verify-new", "reviewer")
    assert next_seat["review"]["supplement"]["content"] == READY
    review(client, next_seat, review_request(next_seat, second, proof(submitted)), 409)
    assert not dispatch(client, pid, tmp_path, key="before-confirmation").json()["dispatch"]
    confirmed = review_request(next_seat, second, proof(second))
    latest = review(client, next_seat, confirmed)
    assert review(client, next_seat, confirmed) == latest
    assert review(client, seat, original) == receipt
    assert recheck(client, pid, request, "stale").status_code == 409
    downstream = take(client, pid, tmp_path, "finish")
    assert downstream["task_id"] == target and downstream["task_input"]["start_conditions_met"] is True
    if named:
        assert [a["artifact_id"] for a in downstream["upstream_artifacts"]] == second["artifact_ids"][:1]
    else:
        assert downstream["upstream_artifacts"] == []
    assert "supplement" not in downstream["task_input"]
    for key in ("finish", "another"):
        assert not dispatch(client, pid, tmp_path, key=key).json()["dispatch"]
    slot, = [s for s in db.list("settings", "native_dispatch_project", pid) if s["task_id"] == target]
    assert slot["status"] == "STARTED" and len(db.list("host_work_orders", "task_id", target)) == 1
    original_file = db.get("artifacts", submitted["artifact_ids"][0])
    assert Path(original_file["storage_path"]).read_text(encoding="utf-8") == PENDING
    assert Store().get("reviews", receipt["review_id"])["conclusion"] == "PASSED"


def test_withdrawal_before_claim_retires_the_old_reservation(client, tmp_path):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path)
    receipt = review(client, seat, review_request(seat, submitted, proof(submitted)))
    old = dispatch(client, pid, tmp_path, key="previous").json()
    request = supplement(client, mid, tasks[SOURCE], seat, receipt, "撤回第四座复核信息，等待新材料。")
    assert recheck(client, pid, request).json()["task_id"] == tasks[SOURCE]["task_id"]
    assert activation(client, pid, old).status_code == 409
    assert activation(client, pid, old, observe=True).status_code == 409
    assert not Store().list("host_work_orders", "task_id", old["task_id"])


def test_reassigning_back_does_not_revive_a_dispatch(client, tmp_path):
    pid, _, tasks, submitted, seat = prepared(client, tmp_path)
    review(client, seat, review_request(seat, submitted, proof(submitted)))
    old = dispatch(client, pid, tmp_path, key="previous").json()
    node = tasks[NOTICE]["node_id"]
    for owner in ("候补", node):
        decision = client.post("/api/v1/decisions", json={"project_id": pid, "decision_type": "REASSIGN",
            "reason": "交接", "requested_action": {"node_id": node, "new_owner": owner}})
        assert decision.status_code == 201, decision.text
        url = f"/api/v1/decisions/{decision.json()['decision_id']}/approve"
        assert client.post(url, json={}).status_code == 200
    assert activation(client, pid, old, observe=True).status_code == 403
    assert dispatch(client, pid, tmp_path, key="new").status_code == 403


def test_waiting_does_not_prevent_unrelated_work(client, tmp_path):
    pid, _, body = setup_plan(client)
    body["tasks"].append({"key": "other", "title": "标签清单", "node": "b", "description": "整理标签"})
    tasks = start(client, pid, body)
    one = take(client, pid, tmp_path, "first")
    two = take(client, pid, tmp_path, "second")
    assert {one["task_id"], two["task_id"]} == {tasks[t]["task_id"] for t in (SOURCE, "标签清单")}
    check, parallel = (one, two) if one["task_id"] == tasks[SOURCE]["task_id"] else (two, one)
    saved = submit(client, check, PENDING)
    seat = take(client, pid, tmp_path, "verify-check", "reviewer")
    review(client, seat, review_request(seat, saved))
    assert dispatch(client, pid, tmp_path, key="wait").json()["status"] == "WAITING_FOR_EVIDENCE"
    other = client.post("/api/v2/host/results", json=result(parallel))
    assert other.status_code == 201
    independent = take(client, pid, tmp_path, "verify-unrelated", "reviewer")
    assert "start_conditions" not in independent["review"]
    review(client, independent, review_request(independent, other.json()))
    assert Store().get("tasks", tasks["标签清单"]["task_id"])["status"] == "DONE"
    assert not dispatch(client, pid, tmp_path, key="still-waiting").json()["dispatch"]


def note_binding(source, seat, receipt):
    return {"project_id": source["project_id"], "task_id": source["task_id"],
            "attempt_id": seat["attempt_id"], "review_id": receipt["review_id"]}


def test_same_thread_cannot_lend_material_to_another_project(client, tmp_path):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING)
    first = review(client, seat, review_request(seat, submitted))
    original = Store().get("coordinator_messages", mid)
    thread = {k: original[k] for k in ("session_id", "thread_id")}
    new = client.post("/api/v2/coordinator/messages", json={
        **thread, "content": REQUEST, "dedupe_key": "one-more-project"})
    new_id = new.json()["detail"]["message_id"]
    registered = client.post(f"/api/v2/coordinator/messages/{new_id}/respond", json={
        "session_id": thread["session_id"], "content": "再登记", "dedupe_key": "new-draft",
        "proposal": {"route": "project", "reason": "另一场活动", "payload": {"title": "第二场", "goal": "核对后起草"}}})
    other = registered.json()["effect"]["project_id"]
    body = plan(client)
    body["tasks"] = [
        {"key": "check", "node": "a", "title": SOURCE, "description": {"excerpts": [RULE]}},
        {"key": "draft", "node": "b", "title": NOTICE, "description": RULE,
         "dependencies": ["check"], "start_conditions": {"check": RULE}}]
    other_tasks = start(client, other, body)
    check = take(client, other, tmp_path, "other-worker")
    submission = submit(client, check, PENDING)
    second_seat = take(client, other, tmp_path, "other-review", "reviewer")
    second = review(client, second_seat, review_request(second_seat, submission))
    request = supplement(client, mid, tasks[SOURCE], seat, first)
    ref = note_binding(other_tasks[SOURCE], second_seat, second)
    ref.pop("project_id")
    assert recheck(client, other, {**request, **ref}, "wrong-target").status_code == 409
    assert recheck(client, pid, request).json()["task_id"] == tasks[SOURCE]["task_id"]
    assert recheck(client, other, {**request, **ref}, "used-note").status_code == 409


def test_newer_update_stops_an_unclaimed_recheck_only_for_that_source(client, tmp_path):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING)
    receipt = review(client, seat, review_request(seat, submitted))
    source = tasks[SOURCE]
    first = supplement(client, mid, source, seat, receipt)
    old = recheck(client, pid, first).json()
    observed(client, pid, old)
    cap = declare(client, old["child_id"], ("text",))
    second = supplement(client, mid, source, seat, receipt, "撤回第四座已检查的补充信息。", key="revoked")
    assert claim(client, old, cap, old["child_id"], old["dispatch_id"]).status_code == 409
    replacement = recheck(client, pid, second, "replace-note").json()
    assert replacement["dispatch"] and replacement["child_id"] != old["child_id"]
    assert not dispatch(client, pid, tmp_path, key="no-notice").json()["dispatch"]


def test_note_invalidates_a_confirmation_before_a_new_worker_is_requested(client, tmp_path):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path)
    receipt = review(client, seat, review_request(seat, submitted, proof(submitted)))
    old = dispatch(client, pid, tmp_path, key="old").json()
    supplement(client, mid, tasks[SOURCE], seat, receipt, "第四座的数据已经撤回。")
    assert activation(client, pid, old).status_code == 409
    assert activation(client, pid, old, observe=True).status_code == 409
    assert dispatch(client, pid, tmp_path, key="still-blocked").json()["status"] == "WAITING_FOR_EVIDENCE"


def test_active_recheck_cannot_confirm_an_already_replaced_note(client, tmp_path):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING)
    original = review(client, seat, review_request(seat, submitted))
    source = tasks[SOURCE]
    first = supplement(client, mid, source, seat, original)
    worker = recheck(client, pid, first).json()
    observed(client, pid, worker)
    cap = declare(client, worker["child_id"], ("text",))
    order = claim(client, worker, cap, worker["child_id"], worker["dispatch_id"]).json()
    second = submit(client, order, READY)
    verifier = take(client, pid, tmp_path, "review-interrupted", "reviewer")
    new = supplement(client, mid, source, seat, original, "撤回补充的复查记录。", key="revoked")
    review(client, verifier, review_request(verifier, second, proof(second)), 409)
    accurate = review(client, verifier, review_request(verifier, second))
    assert dispatch(client, pid, tmp_path, key="no-notice").json()["status"] == "WAITING_FOR_EVIDENCE"
    request = dict(new, attempt_id=verifier["attempt_id"], review_id=accurate["review_id"])
    assert recheck(client, pid, request, "retarget").status_code == 409
    assert Store().get("tasks", source["task_id"])["status"] == "DONE"
    request = supplement(client, mid, source, verifier, accurate, new["content"], key="for-new-report")
    assert request["message_id"] != new["message_id"]
    assert recheck(client, pid, request, "inspect-update").json()["task_id"] == source["task_id"]


def test_recheck_does_not_rewrite_an_existing_unconditional_handoff(client, tmp_path):
    from tests.v2_kernel.test_reviewed_inputs import read

    pid, mid, body = setup_plan(client)
    body["tasks"].append({"key": "archive", "node": "b", "title": "标签清单",
                          "dependencies": ["check"], "description": {"excerpts": ["摄影角"]},
                          "reviewed_inputs": {"check": "report.txt"}})
    tasks = start(client, pid, body)
    source = take(client, pid, tmp_path, "first")
    submitted = submit(client, source, PENDING)
    seat = take(client, pid, tmp_path, "review-1", "reviewer")
    receipt = review(client, seat, review_request(seat, submitted))
    archive = take(client, pid, tmp_path, "ordinary")
    assert archive["task_id"] == tasks["标签清单"]["task_id"]
    request = supplement(client, mid, tasks[SOURCE], seat, receipt)
    assert recheck(client, pid, request).json()["task_id"] == tasks[SOURCE]["task_id"]
    assert read(client, archive, submitted["artifact_ids"][0]).json()["content"] == PENDING
    saved = client.post("/api/v2/host/results", json=result(archive))
    assert saved.status_code == 201, saved.text
    verifier = take(client, pid, tmp_path, "check-archive", "reviewer")
    assert verifier["review"]["inputs"][0]["content"] == PENDING
    review(client, verifier, review_request(verifier, saved.json()))
    assert not dispatch(client, pid, tmp_path, key="no-new-record").json()["dispatch"]


def test_a_formal_successor_invalidates_the_condition_proof(client, tmp_path):
    pid, _, body = setup_plan(client, named=False)
    body["tasks"][1]["dependencies"].append("upgrade")
    body["tasks"].append({"key": "upgrade", "node": "a", "title": "修订",
                          "description": "用更新的事实修订", "dependencies": ["check"]})
    tasks = start(client, pid, body)
    source = take(client, pid, tmp_path, "initial")
    submitted = submit(client, source, READY)
    seat = take(client, pid, tmp_path, "initial-review", "reviewer")
    review(client, seat, review_request(seat, submitted, proof(submitted)))
    revise = take(client, pid, tmp_path, "revise")
    assert revise["task_id"] == tasks["修订"]["task_id"]
    data = result(revise)
    data["artifacts"] = [{"name": "report.txt", "content": PENDING, "supersedes": submitted["artifact_ids"][0]}]
    data["evidence"] = [{"artifact_index": 0, "statement": "更正了第四座的核验记录"}]
    second = client.post("/api/v2/host/results", json=data)
    assert second.status_code == 201, second.text
    verifier = take(client, pid, tmp_path, "revised-review", "reviewer")
    review(client, verifier, review_request(verifier, second.json()))
    assert dispatch(client, pid, tmp_path, key="cannot-use-old").json()["status"] == "WAITING_FOR_EVIDENCE"


def test_definite_preflight_stop_allows_one_fresh_attempt_after_resume(client, tmp_path):
    pid, _, body = setup_plan(client)
    start(client, pid, body)
    old = dispatch(client, pid, tmp_path, key="before-pause").json()
    assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
    assert activation(client, pid, old).status_code == 409
    assert client.post(f"/api/v1/projects/{pid}/resume").status_code == 200
    fresh = dispatch(client, pid, tmp_path, key="after-resume").json()
    assert fresh["dispatch"] and fresh["task_id"] == old["task_id"] and fresh["child_id"] != old["child_id"]
    assert activation(client, pid, old, observe=True).status_code == 409
    assert not dispatch(client, pid, tmp_path, key="duplicate").json()["dispatch"]


def test_chatter_may_not_reopen_a_check_or_replace_its_scoped_note(client, tmp_path):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING)
    receipt = review(client, seat, review_request(seat, submitted))
    source = tasks[SOURCE]
    scoped = supplement(client, mid, source, seat, receipt)
    origin = Store().get("coordinator_messages", mid)
    outgoing = {k: origin[k] for k in ("session_id", "thread_id")}
    notice = client.post("/api/v2/coordinator/messages", json={
        **outgoing, "dedupe_key": "unscoped", "content": "另外请保留原件。"})
    other = dict(scoped, content="另外请保留原件。", message_id=notice.json()["detail"]["message_id"])
    assert recheck(client, pid, other, "not-a-correction").status_code == 409
    response = client.post(f"/api/v2/coordinator/messages/{scoped['message_id']}/respond", json={
        "session_id": origin["session_id"], "content": "登记", "dedupe_key": "unrelated",
        "proposal": {"route": "project", "reason": "误操作", "payload": {"title": "新项目", "goal": "代为决策"}}})
    assert response.status_code == 409
    assert recheck(client, pid, scoped).json()["dispatch"]


@pytest.mark.parametrize("bad", ["project_id", "task_id", "attempt_id", "review_id", "thread", "blank"])
def test_wrong_note_ref_cannot_invalidate_an_approved_check(client, tmp_path, bad):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path)
    receipt = review(client, seat, review_request(seat, submitted, proof(submitted)))
    origin = Store().get("coordinator_messages", mid)
    outgoing = {k: origin[k] for k in ("session_id", "thread_id")}
    ref = note_binding(tasks[SOURCE], seat, receipt)
    if bad == "thread":
        other = client.post("/api/v2/coordinator/threads", json={"session_id": origin["session_id"]})
        outgoing["thread_id"] = other.json()["thread_id"]
    elif bad in ref:
        ref[bad] = "not-the-current-reference"
    rejected = client.post("/api/v2/coordinator/messages", json={
        **outgoing, "dedupe_key": "mismatched", "content": " " if bad == "blank" else PENDING,
        "inspection_for": ref})
    assert rejected.status_code in (404, 409, 422)
    assert not Store().list("coordinator_messages", "dedupe_key", "message:mismatched")
    assert dispatch(client, pid, tmp_path).json()["task_id"] == tasks[NOTICE]["task_id"]


def test_an_already_authorized_start_is_never_retried_on_uncertain_observation(client, tmp_path):
    pid, _, body = setup_plan(client)
    start(client, pid, body)
    old = dispatch(client, pid, tmp_path, key="uncertain").json()
    assert activation(client, pid, old).status_code == 200
    assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
    assert activation(client, pid, old).status_code == 409
    assert client.post(f"/api/v1/projects/{pid}/resume").status_code == 200
    assert not dispatch(client, pid, tmp_path, key="uncertain-retry").json()["dispatch"]
    assert activation(client, pid, old, observe=True).status_code == 200


def test_definite_stop_and_resume_preserve_the_exact_new_material(client, tmp_path):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING)
    receipt = review(client, seat, review_request(seat, submitted))
    note = supplement(client, mid, tasks[SOURCE], seat, receipt)
    old = recheck(client, pid, note).json()
    assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
    assert activation(client, pid, old).status_code == 409
    assert client.post(f"/api/v1/projects/{pid}/resume").status_code == 200
    retry = dispatch(client, pid, tmp_path, key="after-pause").json()
    assert retry["child_id"] != old["child_id"] and retry["recheck"] == old["recheck"]
    assert activation(client, pid, retry).status_code == 200
    observed(client, pid, retry)
    cap = declare(client, retry["child_id"], ("text",))
    order = claim(client, retry, cap, retry["child_id"], retry["dispatch_id"]).json()
    assert order["task_input"]["supplement"] == {"message_id": note["message_id"], "content": READY}


def retry_after_failure(client, pid, order, key):
    return client.post(f"/api/v2/host/projects/{pid}/dispatch-next", json={
        "identity": ident("root"), "request_key": key, "retry_task_id": order["task_id"],
        "retry_attempt_id": order["attempt_id"]})


def report_block(client, order):
    response = client.post("/api/v2/host/results", json={
        **result(order), "status": "BLOCKED", "artifacts": [], "evidence": []})
    assert response.status_code == 201, response.text
    assert Store().get("tasks", order["task_id"])["status"] == "UNVERIFIED"


@pytest.mark.parametrize("at", ["while-working", "before-retry", "after-reserving-retry"])
def test_withdrawal_is_respected_at_every_new_worker_start(client, tmp_path, at):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path)
    receipt = review(client, seat, review_request(seat, submitted, proof(submitted)))
    first = take(client, pid, tmp_path, "first-notice")
    if at != "while-working":
        report_block(client, first)
    if at == "after-reserving-retry":
        old = retry_after_failure(client, pid, first, "before-retraction").json()
        assert old["dispatch"]
    update = supplement(client, mid, tasks[SOURCE], seat, receipt, "撤回原核对结果，请重新核对。")
    if at == "while-working":
        report_block(client, first)
    if at == "after-reserving-retry":
        assert activation(client, pid, old).status_code == 409
    retry = retry_after_failure(client, pid, first, "after-retraction").json()
    assert not retry["dispatch"] and retry["status"] == "WAITING_FOR_EVIDENCE"
    assert retry["waiting"][0]["source_task_id"] == tasks[SOURCE]["task_id"]
    assert recheck(client, pid, update).json()["task_id"] == tasks[SOURCE]["task_id"]


@pytest.mark.parametrize("ended", ["BLOCKED", "CHANGES_REQUESTED"])
def test_updated_note_after_inconclusive_inspection_can_be_used_once(client, tmp_path, ended):
    pid, mid, tasks, submitted, seat = prepared(client, tmp_path, PENDING)
    receipt = review(client, seat, review_request(seat, submitted))
    original = supplement(client, mid, tasks[SOURCE], seat, receipt)
    old = recheck(client, pid, original).json()
    observed(client, pid, old)
    cap = declare(client, old["child_id"], ("text",))
    order = claim(client, old, cap, old["child_id"], old["dispatch_id"]).json()
    latest = supplement(client, mid, tasks[SOURCE], seat, receipt, "第四座复测记录已补，请按这份核对。", key="latest")
    if ended == "BLOCKED":
        report_block(client, order)
    else:
        updated = submit(client, order, READY)
        verifier = take(client, pid, tmp_path, "check-again", "reviewer")
        review(client, verifier, dict(review_request(verifier, updated), conclusion=ended))
    old_retry = retry_after_failure(client, pid, order, "stale-material")
    assert old_retry.status_code == 409 or not old_retry.json()["dispatch"]
    new = recheck(client, pid, latest, "updated-inspection")
    assert new.status_code == 200 and new.json()["dispatch"], new.text
    fresh = new.json()
    assert fresh["attempt_id"] == order["attempt_id"] and fresh["child_id"] != old["child_id"]
    preflight = activation(client, pid, fresh)
    assert preflight.status_code == 200 and preflight.json()["attempt_id"] == order["attempt_id"]
    assert fresh["recheck"]["attempt_id"] == seat["attempt_id"] != order["attempt_id"]
    observed(client, pid, fresh)
    cap = declare(client, fresh["child_id"], ("text",))
    retry = claim(client, fresh, cap, fresh["child_id"], fresh["dispatch_id"]).json()
    assert retry["task_input"]["supplement"] == {k: latest[k] for k in ("message_id", "content")}
    new_report = submit(client, retry, READY)
    new_review = take(client, pid, tmp_path, "new-approval", "reviewer")
    review(client, new_review, review_request(new_review, new_report, proof(new_report)))
    notice = take(client, pid, tmp_path, "only-then")
    assert notice["task_id"] == tasks[NOTICE]["task_id"]


def test_the_claimed_author_can_submit_a_successor_for_independent_review(client, tmp_path):
    from tests.v2_kernel.test_reviewed_inputs import read

    pid, _, tasks, submitted, seat = prepared(client, tmp_path)
    review(client, seat, review_request(seat, submitted, proof(submitted)))
    author = take(client, pid, tmp_path, "author")
    source_id = submitted["artifact_ids"][0]
    assert read(client, author, source_id).json()["content"] == READY
    response = client.post("/api/v2/host/results", json={**result(author),
        "artifacts": [{"name": "report.txt", "content": READY + "已整理为开放说明。", "supersedes": source_id}]})
    assert response.status_code == 201, response.text
    verifier = take(client, pid, tmp_path, "proofread", "reviewer")
    assert verifier["task_id"] == tasks[NOTICE]["task_id"]
    assert verifier["review"]["inputs"][0]["artifact_id"] == source_id
    review(client, verifier, review_request(verifier, response.json()))
    assert Store().get("projects", pid)["status"] == "COMPLETED"


def test_a_paused_retry_cannot_preempt_the_review_it_now_depends_on(client, tmp_path):
    pid, mid, body = setup_plan(client)
    body["tasks"].append({"key": "archive", "node": "b", "title": "标签清单",
                          "dependencies": ["check"], "description": "整理摄影角的标签清单"})
    tasks = start(client, pid, body)
    first = take(client, pid, tmp_path, "source")
    saved = submit(client, first, PENDING)
    seat = take(client, pid, tmp_path, "first-review", "reviewer")
    receipt = review(client, seat, review_request(seat, saved))
    archive = take(client, pid, tmp_path, "ordinary")
    assert archive["task_id"] == tasks["标签清单"]["task_id"]
    report_block(client, archive)
    paused = retry_after_failure(client, pid, archive, "initial-retry").json()
    assert paused["dispatch"]
    assert client.post(f"/api/v1/projects/{pid}/pause").status_code == 200
    assert activation(client, pid, paused).status_code == 409
    assert client.post(f"/api/v1/projects/{pid}/resume").status_code == 200

    note = supplement(client, mid, tasks[SOURCE], seat, receipt)
    newer = recheck(client, pid, note).json()
    assert newer["dispatch"] and newer["task_id"] == tasks[SOURCE]["task_id"]
    observed(client, pid, newer)
    cap = declare(client, newer["child_id"], ("text",))
    order = claim(client, newer, cap, newer["child_id"], newer["dispatch_id"]).json()
    revised = submit(client, order, READY)
    check = dispatch(client, pid, tmp_path, key="approve-revision")
    assert check.status_code == 200, check.text
    verifier = check.json()
    assert verifier["phase"] == "reviewer" and verifier["task_id"] == newer["task_id"]
    observed(client, pid, verifier)
    declare(client, verifier["child_id"], ("text",))
    review(client, verifier, review_request(verifier, revised, proof(revised)))

    retry = dispatch(client, pid, tmp_path, key="resume-ordinary").json()
    assert retry["task_id"] == archive["task_id"] and retry["attempt_id"] == archive["attempt_id"]
    assert retry["child_id"] != paused["child_id"] and activation(client, pid, retry).status_code == 200
    assert activation(client, pid, paused, observe=True).status_code == 409
    next_work = dispatch(client, pid, tmp_path, key="never-another-retry").json()
    assert not next_work["dispatch"] or next_work["task_id"] != archive["task_id"]


def test_a_business_condition_without_a_named_handoff_does_not_deliver_extra_files(client, tmp_path):
    from tests.v2_kernel.test_reviewed_inputs import read

    pid, _, tasks, submitted, seat = prepared(client, tmp_path, named=False)
    review(client, seat, review_request(seat, submitted, proof(submitted)))
    first = take(client, pid, tmp_path, "check-only")
    assert first["task_id"] == tasks[NOTICE]["task_id"] and first["upstream_artifacts"] == []
    for item in submitted["artifact_ids"]:
        assert read(client, first, item).status_code == 403
    assert first["task_input"]["start_conditions_met"] is True
    assert not any(value in json.dumps(first, ensure_ascii=False)
                   for value in (READY, PRIVATE, "other.txt", "report.txt", *submitted["artifact_ids"]))
    final = client.post("/api/v2/host/results", json=result(first))
    assert final.status_code == 201, final.text
    checker = take(client, pid, tmp_path, "only-review", "reviewer")
    assert not checker["review"].get("inputs")
    assert not any(value in json.dumps(checker["review"], ensure_ascii=False) for value in (READY, PRIVATE))
    review(client, checker, review_request(checker, final.json()))


def test_condition_only_accepts_no_attachments_from_an_ordinary_peer(client, tmp_path):
    from tests.v2_kernel.test_reviewed_inputs import read

    pid, _, body = setup_plan(client, named=False)
    body["tasks"].append({"key": "file", "title": "标签清单", "node": "b",
                          "description": "整理内部清单。", "dependencies": ["check"]})
    tasks = start(client, pid, body)
    saved = submit(client, take(client, pid, tmp_path, "produce"), READY)
    seat = take(client, pid, tmp_path, "inspect", "reviewer")
    review(client, seat, review_request(seat, saved, proof(saved)))
    orders = [take(client, pid, tmp_path, f"write-{i}") for i in range(2)]
    target, = [o for o in orders if o["task_id"] == tasks[NOTICE]["task_id"]]
    peer, = [o for o in orders if o["task_id"] != target["task_id"]]
    assert "start_conditions_met" not in peer["task_input"]
    private = saved["artifact_ids"][1]
    assert read(client, peer, private).json()["content"] == PRIVATE
    lease = {k: peer[k] for k in ("identity", "lease_id", "fencing_token")}
    message = {"recipient_task_id": target["task_id"], "client_message_id": "forward",
               "content": "请确认。", "topic": "核对", **lease}
    send = f"/api/v2/host/attempts/{peer['attempt_id']}/send"
    assert client.post(send, json={**message, "artifact_id": private}).status_code == 403
    assert not Store().list("collaboration_messages", "project_id", pid)
    plain = client.post(send, json=message)
    assert plain.status_code == 200
    # A pre-existing attachment also cannot grant access to a later restricted recipient.
    db = Store()
    with db.transaction():
        ref, = [x for x in peer["upstream_artifacts"] if x["artifact_id"] == private]
        db.update("collaboration_messages", plain.json()["message_id"], {"attachment": ref})
    assert read(client, target, private).status_code == 403


def test_conditional_work_with_two_dependencies_receives_only_the_named_file(client, tmp_path):
    from tests.v2_kernel.test_reviewed_inputs import read

    pid, _, body = setup_plan(client, handoff="请把《标签清单》的 labels.txt 交给撰稿组。")
    notice = body["tasks"][1]
    notice["dependencies"].append("labels")
    notice["reviewed_inputs"] = {"labels": "labels.txt"}
    body["tasks"].append({"key": "labels", "title": "标签清单", "node": "a", "description": "准备标签。"})
    tasks = start(client, pid, body)
    orders = [take(client, pid, tmp_path, f"prepare-{i}") for i in range(2)]
    first, = [o for o in orders if o["task_id"] == tasks[SOURCE]["task_id"]]
    labels, = [o for o in orders if o["task_id"] != first["task_id"]]
    saved = submit(client, first, READY)
    seat = take(client, pid, tmp_path, "check", "reviewer")
    review(client, seat, review_request(seat, saved, proof(saved)))
    data = result(labels)
    data["artifacts"] = [{"name": "labels.txt", "content": "开放时间"}]
    data["evidence"] = [{"artifact_index": 0, "statement": "标签清单"}]
    response = client.post("/api/v2/host/results", json=data)
    assert response.status_code == 201, response.text
    verifier = take(client, pid, tmp_path, "proof", "reviewer")
    review(client, verifier, review_request(verifier, response.json()))
    writer = take(client, pid, tmp_path, "only-labels")
    assert writer["task_input"]["start_conditions_met"] is True
    assert [item["name"] for item in writer["upstream_artifacts"]] == ["labels.txt"]
    for item in saved["artifact_ids"]:
        assert read(client, writer, item).status_code == 403
    assert read(client, writer, response.json()["artifact_ids"][0]).json()["content"] == "开放时间"
    web = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "labels.txt" in web and "只交接点名的原件" in web
    assert "<strong>notice · 开放说明</strong>" in web and "<strong>labels · 开放说明</strong>" not in web


def test_a_status_only_handoff_can_quote_the_user_without_requesting_files(client):
    pid, _, body = setup_plan(client, named=False)
    body["tasks"][1]["description"] = {"excerpts": [RULE]}
    start(client, pid, body)
    report = client.get(f"/api/v2/host/projects/{pid}/kickoff-report").text
    assert "只通知开工条件已满足" in report and "不交接原件" in report
