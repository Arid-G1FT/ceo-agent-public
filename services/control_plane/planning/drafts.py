"""Opt-in, local Codex conversations. Host supplies reasoning, Kernel owns dispatch."""
from copy import deepcopy
from datetime import timedelta
import os
import re
from typing import Literal
import unicodedata

from fastapi import HTTPException
from pydantic import Field, StrictInt, ValidationError

from packages.contracts.schemas import Goal, Project as KernelProject, now
from packages.contracts.v2 import HostIdentity, MessageInput, ResponseInput, Usage
from services.control_plane.host_common import emit, fingerprint, get, locked, reject_secret
from services.coordinator.core import LOCK, primary, require_local, utc
from . import authorize, delivery, denial, explore, participant, persist, require, reserve, settle, view
from .contracts import Cap, DotReturn, Form, ImportedUsage, Key, Proposal, Refs, Review, Text


class Intake(MessageInput):
    dot: Text | None = None
    dedupe_key: Key


def workflow41():
    return os.environ.get("CEO_AGENT_WORKFLOW_41") == "1"


class Specialist(Form):
    actor: Cap
    role: Text
    excerpt: Text


class Start(Form):
    session_id: Key
    message_id: Key
    title: Text
    output: Literal["document", "analysis", "code_draft"]
    shared: Text
    lead: Cap
    reviewer: Cap
    executor: Cap
    experts: list[Specialist] = Field(max_length=4)


class Project(Form):
    project_id: Key
    identity: HostIdentity


class Take(Project):
    key: Key
    kind: Key


class Answer(Project):
    ticket: Key
    trace_id: Key
    from_dot: DotReturn | None = None
    usage: Usage = Field(default_factory=Usage)
    answer: dict
    failed: bool = Field(default=False, strict=True)


class Step(Form):
    title: Text
    description: Text
    directions: list[Key] = Field(max_length=16)
    acceptance: list[Text] = Field(min_length=1, max_length=8)
    dependencies: list[StrictInt] = Field(max_length=5)


class DraftPlan(Form):
    tasks: list[Step] = Field(min_length=1, max_length=6)
    decisions: dict[Key, Text]
    expected_gain: Text
    experiment: Text
    risks: list[Text] = Field(min_length=1, max_length=16)
    evidence: Refs


class DraftReview(Review):
    scope: Literal["LOCAL_DRAFT", "NEEDS_OWNER"]


LIMIT = "仅生成本地文稿、分析或代码草案。只交文本，不调用外部工具，不写业务文件，不执行草案。"
OUTPUT = {"document": "本地文稿", "analysis": "本地分析", "code_draft": "本地代码草案"}
# This is an extra veto. Authority comes from the owner's local opt-in, the original
# request, independent review and a fixed text-only charter, never a keyword match.
RISK = re.compile(
    r"打款|收款|扣款|寄送|电邮|发信|联系客户|联系供应商|(?:更改|填写|更新|修改|改写).{0,8}(?:台账|账本|账户|权限|订单)|"
    r"发(?:送)?(?:至|到)|汇款|外部发布|对外发布|写回|对外发送|"
    r"(?:业务文件|源文件|数据库|凭据|仓库|代码|源码|配置).{0,6}(?:改成|改掉|改一下|更改|更新|改写|修改|替换|重写|编辑|写入|删掉)|"
    r"提交\s*(?:到\s*)?(?:git|仓库|代码)|(?:修改|改动|改|写入|执行|运行)代码|"
    r"支付|付款|转账|充值|购买|下单|签约|签署|发给|发邮件|寄给|发送给|群发|外发|推送|上传|公开发布|发布到|"
    r"上线|部署|投产|改动线上|删除|清空|覆盖|(?:修改|改写|写入|编辑|改动|更新).{0,8}(?:文件|仓库|数据库|配置|凭据|源码|代码)|"
    r"(?:执行|运行)(?:命令|脚本|代码)|\b(?:deploy|pay|purchase|email|send|publish|delete|upload|push|commit|execute)\b", re.I)
START = re.compile(r"^(?:请|现在|麻烦|帮我|给我|我们|我想|我要|我需要|让我们|直接|正式|你|来|就|先|，|,| )*"
                   r"(?:启动|开启|新建|创建|立项|开始|发起|做|策划|设计|开发|编写|撰写|起草|制定|整理|生成|分析|完成|制作)"
                   r"|^(?:please )?(?:start|create|draft|prepare|build|launch|write|design|analyze)\b", re.I)
