"""A mixed audience text assignment may be composed of exact user excerpts."""
import json

import pytest

from services.control_plane.store import Store
from tests.v2_kernel.test_host import client, result
from tests.v2_kernel.test_host_native_dispatch import claim, declare, dispatch, observed


SHARED = "周日14:00，从图书馆东门出发。"
DESK = "值班人员还需确认雨具箱<N7>的位置，尚未核对。"
REQUEST = f"请分别写出发提醒和值班卡。{SHARED}{DESK}请分开交回两份原件。"


def register(client, source=REQUEST, suffix="one", *, harness="dsh"):
    prefix = "/api/v2/coordinator"
    session = client.post(prefix + "/sessions", json={"harness": harness, "provider_session_id": "book-" + suffix})
    sid = session.json()["session_id"]
    thread = client.post(prefix + "/threads", json={"session_id": sid}).json()
    message = client.post(prefix + "/messages", json={"session_id": sid, "thread_id": thread["thread_id"],
        "content": source, "dedupe_key": "material-" + suffix})
    assert message.status_code == 503
    mid = message.json()["detail"]["message_id"]
    body = {"session_id": sid, "content": "登记分工", "dedupe_key": "reply-" + suffix,
            "proposal": {"route": "project", "reason": "two notes",
                         "payload": {"title": "参观", "goal": "分别提交两份原件", "constraints": ["只在聊天中交回正文"]}}}
    saved = client.post(f"{prefix}/messages/{mid}/respond", json=body)
    assert saved.status_code == 200, saved.text
    return saved.json()["effect"]["project_id"], mid


def plan(client):
    root = {"key": "lead", "profile": "router", "title": "协调", "mission": "协调",
            "reason": "分工", "permissions": ["text", "review"]}
    writer = {**root, "parent": "lead", "title": "起草", "profile": "workflow_worker",
              "mission": "根据单独列出的材料起草", "permissions": ["text"]}
    return {"root_capability_id": declare(client, "root", ("text",)),
            "nodes": [root, {**writer, "key": "a"}, {**writer, "key": "b"},
                      {**root, "parent": "lead", "profile": "independent_reviewer", "key": "check"}],
            "tasks": [{"key": "public", "node": "a", "title": "出发提醒", "description": {"excerpts": [SHARED]}},
                      {"key": "desk", "node": "b", "title": "值班卡", "description": {"excerpts": [SHARED, DESK]}}]}


def test_excerpts_count_overlapping_title_and_passages_once(client):
    title = "五月科学节观众出发提醒"
    first = f"{title}需要写清集合与出发时间。"
    public = first + SHARED
    pid, _ = register(client, public + "内部另核。")
    proposal = plan(client)
    proposal["tasks"] = [{**proposal["tasks"][0], "title": title,
                          "description": {"excerpts": [public, SHARED]}}]
    saved = client.post(f"/api/v2/host/projects/{pid}/plan", json=proposal)
    assert saved.status_code == 201, saved.text
    description = saved.json()["tasks"][0]["description"]
    assert public in description and "内部另核" not in description


def test_excerpts_reject_whole_message_even_with_a_repeated_tail(client):
    first = "Departure notice: gather at the east gate. STAFF: check the spare key. "
    repeated = "gather at the east gate."
    pid, _ = register(client, first + repeated)
    proposal = plan(client)
    proposal["tasks"] = [{**proposal["tasks"][0], "title": "Departure notice",
                          "description": {"excerpts": [first, repeated]}}]
    rejected = client.post(f"/api/v2/host/projects/{pid}/plan", json=proposal)
    assert rejected.status_code == 422 and "spare key" not in rejected.text
    assert Store().get("projects", pid)["status"] == "DRAFT" and not Store().list("tasks")


def test_excerpts_combine_only_actual_overlaps_without_copying_gaps(client):
    title = "行前说明"
    first = "来访说明：请到圆桌旁报到，然后取卡。"
    second = "午餐自理。"
    pid, _ = register(client, title + "。" + first + "值班员另核材料。" + second)
    proposal = plan(client)
    proposal["tasks"] = [{**proposal["tasks"][0], "title": title, "description": {
        "excerpts": [second, first[:11], first[4:13], first[5:], first[4:10]]}}]
    saved = client.post(f"/api/v2/host/projects/{pid}/plan", json=proposal)
    assert saved.status_code == 201, saved.text
    description = saved.json()["tasks"][0]["description"]
    assert first in description and second in description
    assert description.count("圆桌") == 1 and "值班员" not in description


