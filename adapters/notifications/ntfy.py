import json
import os
from urllib.parse import quote
from urllib.request import Request, urlopen


def publish(title, message):
    topic = os.environ.get("CEO_AGENT_NTFY_TOPIC", "").strip()
    if not topic:
        return {"status": "disabled"}
    request = Request(
        "https://ntfy.sh/" + quote(topic, safe=""),
        data=message.encode("utf-8"),
        headers={
            "Content-Type": "text/plain; charset=utf-8",
            "Title": title,
            "Priority": "3",
        },
    )
    try:
        with urlopen(request, timeout=5) as response:
            receipt = json.loads(response.read())
            if (
                response.status == 200
                and isinstance(receipt, dict)
                and receipt.get("event") == "message"
                and receipt.get("message") == message
            ):
                return {"status": "sent", "id": receipt.get("id")}
    except (OSError, ValueError) as error:
        return {"status": "failed", "error": type(error).__name__}
    return {"status": "failed", "error": "invalid_receipt"}


def task_done(task):
    return publish(
        "CEO Agent task completed",
        f"任务 {task['task_id'][:8]} 已完成独立评审；未附业务内容。",
    )


def attempt_failed(task):
    return publish(
        "CEO Agent task failed",
        f"任务 {task['task_id'][:8]} 执行失败，请打开本地控制台查看；未附错误详情。",
    )


def morning_briefing(project_id, tasks):
    done = sum(task["status"] == "DONE" for task in tasks)
    active = sum(task["status"] in ("READY", "IN_PROGRESS", "BLOCKED") for task in tasks)
    unverified = sum(task["status"] == "UNVERIFIED" for task in tasks)
    return publish(
        "CEO Agent morning briefing",
        f"CEO Agent 晨报｜项目 {project_id[:8]}｜共 {len(tasks)} 项："
        f"{done} done，{active} active，{unverified} unverified。",
    )