QUESTION = re.compile(r"[?？]|是否|能否|怎么启动|项目(?:的)?(?:进度|状态|进展)|请问|吗|可否|怎么样|如何启动")
NON_DIRECTIVE = re.compile(r"假设|假如|如果|若是|建议|明天|下次|稍后|以后|示例|例如|举例|模拟|转述|转告|翻译|引用|"
                           r"通知|他说|她说|表示|想问|讨论|[“「『\x22]")
HOLD = re.compile(r"先讨论|只讨论|先别|暂不|(?:不|别|勿)(?:要)?(?:正式)?(?:启动|执行|立项|下发|开始|发起|开展)|"
                  r"如获批|获批后|批准后|待确认|等我同意|(?:禁止|不得|严禁|暂缓|取消|停止|不要|不)(?:派单|派工|下发|会诊|启动)|"
                  r"等我批准|等我审批|暂停|撤回|取消项目|叫停|停止执行|待批准|批准后再|确认后派|先出计划|"
                  r"等我确认|待我确认|确认后再|只做规划|只生成计划|先给我看|do not start|don't start|plan only", re.I)
PROJECT = re.compile(r"项目|立项|\bproject\b", re.I)
LAUNCH = re.compile(r"(?:^|[,。;!\n])(?:请|现在|接下来|这一回|这次|麻烦|帮我|我们|我需要|你|直接|正式|就|先| )*"
                    r"(?:启动|发起|开展|开始|开启|拉起)")
TASK = re.compile(r"专家会诊|方案设计|研究分析")
PANEL_ORDER = re.compile(r"(?:请|必须|务必|要求|需要)?(?:召开|组织|进行|安排|发起|启动|开展)(?:一次|本次|一场)?专家会诊|"
                         r"(?:必须|要求|需要)专家会诊|专家会诊(?:不能|不得|不可|禁止)(?:跳过|省略|取消)")
LOCAL_SCOPE = re.compile(r"(?:只做|仅做|仅限于?|只生成|仅生成)本地(?:分析|研究|设计|方案|文稿|草案|草稿|和|与|及|、)*"
                         r"(?:分析|文稿|草案|草稿)")
# Only exempt entire, unambiguous prohibitions in the original message. Never relax RISK downstream.
PROHIBITION = re.compile(r"(^|[,。;!、\n])\s*(?:请)?(?:不|不要|禁止|不得|勿|先不要)"
                         r"(?:外发|对外发送|部署|上线|上传|修改业务文件|写入业务文件|(?:改|修改|改动)代码)"
                         r"\s*(?=[,。;!、\n]|$)")
PROGRESS = re.compile(r"(?:请问|看下|看看)?(?:项目|验收|执行)?(?:进度|状态|进展)(?:如何|怎么样|到哪了)?[?？。 ]*")


def text(value):
    return unicodedata.normalize("NFKC", value).strip()


# Proposal text only: whitelist complete documentary coverage clauses, not a
# general language parser. Leave any unmatched use of 覆盖 to the existing veto.
_COVERAGE_ITEM = r"(?:关键约束检查|决策版本与冲突(?:提醒)?|(?:跨)?任务隔离|证据绑定|接手(?:差异)?核对)"
_COVERAGE_LIST = rf"{_COVERAGE_ITEM}(?:\s*(?:、|和|及)\s*{_COVERAGE_ITEM}){{0,4}}"
_DOCUMENT_COVERAGE = re.compile(
    r"(?:"
    rf"(?:本地草案|草案|文档|方案|说明|验收清单|测试清单)?\s*(?:应|须|需)?\s*覆盖\s*"
    rf"(?:五项能力(?:\s*:\s*{_COVERAGE_LIST})?|{_COVERAGE_LIST})"
    r"|(?:验收清单|验证清单|测试清单)\s*(?:应|须|需)?\s*覆盖\s*[一二两三四五1-5]种边界场景"
    r")"
)
# Never exempt coverage in the presence of a path, rewrite or network context,
# even when the operation is phrased without another existing RISK keyword.
_COVERAGE_UNSAFE_CONTEXT = re.compile(
    r"[\\/>]|\b[a-z]:|重写|覆写|改写|写入|写回|修改|替换|联网|外联|网络请求|访问网络|下载|"
    r"(?:调用|请求|连接|拉取)(?:外部|远程|公网)|"
    r"\b(?:curl|wget|scp|sftp|invoke-webrequest|set-content|out-file)\b", re.I,
)


