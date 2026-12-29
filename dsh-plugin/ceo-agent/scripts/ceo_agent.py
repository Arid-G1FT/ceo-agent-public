import argparse
import http.client
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from uuid import UUID
import webbrowser
import uuid
from datetime import datetime, timezone
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SECRET = re.compile(r"(?i)(bearer\s+\S+|(?:api[_-]?key|token|password|secret)\s*[:=]\s*\S+)")


def project_home():
    configured = os.environ.get("CEO_AGENT_HOME")
    if not configured:
        configured = PLUGIN_ROOT / json.loads((PLUGIN_ROOT / "project.json").read_text(encoding="utf-8"))["root"]
    root = Path(configured).resolve()
    if not (root / "package.json").is_file() or not (root / "services" / "control_plane" / "main.py").is_file():
        raise ValueError("CEO_AGENT_HOME must point to the ceo-agent-v1 project root")
    return root


def api_base(value=None):
    base = (value or os.environ.get("CEO_AGENT_BASE_URL") or "http://127.0.0.1:8000").rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("CEO Agent API must use a local loopback HTTP address")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("CEO Agent API URL must not contain credentials, query or fragment")
    return base


def saved_message(detail, thread_id):
    # A native host still owes a reply. Only acknowledge a receipt for this send.
    if not isinstance(thread_id, str) or not thread_id:
        return None
    try:
        envelope = json.loads(detail.decode("utf-8"))
        receipt = envelope.get("detail") if isinstance(envelope, dict) else None
        if not isinstance(receipt, dict) or receipt.get("status") != "UNCONFIGURED" or receipt.get("thread_id") != thread_id:
            return None
        mid = receipt.get("message_id")
        if not isinstance(mid, str) or str(UUID(mid)) != mid:
            return None
    except ValueError:
        return None
    return {"status": "SAVED_AWAITING_REPLY", "api_status": "UNCONFIGURED", "message_id": mid, "thread_id": thread_id}


