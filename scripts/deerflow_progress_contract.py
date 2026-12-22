"""Public brief contract for one scoped, metered project Run."""
import csv
import io
import json
import re

NAMES = ["brief.md", "progress.csv"]
LIMITS = {"brief.md": 8192, "progress.csv": 4096}
FACTS = [
    ("前端测试", "已通过", "最新前端测试通过33项。"),
    ("跨区传输", "已验证", "跨区传输已验证269字节的合成对象。"),
    ("云业务快照", "待处理", "真实云业务快照尚待机主公钥。"),
    ("手机验收", "部分完成", "手机已确认收到通知，业务页尚未真机验收。"),
    ("关机调度", "待确定", "关机窗口尚未确定。"),
]
TASK = (
    "请用简洁中文编写项目进度简报。用 write_approved_file(name,content) 分别生成 brief.md 和 progress.csv，"
    "文件只传短文件名。两文件写好后用 present_files 一次展示两个短文件名，然后结束。"
    "简报用 Markdown 标题，面向项目负责人，表达验收进度，逐字保留以下每一行的事实句，"
    "并注明“未经人工抽验”。不得补充未给出的数据、日期、费用或时长。"
    "CSV 须使用 UTF-8，首行是“事项,状态,事实”，照录以下五行，无代码围栏、无额外列。\n"
    + "\n".join(",".join(row) for row in FACTS)
)
PREFIX = "/mnt/user-data/outputs/"


def validate_outputs(brief, table):
    if not brief.lstrip().startswith("#") or "未经人工抽验" not in brief or not all(row[2] in brief for row in FACTS):
        raise ValueError("Brief omitted an approved fact or the human-review qualification")
    if not set(re.findall(r"\d+", brief)).issubset({"33", "269", "1", "2", "3", "4", "5"}):
        raise ValueError("Brief contains an unsupported number")
    if list(csv.reader(io.StringIO(table.lstrip("\ufeff")), strict=True)) != [["事项", "状态", "事实"], *map(list, FACTS)]:
        raise ValueError("CSV differs from the approved facts")


def short_names(paths):
    if not isinstance(paths, list) or not 1 <= len(paths) <= len(NAMES):
        raise ValueError("Invalid file selection")
    names = [p.removeprefix(PREFIX) if isinstance(p, str) else None for p in paths]
    if len(set(names)) != len(names) or any(n not in NAMES for n in names):
        raise ValueError("Unexpected file selection")
    return names


def schemas():
    arguments = {"write_approved_file": {"name": {"type": "string", "enum": NAMES}, "content": {"type": "string"}},
                 "present_files": {"filepaths": {"type": "array", "items": {"type": "string", "enum": NAMES}}}}
    return [{"type": "function", "function": {"name": name, "description": description,
             "parameters": {"type": "object", "properties": arguments[name], "required": list(arguments[name]),
                            "additionalProperties": False}}} for name, description in (
               ("write_approved_file", "Write UTF-8 content to one approved file."),
               ("present_files", "Present the approved file names after both files have been written."))]


def project_payload(payload, expected_wire):
    """Rebuild from approved public content and model-owned tool calls; upstream metadata stays local."""
    if {t["function"]["name"] for t in payload.get("tools", [])} != {"write_approved_file", "present_files"}:
        raise ValueError("Unexpected bound tools for this report")
    messages = [{"role": "system", "content": "按用户提供的事实和文件合同完成中文简报，并调用已批准的工具。"}]
    seen = {}
    user_seen = False
    for m in payload["messages"]:
        role = m["role"]
        if role in ("system", "developer"):
            continue
        if role == "user":
            if user_seen or m["content"] != expected_wire or not expected_wire.startswith(TASK + "\nCreate and present"):
                raise ValueError("The local work order differs from the approved report")
            messages.append({"role": "user", "content": TASK})
            user_seen = True
        elif user_seen and role == "assistant":
            calls = []
            for c in m.get("tool_calls", []):
                name = c["function"]["name"]
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", c["id"]) or c["id"] in seen:
                    raise ValueError("Unexpected model tool call identity")
                args = json.loads(c["function"]["arguments"])
                if name == "present_files" and set(args) == {"filepaths"}:
                    args = {"filepaths": short_names(args["filepaths"])}
                elif not (name == "write_approved_file" and set(args) == {"name", "content"}
                          and args["name"] in NAMES and isinstance(args["content"], str)):
                    raise ValueError("Unexpected tool arguments")
                seen[c["id"]] = name
                calls.append({"id": c["id"], "type": "function", "function": {"name": name,
                              "arguments": json.dumps(args, ensure_ascii=False)}})
            messages.append({"role": "assistant", "content": "", **({"tool_calls": calls} if calls else {})})
        elif user_seen and role == "tool" and m.get("tool_call_id") in seen:
            failed = str(m.get("content", "")).lstrip().lower().startswith(("error", "failed", "denied"))
            messages.append({"role": "tool", "tool_call_id": m["tool_call_id"],
                             "content": "工具报告失败，请检查授权文件名和参数。" if failed else "工具已返回。"})
        else:
            raise ValueError("Unexpected conversation input for the approved report")
    if not user_seen:
        raise ValueError("Expected the approved user work order")
    return {"model": "deepseek-v4-pro", "messages": messages, "tools": schemas(), "max_tokens": payload["max_tokens"],
            "stream": False, "extra_body": {"thinking": {"type": "disabled"}}}