def proposal_has_risk(value):
    raw = text(value)
    if _COVERAGE_UNSAFE_CONTEXT.search(raw):
        return bool(RISK.search(raw))
    # The list delimiter 、 belongs inside a coverage clause, not between clauses.
    pieces = re.split(r"([,;。!?\n])", raw)
    for idx in range(0, len(pieces), 2):
        if _DOCUMENT_COVERAGE.fullmatch(pieces[idx].strip()):
            # Preserve length and separators, so another rule's bounded matching
            # window cannot change and genuine risky clauses stay visible.
            pieces[idx] = pieces[idx].replace("覆盖", "  ", 1)
    return bool(RISK.search("".join(pieces)))


def superseded(db, message):
    messages = db.list("coordinator_messages", "thread_id", message["thread_id"])
    for item in reversed(messages):
        if item["message_id"] == message["message_id"]:
            return False
        if item["role"] == "user" and not PROGRESS.fullmatch(text(item["content"])):
            return True
    return True


def current(db, state):
    message = get(db, "coordinator_messages", state["direct"]["message"])
    return (primary(db, state["project_id"])["kind"] == "self"
            and message.get("dot") == (os.environ.get("CEO_AGENT_DOT_ROOT") or None)
            and not superseded(db, message))


REASONS = {
    "START_UNCLEAR": "未识别到明确的启动指令。请说明现在要发起哪项任务。",
    "TASK_UNCLEAR": "未识别到具体任务。请指明项目、专家会诊、方案设计或研究分析。",
    "SCOPE_UNCLEAR": "本地草案范围不明确。请说明是否仅做本地分析或文稿草案。",
    "NOT_DIRECTIVE": "请求含提问、转述或条件等表述。请在确定启动时单独下达指令。",
    "ON_HOLD": "请求包含暂缓、撤回或等待确认的要求。请在解除限制后重新提出。",
    "RISK_ACTION": "请求涉及可能超出本地草案权限的操作。请分开说明文字任务和实际操作。",
    "RISK_TITLE": "标题涉及可能超出本地草案权限的操作。请核对标题和委托范围。",
    "EXPIRED": "请求时间不在两小时有效期内。请核对时间并重新提出。",
    "SUPERSEDED": "原请求已被后续消息覆盖。请核对最新要求。",
}


def request_problem(db, message, title=""):
    if not timedelta() <= now() - utc(message["created_at"]) < timedelta(hours=2):
        return "EXPIRED"
    if superseded(db, message):
        return "SUPERSEDED"
    raw = text(message["content"])
    if HOLD.search(raw):
        return "ON_HOLD"
    scoped = PROHIBITION.sub(r"\1", raw)
    # A temporary code restriction must end the request or precede another writing task.
    if "专家会诊" in raw and LOCAL_SCOPE.search(raw) and raw.count("代码") == 1:
        scoped = re.sub(r"([,。;!\n])先不(?:改动|修改|改)代码(?=。?$|。(?:起草|撰写|整理|分析))", r"\1", scoped)
    if RISK.search(scoped):
        return "RISK_ACTION"
    if RISK.search(text(title)):
        return "RISK_TITLE"
    launch = LAUNCH.search(raw)
    if QUESTION.search(raw) or NON_DIRECTIVE.search(raw, 0, launch.start() if launch else len(raw)):
        return "NOT_DIRECTIVE"
    clauses = re.split(r"[,。;!\n]", raw[launch.end():]) if launch else []
    if "专家会诊" in raw:
        # A project keyword must never bypass an ambiguous or prohibited consultation.
        if not launch or raw.count("专家会诊") != 1:
            return "NOT_DIRECTIVE"
        if "专家会诊" in clauses[0]:
            if (NON_DIRECTIVE.search(clauses[0]) or re.search(r"不|勿|禁|暂缓|停止|取消|考虑", clauses[0])
                    or not clauses[0].strip().endswith(("专家会诊", "专家会诊项目"))):
                return "NOT_DIRECTIVE"
        elif not any(PANEL_ORDER.fullmatch(part.strip()) for part in clauses[1:]):
            return "NOT_DIRECTIVE"
    if START.search(raw) and PROJECT.search(raw):
        return None
    if not launch:
        return "TASK_UNCLEAR" if START.search(raw) else "START_UNCLEAR"
    if not TASK.search(clauses[0]) and not PROJECT.search(clauses[0]):
        return "TASK_UNCLEAR"
    if not any(LOCAL_SCOPE.fullmatch(part.strip()) for part in clauses[1:]):
        return "SCOPE_UNCLEAR"
    return None