def plan_rejection(raw):
    # Validation details can contain the full submitted value, even for one invalid field.
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, list):
        for item in detail:
            loc = item.get("loc") if isinstance(item, dict) else None
            if not (isinstance(loc, list) and len(loc) == 4 and loc[:2] == ["body", "nodes"]
                    and type(loc[2]) is int and loc[2] >= 0 and isinstance(loc[3], str)):
                continue
            if item.get("type") == "list_type" and loc[3] == "permissions":
                return "节点 permissions 应为字符串数组。工具与读写范围写在任务 charter 里。"
            if item.get("type") == "extra_forbidden":
                return ("节点有额外字段。请核对 key、parent、title、profile、mission、reason、permissions、"
                        "non_goals、acceptance 和 budget。不得为了通过检查删去用户要求。")
    if isinstance(detail, str):
        hints = {
            "secret-like content rejected; content not retained":
                "检测到疑似凭据，请先移除后再核对。本次计划未保存。",
            "start condition needs a complete original statement and direct dependency":
                "请选择用户原话中完整且唯一的开工条件，指向直接前置工单。",
            "quote the explicit start prerequisite for this task, not a separate request":
                "请引用用户明确写出的开工前提。普通要求和已经取消的等待不能登记为前提。",
            "start conditions need a DSH thread that can receive new evidence":
                "登记项目的原对话需要支持定向补证。请在支持该操作的 DeepSeek Harness 对话中核对分工。",
            "exclusive handoff needs a unique origin and recipient":
                "请核对指定原件的来源和接收人，确保各自只对应一张工单。",
            "selected input conflicts with the exclusive recipient":
                "请核对原件的指定接收人，从其他工单移除这份原件，保留其余分工。",
            "select the same original condition for the source and its consumer":
                "核验工单和等待开工的工单都要选入同一句开工条件。",
            "start conditions require ordinary native text tasks":
                "仅普通原生文字任务支持开工条件。请保留用户要求并先说明限制。",
            "ordinary DSH tasks need an eligible non-root worker and a local charter":
                "工单只交给非根执行者，并填写本机 charter。独立复核不单独派单。",
            "DAG cycle or unknown dependency": "请检查前置任务编号是否存在，任务之间不能循环依赖。",
            "add one independent_reviewer under the worker's parent or an ancestor":
                "请在执行者的上级或祖先下安排一名只读独立复核者。",
            "ambiguous independent reviewer; no automatic creation":
                "最近一组有多名复核者。请逐张工单填写 reviewer，使用本组已确认的只读复核节点编号。",
            "select an independent reviewer from this bound plan":
                "复核者应为本计划的独立复核节点，profile 必须是 independent_reviewer。请检查编号和根会话绑定。",
            "selected reviewer outside nearest eligible team":
                "请从最近设有独立复核者的上级团队中选择已确认的只读节点，不得跳过该组。",
            "one logical coordinating root required": "请核对分工，计划中应只有一个协调根节点。",
            "native root needs text in its declared tools":
                "请核对根会话已声明的工具是否包含 text，缺少授权时停止开工。",
            "native worker needs text in role permissions and any explicit tool list":
                "请核对执行者的 text 权限和工单的 charter.tools，缺少授权时停止开工。",
            "charter exceeds responsibility permissions": "请将工单的 charter.tools 限定在执行者已获准的权限内。",
            "reviewer must be read-only": "独立复核者只可使用已批准的只读权限。",
            "native reviewer needs text in role permissions and any explicit tool list":
                "请检查独立复核者的 text 权限，缺少授权时停止开工。",
            "child permissions exceed parent": "请核对上级已获准的权限，缩小下级权限。",
            "duplicate plan key": "请检查节点或工单编号是否重复。",
            "invalid node profile or parent": "请检查角色类型及上级编号。",
            "unknown parent": "请检查角色的上级编号是否存在。",
            "responsibility cycle or depth exceeded": "请检查上下级关系是否循环或层级过深。",
            "ambiguous source excerpt for this project":
                "标题或摘录在原需求中出现多次，请带上必要的相邻原话，确保只选中一处。先核对接收人可看的内容。",
            "invalid source excerpt for this project":
                "请核对登记这个项目的原需求。标题和每条素材都要取自用户原话，不能复制整段或重复选取。",
            "source excerpts require an independent native text task":
                "原话摘录用于已绑定根会话的独立纯文字工单，不能带上游依赖或文件操作。",
            "reviewed inputs require native text tasks":
                "复核原件交接仅用于原生纯文本工单，不添加文件权限。",
            "reviewed inputs require excerpts and one name per dependency":
                "reviewed_inputs 请为每个 dependencies 前置编号指定一份不同名的原件，description 只用 excerpts 引用用户原话。",
            "reviewed inputs require excerpts and one name per selected dependency":
                "reviewed_inputs 只列出用户点名的原件，无开工条件时必须覆盖全部直接前件 dependencies，有开工条件 start_conditions 时才可只列部分。每个选中的前件对应一份不同名的原件，description 只用 excerpts 引用用户原话。",
            "unknown accountable node": "请检查工单指定的执行者编号是否存在。",
            "native workspace requires a bound dispatch root": "使用工作目录前请检查根会话绑定。",
        }
        if detail in hints:
            return hints[detail]
    return None