def test_excerpts_reach_the_correct_writer_and_reviewer(client, tmp_path):
    pid, mid = register(client)
    route = f"/api/v2/host/projects/{pid}"
    proposal = plan(client)
    saved = client.post(route + "/plan", json=proposal)
    assert saved.status_code == 201, saved.text
    tasks = {t["task_id"]: t for t in saved.json()["tasks"]}
    report = client.get(route + "/kickoff-report").text
    assert "雨具箱&lt;N7&gt;" in report and "<N7>" not in report and mid not in report
    assert "雨具箱" not in report.split(" · 出发提醒</strong>")[1].split("</article>")[0]
    for index in range(4):
        command = dispatch(client, pid, tmp_path, key=f"claim-{index}").json()
        task = tasks[command["task_id"]]
        desk = task["title"] == "值班卡"
        assert command["description"] == task["description"] and SHARED in task["description"]
        assert (DESK in command["description"]) is desk and "仅根据" in command["description"]
        observed(client, pid, command)
        cap = declare(client, command["child_id"], ("text",))
        if command["phase"] == "worker":
            receipt = claim(client, task, cap, command["child_id"], command["dispatch_id"]).json()
            assert receipt["task_input"]["description"] == command["description"]
            assert receipt["task_input"]["constraints"] == ["只在聊天中交回正文"]
            data = {**result(receipt), "idempotency_key": task["title"]}
            data["artifacts"][0]["content"] = task["description"]
            assert client.post("/api/v2/host/results", json=data).status_code == 201
        else:
            assert command["phase"] == "reviewer"
            receipt = command["review"]
            assert receipt["artifacts"][0]["content"] == command["description"]
        text = json.dumps([command, receipt], ensure_ascii=False)
        assert mid not in text and REQUEST not in text and ("雨具箱" in text) is desk


@pytest.mark.parametrize("fault", ["modified", "title", "whole", "empty", "cross", "not_user",
                                   "wrong_owner", "unbound", "upstream", "files", "other_project",
                                   "whole_title", "altered_message", "repeated", "split_whole"])
def test_bad_excerpts_never_activate_or_echo_the_source(client, fault):
    pid, mid = register(client)
    db = Store()
    proposal = plan(client)
    task = proposal["tasks"][0]
    if fault == "modified":
        task["description"] = {"excerpts": [SHARED, "原文没有这句话"]}
    elif fault == "title":
        task["title"] = "额外要求"
    elif fault == "whole_title":
        task["title"] = REQUEST
    elif fault == "altered_message":
        db.update("coordinator_messages", mid, {"content": REQUEST + "追加内容"})
    elif fault == "repeated":
        task["description"] = {"excerpts": [SHARED, SHARED]}
    elif fault == "split_whole":
        task["description"] = {"excerpts": [REQUEST[:10], REQUEST[10:]]}
    elif fault == "whole":
        task["description"] = {"excerpts": [REQUEST]}
    elif fault == "empty":
        task["description"] = {"excerpts": ["  "]}
    elif fault == "unbound":
        del proposal["root_capability_id"]
    elif fault == "upstream":
        task["dependencies"] = ["desk"]
    elif fault == "files":
        task["charter"] = {"read": ["private.md"], "tools": ["text"]}
    elif fault == "not_user":
        db.update("coordinator_messages", mid, {"role": "assistant"})
    elif fault == "wrong_owner":
        db.update("coordinator_messages", mid, {"owner_id": "stranger"})
    elif fault == "other_project":
        response = db.get("coordinator_messages", mid)["response"]
        response["effect"]["project_id"] = "other"
        db.update("coordinator_messages", mid, {"response": response})
    else:
        _, other = register(client, REQUEST, "two")
        db.update("projects", pid, {"metadata": {"coordinator_command": "coordinator:" + other}})
    route = f"/api/v2/host/projects/{pid}"
    rejected = client.post(route + "/plan", json=proposal)
    assert rejected.status_code == 422
    assert "excerpt" in rejected.json()["detail"] and "雨具箱" not in rejected.text and mid not in rejected.text
    assert db.get("projects", pid)["status"] == "DRAFT"
    assert not db.list("tasks") and not db.list("responsibility_nodes")
    assert client.get(route + "/kickoff-report").status_code == 404