def needs_owner(message):
    code = message.get("draft_hold_code")
    result = {"stage": "NEEDS_OWNER", "orders": [], "next": None, "notice": "未经人工抽验"}
    if not code:  # Keep the original response for holds recorded before reason codes.
        return {**result, "reason": "请先明确启动意图及仅限本地草案的范围。"}
    return {**result, "reason_code": code, "reason": message["response"]["content"]}


def hold_message(service, message, stamp, code):
    mid = message["message_id"]
    service.respond(mid, ResponseInput(
        session_id=message["session_id"], dedupe_key="draft:" + mid, content=REASONS[code],
        proposal={"route": "direct_answer", "reason": "needs owner"}), draft=True)
    held = service.store.update("coordinator_messages", mid, {"draft_hold": stamp, "draft_hold_code": code})
    result = needs_owner(held)
    if held.get("draft_project_id"):
        result["project_id"] = held["draft_project_id"]
    return result


def intake(service, request, *, registration_only=False):
    require(request.dot == (os.environ.get("CEO_AGENT_DOT_ROOT") or None), "wrong local root", 403)
    session = service.get("coordinator_sessions", request.session_id)
    thread = service.get("coordinator_threads", request.thread_id)
    require(session["harness"] == "codex" and thread["session_id"] == request.session_id,
            "use the current Codex conversation", 403)
    try:
        result = service.message(request)
    except HTTPException as exc:
        # The normal Codex message is durable before asking the host for its reply.
        if exc.status_code != 503 or not isinstance(exc.detail, dict) or exc.detail.get("status") != "UNCONFIGURED":
            raise
        result = exc.detail
    message = service.get("coordinator_messages", result["message_id"])
    if registration_only and not message.get("response"):
        # The explicit register action is reversible registration only. Natural
        # language classification still runs at start and may refuse dispatch.
        return {**register_preview(service.store, message), "stage": "REGISTERED",
                "message_id": message["message_id"], "orders": [], "next": None}
    if message.get("draft_hold"):
        result = needs_owner(message)
        if message.get("draft_project_id"):
            result["project_id"] = message["draft_project_id"]
        return result
    if message.get("response"):
        pid = result["effect"].get("project_id")
        require(pid and result["route"] == "project", "message already handled")
        require_local(service.store, pid)
        case = get(service.store, "planning_cases", pid)
        require(case.get("direct", {}).get("message") == message["message_id"], "different project")
        return progress(service.store, case)
    if code := request_problem(service.store, message):
        return hold_message(service, message, fingerprint(request.model_dump()), code)
    reservation = register_preview(service.store, message) if workflow41() else {}
    return {**reservation, "stage": "PREVIEW", "message_id": message["message_id"], "notice": "未经人工抽验"}


def register_preview(db, message):
    pid = message.get("draft_project_id")
    if pid:
        project = get(db, "projects", pid)
        require(project.get("metadata", {}).get("draft_registration") == message["message_id"],
                "registration does not belong to this message")
        return {"project_id": pid}
    title = text(message["content"])
    require(title, "registration requires a non-blank original message", 422)
    project = db.insert("projects", KernelProject(
        title=title.splitlines()[0][:100],
        goal=message["content"], constraints=[LIMIT],
        metadata={"execution_mode": "host", "draft_registration": message["message_id"]}))
    pid = project["project_id"]
    db.insert("goals", Goal(project_id=pid, description=message["content"]))
    db.update("coordinator_messages", message["message_id"], {"draft_project_id": pid})
    emit(db, pid, "DRAFT_REGISTERED_WITHOUT_EXECUTION", {"message_id": message["message_id"]})
    return {"project_id": pid}