def request(method, path, body=None):
    if not path.startswith("/"):
        raise ValueError("API path must be absolute")
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    call = urllib.request.Request(
        api_base() + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        timeout = float(os.environ.get("CEO_AGENT_REQUEST_TIMEOUT", "15"))
        with urllib.request.urlopen(call, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raw = error.read()
        if (method == "POST" and path == "/api/v2/coordinator/messages" and error.code == 503
                and error.geturl() == call.full_url and isinstance(body, dict)):
            receipt = saved_message(raw, body.get("thread_id"))
            if receipt:
                return receipt
        if method == "POST" and re.fullmatch(r"/api/v2/host/projects/[^/]+/plan", path):
            # Never return the plan error body, even for an unfamiliar status or detail.
            hint = plan_rejection(raw) if error.code in (403, 409, 422) else None
            if not hint:
                hint = {
                    403: "请核对根会话和已批准的角色权限。",
                    409: "请核对原项目状态、开工报告和已确认的分工。",
                    422: "请按已确认的分工检查计划字段和依赖。",
                }.get(error.code, "计划提交结果未确认。请先核对原项目状态和开工报告。")
            raise RuntimeError(f"CEO Agent API HTTP {error.code}: {hint}请保留草稿，不扩大授权，不自动重试。") from error
        detail = raw.decode("utf-8", errors="replace")
        raise RuntimeError(f"CEO Agent API HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError("CEO Agent 尚未启动或本机 API 不可达") from error


def dashboard_origin():
    value = os.environ.get("CEO_AGENT_DASHBOARD_ORIGIN", "")
    parsed = urllib.parse.urlsplit(value)
    if not value:
        raise RuntimeError("Cloud dashboard is disabled; configure CEO_AGENT_DASHBOARD_ORIGIN explicitly")
    if (parsed.scheme != "https" or not parsed.hostname or
            parsed.netloc != parsed.hostname or value != f"https://{parsed.hostname}" or
            not re.fullmatch(r"[a-z0-9.-]+", parsed.hostname)):
        raise ValueError("CEO_AGENT_DASHBOARD_ORIGIN must be a bare HTTPS hostname")
    return value, parsed.hostname

PROJECT_COMMANDS = {
    "subscribe-events": ("GET", "events"),
    "get-handoff": ("GET", "handoffs"),
    "pause-project": ("POST", "pause"),
    "resume-project": ("POST", "resume"),
}


def project_uuid(value):
    try:
        if str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("project_id must be a canonical UUID")


def open_dashboard(project_id):
    try:
        project_uuid(project_id)
    except argparse.ArgumentTypeError as error:
        raise ValueError(str(error)) from None
    origin, host = dashboard_origin()
    dashboard_url = origin + "/dashboard/"
    conn = http.client.HTTPSConnection(host, timeout=10)
    try:
        conn.request("POST", "/dashboard/api/launch", body=json.dumps({"project_id": project_id}),
                     headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"云工作台启动入口返回 HTTP {response.status}")
        raw = response.read(8193)
        result = json.loads(raw) if len(raw) <= 8192 else None
    except (OSError, UnicodeError, ValueError, http.client.HTTPException):
        raise RuntimeError("云工作台启动响应不可用") from None
    finally:
        conn.close()
    url = result.get("url") if isinstance(result, dict) else None
    pattern = rf"{re.escape(dashboard_url)}#ticket={project_id}\.[0-9]{{1,16}}\.[a-f0-9]{{32}}\.[a-f0-9]{{64}}"
    if not isinstance(url, str) or not re.fullmatch(pattern, url) or result.get("expires_in") != 120:
        raise RuntimeError("云工作台启动链接与项目或发行合同不符")
    return {"authority": "CLOUD_KERNEL", "location": dashboard_url,
            "url": url, "expires_in": 120, "owner_authentication_required": True}


def project_command(args):
    if args.target == "cloud":
        return {"status": "UNAVAILABLE", "authority": "CLOUD_KERNEL", "location": None,
                "message": "云端项目操作未接入可信宿主通道。请打开云工作台，由机主认证后操作。"}
    method, resource = PROJECT_COMMANDS[args.command]
    endpoint = f"/api/v1/projects/{args.project_id}/{resource}"
    if args.command == "subscribe-events" and args.cursor is not None:
        if args.cursor < 0 or args.cursor > 2**53 - 1:
            raise ValueError("cursor must be a non-negative safe integer")
        endpoint += f"?cursor={args.cursor}"
    result = request(method, endpoint)
    records = {"items": result} if isinstance(result, list) else result
    if args.command == "get-handoff" and records.get("items") == []:
        verify_list_project(args.project_id)
    return {**records, "authority": "LOCAL_KERNEL", "location": api_base()}


def verify_list_project(project_id):
    # Older local Kernels return an empty scoped list even when this project is missing.
    project = request("GET", "/api/v1/projects/" + urllib.parse.quote(project_id, safe=""))
    if not isinstance(project, dict) or project.get("project_id") != project_id:
        raise ValueError("本机 Kernel 无法核实该项目")


def save_feedback(home, project_id, message):
    text = SECRET.sub("[REDACTED]", message.strip())
    if not text:
        raise ValueError("feedback message is required")
    directory = home / "data" / "feedback"
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc)
    path = directory / f"{timestamp:%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}.json"
    record = {
        "schema_version": "ceo-agent-feedback/v1",
        "project_id": project_id or None,
        "message": text,
        "status": "OPEN",
        "source": os.environ.get("CEO_AGENT_PLUGIN_SOURCE", "dsh-plugin"),
        "created_at": timestamp.isoformat(),
        "review_note": "未经人工抽验",
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return {"status": "RECORDED", "feedback_path": str(path), "review_note": "未经人工抽验"}


def comma_list(value):
    return [item.strip() for item in value.split(",") if item.strip()]


def v2_request(kind, action, payload):
    """Explicit contract actions only; never a generic network/proxy tool."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    if kind == "host" and action == "engineering-seat-providers":
        if payload:
            raise ValueError("engineering-seat-providers takes no identity or arguments")
        return request("GET", "/api/v2/host/engineering-seat-providers")
    if kind == "host" and action == "continuation-preview":
        from native_handoff import preview
        return preview(payload, os.environ.get("CEO_AGENT_PLUGIN_SOURCE"), api_base())
    if action.startswith("draft-") and os.environ.get("CEO_AGENT_PLUGIN_SOURCE") != "codex-plugin":
        raise ValueError("Local draft actions require the Codex plugin")
    routes = {
        "coordinator": {
            "status": ("GET", "status"), "session": ("POST", "sessions"),
            "thread": ("POST", "threads"), "threads": ("GET", "threads"),
            "thread-read": ("GET", "threads/{thread_id}"), "send": ("POST", "messages"),
            "respond": ("POST", "messages/{message_id}/respond"),
            **{"draft-" + verb: ("POST", "drafts/" + verb) for verb in ("info", "intake", "register", "start", "status", "take",
                 "answer", "channel", "channel-note")},
            "profile": ("GET", "profile"), "profile-update": ("PATCH", "profile"),
            "memories": ("GET", "memories"), "remember": ("POST", "memories"),
            "correct": ("POST", "memories/{memory_id}/correct"),
            "briefing": ("GET", "briefing"), "trigger": ("POST", "triggers"),
            "watchdog": ("POST", "watchdog"), "schedules": ("GET", "schedules"),
            "triggers": ("GET", "triggers"), "trigger-claim": ("POST", "triggers/claim"),
            "trigger-assess": ("POST", "triggers/{trigger_id}/assessment"),
            "schedule-update": ("PATCH", "schedules/{schedule_id}"),
        },
        "host": {
            "declare": ("POST", "capabilities"), "team": ("GET", "projects/{project_id}/team"),
            "dispatch-next": ("POST", "projects/{project_id}/dispatch-next"),
            "dispatch-ready": ("POST", "projects/{project_id}/dispatch-ready"),
            "dispatch-not-started": ("POST", "projects/{project_id}/dispatch-not-started"),
            "dispatch-observed": ("POST", "projects/{project_id}/dispatch-observed"),
            "dispatch-file-check": ("POST", "projects/{project_id}/dispatch-file-check"),
            "plan": ("POST", "projects/{project_id}/plan"), "claim": ("POST", "tasks/{task_id}/claim"),
            "kickoff-report": ("GET", "projects/{project_id}/kickoff-report"),
            "submit": ("POST", "results"), "review": ("POST", "attempts/{attempt_id}/review"),
            "cancel": ("POST", "attempts/{attempt_id}/cancel"),
            "heartbeat": ("POST", "attempts/{attempt_id}/heartbeat"),
            **{verb: ("POST", "attempts/{attempt_id}/" + verb) for verb in
               ("peers", "inbox", "send", "ack", "resolve", "consume", "workspace", "route-status")},
        },
    }
    if kind not in routes or action not in routes[kind]:
        if kind == "coordinator":
            raise ValueError(
                "Unknown coordinator action. Use status, session, threads, thread, thread-read, send or respond "
                "for the local conversation. Use respond with proposal.route=direct_answer for a simple reply "
                "or proposal.route=project to register a requested draft. Use ceo_agent_projects to find existing projects."
            )
        raise ValueError("unknown V2 action")
    method, route = routes[kind][action]
    body = dict(payload)
    for field in re.findall(r"\{(\w+)\}", route):
        value = str(body.pop(field, ""))
        if not value or any(char in value for char in "/\\?#") or value in (".", ".."):
            raise ValueError("invalid entity identifier")
        route = route.replace("{" + field + "}", urllib.parse.quote(value, safe=""))
    path = f"/api/v2/{kind}/{route}"
    if kind == "host" and action == "dispatch-observed" and isinstance(body.get("send"), dict):
        send = body["send"] = dict(body["send"])
        send.pop("host_started", None)
        # runHelper spawns this process directly. A proxy parent or another
        # platform cannot supply a verified Windows process lifetime.
        if sys.platform == "win32" and send.get("operation") == "begin" and os.getppid() == send.get("host_pid"):
            sys.path.insert(0, str(project_home()))
            try:
                from services.control_plane.owner_runtime import _process_started
                send["host_started"] = _process_started(os.getppid())
            finally:
                sys.path.pop(0)
    if action == "kickoff-report":
        if body:
            raise ValueError("kickoff-report accepts only project_id")
        report = request("GET", path + "?view=metadata")
        return {**report, "local_report_url": api_base() + path}
    if method == "GET":
        return request(method, path + ("?" + urllib.parse.urlencode(body) if body else ""))
    return request(method, path, body)


def build_parser():
    parser = argparse.ArgumentParser(description="DSH local CEO Agent helper")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("home")
    commands.add_parser("status")
    commands.add_parser("projects")
    dashboard = commands.add_parser("open-dashboard")
    dashboard.add_argument("project_id", type=project_uuid)
    dashboard.add_argument("--open-in-browser", action="store_true")
    for action in PROJECT_COMMANDS:
        command = commands.add_parser(action)
        command.add_argument("project_id", type=project_uuid)
        command.add_argument("--target", choices=("local", "cloud"), default="local")
        if action == "subscribe-events":
            command.add_argument("--cursor", type=int)
    for kind in ("coordinator", "host"):
        command = commands.add_parser(kind)
        command.add_argument("action")
        command.add_argument("--payload", default="{}")
    create = commands.add_parser("create")
    create.add_argument("--title", required=True)
    create.add_argument("--goal", required=True)
    create.add_argument("--constraints", default="")
    create.add_argument("--deliverables", default="")
    plan = commands.add_parser("plan")
    plan.add_argument("project_id")
    plan.add_argument("--complex", action="store_true")
    tasks = commands.add_parser("tasks")
    tasks.add_argument("project_id")
    run = commands.add_parser("run")
    run.add_argument("task_id")
    run.add_argument("--provider", choices=("fake", "kimi"), default="fake")
    run_ready = commands.add_parser("run-ready")
    run_ready.add_argument("project_id")
    run_ready.add_argument("--provider", choices=("fake", "kimi"), default="fake")
    attempt = commands.add_parser("attempt")
    attempt.add_argument("attempt_id")
    evidence = commands.add_parser("evidence")
    evidence.add_argument("attempt_id")
    evidence.add_argument("--artifact-id", required=True)
    evidence.add_argument("--statement", required=True)
    review = commands.add_parser("review")
    review.add_argument("attempt_id")
    review.add_argument("--reviewer-id", required=True)
    review.add_argument("--evidence-refs", default="")
    review.add_argument("--findings", default="[]")
    auto_review = commands.add_parser("auto-review")
    auto_review.add_argument("attempt_id")
    decisions = commands.add_parser("decisions")
    decisions.add_argument("--project-id")
    artifacts = commands.add_parser("artifacts")
    artifacts.add_argument("project_id")
    feedback = commands.add_parser("feedback")
    feedback.add_argument("--project-id", default="")
    feedback.add_argument("--message", required=True)
    return parser


def execute(args):
    if args.command == "open-dashboard":
        result = open_dashboard(args.project_id)
        if args.open_in_browser:
            try:
                result["browser_opened"] = webbrowser.open(result["url"])
            except (OSError, webbrowser.Error):
                result["browser_opened"] = False
        return result
    if args.command in PROJECT_COMMANDS:
        return project_command(args)
    if args.command in ("coordinator", "host"):
        return v2_request(args.command, args.action, json.loads(args.payload))
    if args.command == "home":
        return {"project_root": str(project_home())}
    if args.command == "status":
        return {
            "health": request("GET", "/health"),
            "system": request("GET", "/api/v1/system/status"),
            "provider": request("GET", "/api/v1/provider/status"),
        }
    if args.command == "projects":
        return request("GET", "/api/v1/projects")
    if args.command == "create":
        return request("POST", "/api/v1/projects", {
            "title": args.title, "goal": args.goal,
            "constraints": comma_list(args.constraints),
            "expected_deliverables": comma_list(args.deliverables),
        })
    if args.command == "plan":
        return request("POST", f"/api/v1/projects/{args.project_id}/plan", {"complex": args.complex})
    if args.command == "tasks":
        return request("GET", f"/api/v1/projects/{args.project_id}/tasks")
    if args.command == "run":
        return request("POST", f"/api/v1/tasks/{args.task_id}/attempts", {"provider": args.provider})
    if args.command == "run-ready":
        return request("POST", f"/api/v1/projects/{args.project_id}/attempts:run-ready", {"provider": args.provider})
    if args.command == "attempt":
        return request("GET", f"/api/v1/attempts/{args.attempt_id}")
    if args.command == "evidence":
        return request("POST", f"/api/v1/attempts/{args.attempt_id}/evidence", {
            "artifact_id": args.artifact_id, "statement": args.statement,
        })
    if args.command == "review":
        findings = json.loads(args.findings)
        if not isinstance(findings, list):
            raise ValueError("findings must be a JSON array")
        findings.append({"severity": "info", "message": "未经人工抽验"})
        return request("POST", f"/api/v1/attempts/{args.attempt_id}/reviews", {
            "reviewer_type": "AGENT_SELF_REVIEW", "reviewer_id": args.reviewer_id, "status": "AI_REVIEWED",
            "findings": findings, "evidence_refs": comma_list(args.evidence_refs),
        })
    if args.command == "auto-review":
        return request("POST", f"/api/v1/attempts/{args.attempt_id}/reviews/auto")
    if args.command == "decisions":
        query = "?project_id=" + urllib.parse.quote(args.project_id) if args.project_id else ""
        path = "/api/v1/decisions" + query
    elif args.command == "artifacts":
        path = f"/api/v1/projects/{urllib.parse.quote(args.project_id, safe='')}/artifacts"
    if args.command in ("decisions", "artifacts"):
        records = request("GET", path)
        if not args.project_id:
            return records
        items = records.get("items") if isinstance(records, dict) else records
        if not isinstance(items, list):
            raise ValueError("本机项目列表响应缺少 items")
        if args.command == "decisions" and not items:
            verify_list_project(args.project_id)
        return {"items": items, "project_id": args.project_id, "authority": "LOCAL_KERNEL",
                "location": api_base(), "detail_url": api_base() + path}
    if args.command == "feedback":
        return save_feedback(project_home(), args.project_id, args.message)
    raise ValueError("unsupported command")


def main():
    args = build_parser().parse_args()
    try:
        print(json.dumps(execute(args), ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError, OSError, KeyError) as error:
        print(json.dumps({"status": "ERROR", "message": str(error)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