def start(service, request):
    db = service.store
    message = service.get("coordinator_messages", request.message_id)
    require(message.get("dot") == (os.environ.get("CEO_AGENT_DOT_ROOT") or None), "wrong local root", 403)
    session = service.get("coordinator_sessions", request.session_id)
    lead = participant(db, request.lead)["identity"]
    require(message["role"] == "user" and message["source_session_id"] == request.session_id
            and session["harness"] == lead["harness"] == "codex"
            and session["provider_session_id"] == lead["provider_session_id"]
            and service.get("coordinator_threads", message["thread_id"])["session_id"] == request.session_id,
            "use the original local Codex conversation", 403)
    identity = fingerprint(request.model_dump())
    existing = message.get("response")
    if existing:
        if existing["route"] == "direct_answer" and message.get("draft_hold") == identity:
            return needs_owner(message)
        pid = existing["effect"].get("project_id")
        require(existing["route"] == "project" and pid, "message already handled")
        require_local(db, pid)
        case = db.list("planning_cases", "project_id", pid)
        require(case and case[0].get("direct", {}).get("request") == identity, "different project request")
        return progress(db, case[0])
    raw = message["content"]
    clock = utc(message["created_at"])
    if code := request_problem(db, message, request.title):
        return hold_message(service, message, identity, code)
    required_panel = "专家会诊" in text(raw)
    require(not required_panel or len(request.experts) >= 2, "explicit consultation needs independent experts", 422)
    participants = [request.lead, request.reviewer, *(e.actor for e in request.experts)]
    require(len(participants) == len(set(participants)) and request.executor not in participants[1:],
            "distinct reviewer and experts required", 403)
    for cap in {request.executor, request.reviewer, *(e.actor for e in request.experts)}:
        dec = participant(db, cap)
        require(dec["identity"]["harness"] == "codex" and "text" in dec["tools"]
                and dec["workspace"] != "native-text-job", "Codex host text capability required", 403)
    quotes = [request.shared, *(e.excerpt for e in request.experts)]
    require(all(q in raw for q in quotes) and all(
        a not in b for i, a in enumerate(quotes) for j, b in enumerate(quotes) if i != j),
            "use distinct verbatim excerpts of the request", 403)
    labels = ["brief", *(f"source{i}" for i in range(len(request.experts)))]
    result = service.respond(request.message_id, ResponseInput(
        session_id=request.session_id, dedupe_key="draft:" + request.message_id,
        content="已登记本地草案需求，先做预审并判断会诊必要性。未经人工抽验。",
        proposal={"route": "project", "reason": "local draft request", "payload": {
            "title": request.title, "goal": raw, "constraints": [LIMIT],
            "expected_deliverables": [OUTPUT[request.output]]}}), draft=True,
        draft_project_id=message.get("draft_project_id"))
    pid = result["effect"]["project_id"]
    spec = dict(mode="OFFLINE", lead=request.lead, reviewer=request.reviewer, executors=[request.executor],
                experts=[dict(actor=e.actor, role=e.role, sources=labels) for e in request.experts],
                materials=[dict(id=k, version="1", summary=q) for k, q in zip(labels, quotes, strict=True)],
                quality=LIMIT + "明确证据、取舍和可验证的验收条件。", execution_tools=["text"],
                execution_budget=dict(requests=18, tokens=1_500_000),
                budget=dict(requests=32, tokens=8_000_000, cash_micros=0, max_call_tokens=250_000),
                expires_at=clock + timedelta(hours=24), search_until=clock + timedelta(hours=2),
                target=2, max_paths=2, duplicate_limit=2, roundtable=bool(request.experts), panel_policy="EVIDENCE_V2")
    authorize(db, pid, spec)
    case = get(db, "planning_cases", pid)
    case["direct"] = {"request": identity, "message": request.message_id, "output": request.output}
    if message.get("draft_project_id"):
        case["direct"]["workflow41"] = True
    if case["direct"].get("workflow41"):
        from .project_channel import contact
        project = get(db, "projects", pid)
        db.update("projects", pid, {"metadata": {**project["metadata"],
                                               "workflow_contact": contact(db, request.lead)}})
    if required_panel:
        case["direct"]["required_panel"] = True
    if message.get("dot"):
        case["direct"]["dot"] = {"name": message["dot"], "request_ref": message["dedupe_key"].removeprefix("message:")}
    persist(db, case, "LOCAL_DRAFT_OPENED", message_id=request.message_id)
    return progress(db, case)


def draft_work(actor, model, instruction, context, history):
    reasons = [item["reason"] for item in history if "returned" in item]
    if reasons:
        context["owner_returns"] = reasons
        instruction += "逐项核对机主退回意见，不能仅更换票号或改写理由。"
    if model is Proposal:
        context.pop("plan_schema")
        context["blocked_directions"] = [key for key, idea in context["selected"].items()
                                         if proposal_has_risk(idea["mechanism"])]
        instruction += "在取舍中说明权限边界，blocked_directions 中的机制不能交付执行。"
        return actor, DraftPlan, instruction + LIMIT + "依赖用从零开始的前序任务下标。", context
    return actor, DraftReview, instruction + LIMIT + "有越界、意图不清或需人拍板时选 NEEDS_OWNER 并 RETURN。", context


def prepare(db, state, call, reply):
    if call["kind"] == "REVIEW_PLAN":
        if reply["scope"] == "NEEDS_OWNER":
            require(reply["verdict"] == "RETURN", "owner referral requires return")
            state["direct"]["hold"] = reply["reason"]
        elif reply["verdict"] == "RETURN" and state["history"]:
            state["direct"]["hold"] = "方案再次退回，需机主确认。"
        return
    nodes, tasks, assignments = [], [], {}
    receiver = state["spec"]["executors"][0]
    for i, step in enumerate(reply.pop("tasks")):
        deps, key = step["dependencies"], f"draft{i}"
        require(len(deps) == len(set(deps)) and all(0 <= d < i for d in deps), "invalid draft dependencies")
        task_text = "\n".join([step["title"], step["description"], *step["acceptance"]])
        if (state["direct"].get("workflow41") and workflow41()
                and proposal_has_risk(task_text)):
            # This marks text for independent review; immutable text/no-network
            # charter below remains the boundary. No additional tool is granted.
            reply.setdefault("wording_review", []).append(key)
        elif proposal_has_risk(task_text):
            state["direct"]["hold"] = "方案超出本地草案权限。"
        nodes.append(dict(key=key, title=step["title"], mission=step["description"], profile="workflow_worker",
                          reason=LIMIT, permissions=["text"], acceptance=step["acceptance"],
                          budget=dict(requests=3, tokens=250_000)))
        tasks.append(dict(key=key, node=key, title=step["title"], description=step["description"],
                          dependencies=[f"draft{d}" for d in deps], charter=dict(tools=["text"], network="deny")))
        directions = step["directions"]
        require(len(set(directions)) == len(directions) and set(directions) <= set(explore.selected(state)),
                "invalid selected directions")
        choices = [explore.content(db, state, rid)["mechanism"] for rid in directions]
        handoff = "\n".join([LIMIT, *choices]) if choices else LIMIT + "采用已审核的基准。"
        require(len(handoff) <= 2000, "handoff too long")
        if proposal_has_risk("\n".join(choices)):
            state["direct"]["hold"] = "所选机制需机主核对。"
        assignments[key] = dict(receiver=receiver, directions=directions, handoff=handoff, continuing=False)
    reply.update(plan=dict(nodes=nodes, tasks=tasks), assignments=assignments, ask=LIMIT)


def progress(db, case):
    pid = case["project_id"]
    state = view(db, pid)
    completed = state["stage"] == "ACTIVE" and get(db, "projects", pid)["status"] == "COMPLETED"
    hold = None if completed else case["direct"].get("hold") or denial(db, case)
    if state.get("unresolved") and state["stage"] in ("PROPOSE", "CHANGE_DRAFT"):
        hold = "存在未解决的异议。"
    budget, limits = state["budget"], case["spec"]["budget"]
    if state["next"] and not state["pending"] and (
            budget["requests"] >= limits["requests"] or
            budget["tokens"] + budget.get("unmeasured_reserved", 0) + limits["max_call_tokens"] > limits["tokens"]):
        hold = "规划额度已用完。"
    orders = []
    if not hold and state["stage"] == "ACTIVE":
        phase = case.get("continuation") or {}
        for tid, binding in {**case["bindings"], **phase.get("bindings", {})}.items():
            task = get(db, "tasks", tid)
            orders.append({**{k: task[k] for k in ("task_id", "title", "dependencies", "status")},
                           "receiver": binding["handoff"]["receiver"]})
    phase = case.get("continuation") or {}
    deferred = [issue for issue in case["blockers"] if issue.get("candidate_gate")]
    stage = ("DESIGN_COMPLETE" if deferred and not phase else "COMPLETED") if completed else state["stage"]
    root = None
    pending = None
    if state["pending"]:
        pending = {k: case["calls"][-1][k] for k in ("ticket", "kind", "actor", "key")}
        pending["settle_only"] = bool(hold or not state["next"])
    if case["direct"].get("dot"):
        root = {**case["direct"]["dot"], "assurance": "LOCAL_MAPPING_NOT_AUTHENTICATED",
                "decisions": {c["kind"]: c["usage"]["ref"] for c in case["calls"]
                              if c.get("receipt", {}).get("accepted") and c["usage"].get("from_dot")}}
    summary = deepcopy(state.get("summary"))
    for objection in (summary or {}).get("resolution", []):
        objection.get("resolution", {}).get("experiment", {}).pop("summary", None)
    return {"project_id": pid, "stage": "NEEDS_OWNER" if hold else stage, "reason": hold, "root": root,
            "returnable_proposal": state.get("returnable_proposal"),
            "objections": [b for b in state.get("objections", []) if b["id"] in state["unresolved"]],
            "panel": state.get("panel"), "orders": orders, "next": None if hold else state["next"], "pending": pending,
            "decision": state.get("decision"), "summary": summary, "notice": state["notice"],
            "candidate_tests": [{"id": issue["id"], "reason": issue["detail"],
                                 "state": ("OWNER_ATTESTED" if issue["id"] in phase.get("verified", {})
                                           else "DEFERRED_NOT_PASSED")}
                                for issue in deferred]}


def dispatch(service, action, payload):
    if action == "info":
        require(not payload, "no fields expected", 422)
        return {"dot": os.environ.get("CEO_AGENT_DOT_ROOT") or None, "mode": "LOCAL_DRAFT",
                "root_steps": ["TRIAGE", "PROPOSE"], "assurance": "LOCAL_MAPPING_NOT_AUTHENTICATED",
                "notice": "未经人工抽验"}
    from . import project_channel
    model = {"intake": Intake, "register": Intake, "start": Start, "take": Take, "answer": Answer, "status": Project,
             "channel": Project, "channel-note": project_channel.Note}.get(action)
    require(model, "unknown draft action", 404)
    reject_secret({k: v for k, v in payload.items() if action != "answer" or k != "answer"})
    try:
        item = model.model_validate(payload)
    except ValidationError:
        raise HTTPException(422, "invalid local draft fields") from None
    db = service.store
    with LOCK, db.transaction():
        locked(db)
        if action == "intake":
            return intake(service, item)
        if action == "register":
            require(workflow41(), "Workflow 4.1 is disabled", 403)
            return intake(service, item, registration_only=True)
        if action == "start":
            return start(service, item)
        pid = item.project_id
        if action != "answer":
            require_local(db, pid)
        case = get(db, "planning_cases", pid)
        require("direct" in case, "not a conversation draft", 403)
        actor = fingerprint(item.identity.model_dump())
        if action == "channel":
            return project_channel.channel(db, case, actor)
        if action == "channel-note":
            return project_channel.note(db, case, actor, item)
        if action == "status":
            require(actor == case["spec"]["lead"], "coordinator required", 403)
            return progress(db, case)
        if action == "take":
            step = progress(db, case)["next"]
            require(step and step["actor"] == actor, "not the designated participant", 403)
            require((step["key"], step["kind"]) == (item.key, item.kind), "stale step")
            return reserve(db, pid, actor, item.key, item.kind)
        usage = ImportedUsage(ref=item.trace_id, from_dot=item.from_dot, **item.usage.model_dump())
        receipt = settle(db, pid, actor, item.ticket, usage, item.answer, item.failed)
        case = get(db, "planning_cases", pid)
        if (receipt["accepted"] and case["stage"] == "AWAITING_APPROVAL"
                and case["review"] == item.ticket and not case["direct"].get("hold")):
            # No caller-supplied decision, permissions, tool list, profile or activation command.
            decision = case["decision"]
            delivery.approve(db, pid, decision)
            delivery.activate(db, pid, decision)
            case = get(db, "planning_cases", pid)
        if actor != case["spec"]["lead"] or primary(db, pid)["kind"] != "self":
            return {"receipt": receipt}
        return {**progress(db, case), "receipt": receipt}
