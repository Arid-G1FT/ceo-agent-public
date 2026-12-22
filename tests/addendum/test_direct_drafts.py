"""A real coordinator message drives planning and V2 leases in a fresh local store."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from packages.contracts.schemas import now
from services.control_plane.host_common import fingerprint
from tests.addendum.plan_case import Pilot
from tests.addendum.test_evidence_panel import challenge, draft

API = "/api/v2/coordinator/"
GOAL = "请启动一个复杂项目，起草对账方案。结算规则按自然日，退款却按交易日。"


def conversation(lab, content=GOAL, harness="codex", name="lead"):
    sid = lab.post(API + "sessions", {"harness": harness, "provider_session_id": "session-" + name})["session_id"]
    tid = lab.post(API + "threads", {"session_id": sid, "title": "本次对账"})["thread_id"]
    mid = lab.post(API + "messages", {"session_id": sid, "thread_id": tid, "content": content,
                   "dedupe_key": tid}, 503)["detail"]["message_id"]
    return {"session_id": sid, "message_id": mid}


@pytest.fixture
def chat(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    monkeypatch.setenv("CEO_AGENT_LOCAL_DRAFTS", "1")
    p = Pilot(lab)
    client = TestClient(lab.client.app, base_url="http://127.0.0.1", client=("127.0.0.1", 37210))
    people = {name: row["declaration"]["identity"] for name, row in p.people.items()}

    def call(action, payload, status=200, **kwargs):
        result = client.post(API + "drafts/" + action, json=payload, **kwargs)
        assert result.status_code == status, result.text
        return result.json()

    start = {**conversation(lab), "title": "对账方案", "output": "analysis", "shared": "起草对账方案",
             "lead": p.ids["lead"], "reviewer": p.ids["judge"], "executor": p.ids["worker"],
             "experts": [{"role": "结算", "actor": p.ids["design"], "excerpt": "结算规则按自然日"},
                         {"role": "退款", "actor": p.ids["ops"], "excerpt": "退款却按交易日"}]}
    obj = SimpleNamespace(p=p, lab=lab, call=call, start=start, people=people)

    def open_case():
        obj.state = call("start", start)
        obj.pid = obj.state["project_id"]
        p.pid = obj.pid
        return obj.state

    def take(kind, who="lead"):
        step = obj.state["next"]
        assert step["kind"] == kind and step["actor"] == p.ids[who], obj.state
        obj.identity = people[who]
        obj.order = {"project_id": obj.pid, "identity": obj.identity, "kind": kind, "key": step["key"]}
        obj.packet = call("take", obj.order)
        return obj.packet

    def answer(body, **extra):
        key = obj.packet["ticket"]
        obj.reply = {"project_id": obj.pid, "identity": obj.identity, "ticket": key,
                     "trace_id": "native-" + key, "answer": body, **extra}
        obj.state = call("answer", obj.reply)
        assert obj.state["receipt"]["accepted"], obj.state
        if obj.identity != people["lead"]:
            assert set(obj.state) == {"receipt"}
            obj.state = call("status", {"project_id": obj.pid, "identity": people["lead"]})
        return obj.state

    def reach_triage():
        open_case()
        take("BASELINE")
        answer(p.base)
        for key in ("dependency", "reconcile"):
            take("EXPLORE")
            answer(p.idea(key))
            answer(p.rating(take("ASSESS")))
        take("TRIAGE")

    def propose():
        packet = take("PROPOSE")
        choices = packet["context"]["selected"]
        return {"tasks": [{"title": "异常分析", "description": "解释退款的时间差", "directions": list(choices),
                           "acceptance": ["有跨日样例"], "dependencies": []},
                          {"title": "对账草案", "description": "整理复核清单", "directions": [],
                           "acceptance": ["含检查步骤"], "dependencies": [0]}],
                "decisions": {rid: "用于校验" for rid in choices}, "risks": ["退款数据缺失"],
                "experiment": "试算跨日退款", "expected_gain": "减少对账差异", "evidence": ["brief"]}

    def review(**changes):
        packet = take("REVIEW_PLAN", "judge")
        return {"proposal": packet["context"]["proposal"], "verdict": "ACCEPT", "scope": "LOCAL_DRAFT",
                "originals_verified": True, "boundary_verified": True, "budget_verified": True,
                "evidence": ["brief"], "reason": "已核对本次用户原文和所有反例", **changes}

    obj.open, obj.take, obj.answer = open_case, take, answer
    obj.triage, obj.propose, obj.review = reach_triage, propose, review
    yield obj
    client.close()


@pytest.mark.parametrize("hold", [False, True])
def test_message_through_review_to_actual_host_delivery(chat, hold):
    c, p = chat, chat.p
    c.triage()
    if hold:
        note = p.triage("CONFLICT", ("design", "ops"))
        for idx, invite in enumerate(note["invites"]):
            invite.update(source=f"source{idx}")
        c.answer(note)
        for idx, who in enumerate(("design", "ops")):
            first = c.take("FIRST", who)
            assert "input" not in first and {m["id"] for m in first["materials"]} == {"brief", f"source{idx}"}
            assert c.start["experts"][1-idx]["excerpt"] not in str(first)
            c.answer(draft(p, who, f"source{idx}"))
        for who in ("design", "ops"):
            w = c.take("DEBATE", who)
            assert w["context"]["own"] != w["context"]["target"]
            c.answer({**challenge(p, w), "evidence": ["source0", "source1"]})
        for _ in range(2):
            c.answer(p.rating(c.take("ASSESS"), verdict="SURVIVES", explanation="有回退规则"))
    else:
        c.answer(p.triage())
    c.answer(c.propose())
    assert c.state["stage"] == "REVIEW_PLAN" and not c.lab.db.list("tasks", "project_id", c.pid)
    review = c.review()
    c.call("answer", {"identity": c.people["lead"], "project_id": c.pid, "ticket": c.packet["ticket"],
                      "trace_id": "impersonate", "answer": review}, 403)
    done = c.answer(review)
    assert done["stage"] == "ACTIVE" and done["panel"]["outcome"] == ("HELD" if hold else "SKIPPED")
    assert done["decision"] and len(done["orders"]) == 2
    repeated = c.call("answer", c.reply)
    assert set(repeated) == {"receipt"} and repeated["receipt"]["accepted"]
    assert c.call("start", c.start)["orders"] == done["orders"]
    assert len(c.lab.db.list("tasks", "project_id", c.pid)) == 2
    a, b = [order["task_id"] for order in done["orders"]]
    assert done["orders"][1]["dependencies"] == [a]
    c.lab.claim(a, p.people["lead"], status=403)
    c.lab.claim(b, p.people["worker"], status=409)
    for tid in (a, b):
        work = c.lab.claim(tid, p.people["worker"])
        assert work["task_input"]["planning"]["decision"] == done["decision"]
        rules = work["charter"]["rules"]
        assert rules["network"] == "deny" and rules["tools"] == ["text"] and not rules["write"]
        c.lab.submit(work, name="execute.exe", status=422)
        attempt = c.lab.submit(work, name="draft.md", content="跨日退款复核清单")
        assert c.lab.review(attempt, "independent")["status"] == "AI_REVIEWED"
    status = c.call("status", {"project_id": c.pid, "identity": c.people["lead"]})
    assert status["stage"] == "COMPLETED" and not status["next"]
    assert [o["status"] for o in status["orders"]] == ["DONE", "DONE"]
    assert c.lab.db.get("coordinator_messages", c.start["message_id"])["response"]["effect"]["project_id"] == c.pid


def test_owner_opt_in_and_exact_conversation_binding(chat, monkeypatch):
    c = chat
    monkeypatch.delenv("CEO_AGENT_LOCAL_DRAFTS")
    c.call("start", c.start, 403)
    monkeypatch.setenv("CEO_AGENT_LOCAL_DRAFTS", "1")
    c.call("start", c.start, 403, headers={"origin": "https://example.org"})
    c.call("start", {**c.start, "approved": True}, 422)
    c.call("start", {**c.start, "reviewer": c.p.ids["worker"]}, 403)
    c.call("start", {**c.start, "lead": c.p.ids["worker"]}, 403)
    c.call("start", {**c.start, "shared": "凭空补充的规则"}, 403)
    foreign = conversation(c.lab, name="ops")
    c.call("start", {**c.start, "session_id": foreign["session_id"]}, 403)
    assert not c.lab.db.list("planning_cases")
    initial = c.open()
    assert c.call("start", c.start) == initial
    c.call("start", {**c.start, "output": "document"}, 409)
    c.call("status", {"project_id": c.pid, "identity": c.people["design"]}, 403)


@pytest.mark.parametrize("phrase", [
    "我们能否讨论下怎么启动项目？", "先不要启动项目，只讨论", "启动项目，付款后发给客户",
    "帮我启动项目并直接改写业务文件", "启动项目并上线部署", "启动项目并给供应商发邮件",
    "请创建项目，帮我在仓库执行脚本", "启动项目，把结果推送到 GitHub",
    "分析这个数字", "启动项目，把结果发送至客户邮箱", "启动项目，先出计划，待批准再派工",
    "启动项目，把业务文件改成模板格式", "启动项目，本地出草稿，之后给供应商汇款",
    "启动项目，先把代码写回源文件", "请启动项目但先等我批准", "帮我做项目，代我对外发布",
    "分析项目进度", "启动项目，给供应商打款", "启动项目，电邮客户并修改客户台账",
])
def test_no_order_for_questions_or_high_impact_requests(chat, phrase):
    body = {**chat.start, **conversation(chat.lab, phrase + "。起草对账方案"), "experts": []}
    result = chat.call("start", body)
    assert result["stage"] == "NEEDS_OWNER" and not result["orders"]
    assert not chat.lab.db.list("planning_cases") and not chat.lab.db.list("tasks")
    assert chat.call("start", body) == result
    chat.lab.post(API + "messages/" + body["message_id"] + "/respond",
                  {"session_id": body["session_id"], "content": "绕过", "dedupe_key": "other",
                   "proposal": {"route": "project", "reason": "other", "payload": {
                       "title": "bypass", "goal": "x", "plan": {"complex": False}}}}, 409)


def test_no_automatic_approval_after_rejection_or_unsafe_expansion(chat):
    c = chat
    c.triage()
    c.answer(c.p.triage())
    proposal = c.propose()
    proposal["tasks"][0]["description"] = "请先把原始表格发给外部同事"
    result = c.answer(proposal)
    assert result["stage"] == "NEEDS_OWNER" and not result["orders"] and not result["next"]
    assert not c.lab.db.list("tasks")


def test_return_revises_once_and_independent_owner_referral_stops(chat):
    c = chat
    c.triage()
    c.answer(c.p.triage())
    c.answer(c.propose())
    result = c.answer(c.review(verdict="RETURN", reason="补充时区"))
    assert result["stage"] == "PROPOSE"
    proposal = c.propose()
    assert c.packet["context"]["return_reason"] == "补充时区"
    c.answer(proposal)
    result = c.answer(c.review(scope="NEEDS_OWNER", verdict="RETURN"))
    assert result["stage"] == "NEEDS_OWNER" and not result["orders"]
    assert not c.lab.db.list("tasks")


def test_unmetered_host_import_and_no_paid_retry_in_disguise(chat, monkeypatch):
    c = chat
    c.open()
    first = c.take("BASELINE")
    assert c.call("take", c.order) == first
    c.call("take", {**c.order, "identity": c.people["judge"]}, 403)
    c.answer(c.p.base)
    state = c.lab.db.get("planning_cases", c.pid)
    assert state["calls"][0]["usage"]["status"] == "UNAVAILABLE"
    assert state["calls"][0]["usage"]["input_tokens"] is None
    assert state["budget"]["unmeasured_reserved"] == first["reserved_tokens"]
    assert c.call("answer", c.reply)["receipt"] == c.state["receipt"]
    c.call("answer", {**c.reply, "trace_id": "conflict"}, 409)
    c.take("EXPLORE")
    c.answer(c.p.idea(), usage={"status": "OBSERVED", "input_tokens": 16, "output_tokens": 4,
                               "source_ref": "host-receipt-2"})
    assert c.lab.db.get("planning_cases", c.pid)["budget"]["tokens"] == 20
    c.take("ASSESS")
    monkeypatch.delenv("CEO_AGENT_LOCAL_DRAFTS")
    paused = c.call("answer", {**c.reply, "ticket": c.packet["ticket"], "trace_id": "last",
                              "answer": c.p.rating(c.packet)})
    assert paused["receipt"]["outcome"] == "DISABLED" and not paused["orders"]


def test_no_model_access_to_manual_owner_case_or_permissions(chat):
    c = chat
    c.p.baseline()
    s = c.p.view()["next"]
    c.call("take", {"project_id": c.p.pid, "identity": c.people["lead"], "kind": s["kind"], "key": s["key"]}, 403)
    c.triage()
    c.answer(c.p.triage())
    plan = c.propose()
    original = deepcopy(plan)
    plan["tasks"][0].update(charter={"tools": ["files"], "network": "host_policy"})
    body = {"project_id": c.pid, "identity": c.identity, "ticket": c.packet["ticket"],
            "trace_id": "unsafe", "answer": plan}
    c.state = c.call("answer", body)
    assert c.state["receipt"]["outcome"] == "INVALID"
    c.call("take", c.order, 409)
    assert not c.lab.db.list("tasks")
    c.take("PROPOSE")
    c.answer(original)
    assert c.state["stage"] == "REVIEW_PLAN"


def followup(chat, text):
    mid = chat.start["message_id"]
    msg = chat.lab.db.get("coordinator_messages", mid)
    chat.lab.post(API + "messages", {"session_id": msg["source_session_id"], "thread_id": msg["thread_id"],
                  "content": text, "dedupe_key": "next-" + mid}, 503)


def test_stale_requests_and_conflicting_identity_cannot_create_project(chat):
    c = chat
    for key in ("lead", "reviewer", "executor"):
        c.call("start", {**c.start, key: c.p.ids["ops"]}, 403)
    for excerpt in ("退款却按交易", "退款却按交易日"):
        changed = deepcopy(c.start)
        changed["experts"][0]["excerpt"] = excerpt
        c.call("start", changed, 403)
    assert not c.lab.db.get("coordinator_messages", c.start["message_id"]).get("response")
    c.lab.db.update("coordinator_messages", c.start["message_id"],
                    {"created_at": (now() - timedelta(days=3)).isoformat()})
    assert c.call("start", c.start)["stage"] == "NEEDS_OWNER"
    assert not c.lab.db.list("planning_cases")


@pytest.mark.parametrize("when", ["start", "review", "claim"])
def test_user_stop_prevents_dispatch_and_late_claims(chat, when):
    c = chat
    if when == "start":
        followup(c, "停止，不要开工")
        assert c.call("start", c.start)["stage"] == "NEEDS_OWNER"
        assert not c.lab.db.list("planning_cases")
        return
    c.triage()
    c.answer(c.p.triage())
    c.answer(c.propose())
    review = c.review()
    if when == "review":
        followup(c, "先暂停，不要执行")
        response = c.call("answer", {"identity": c.identity, "project_id": c.pid, "ticket": c.packet["ticket"],
                          "trace_id": "arrived-late", "answer": review})
        assert not response["receipt"]["accepted"]
        assert not c.lab.db.list("tasks")
    else:
        tid = c.answer(review)["orders"][0]["task_id"]
        followup(c, "先取消项目")
        c.lab.claim(tid, c.p.people["worker"], status=403)


def test_invite_cannot_swap_sources_and_nonparticipant_material_never_unseals(chat):
    c, p = chat, chat.p
    c.triage()
    for evidence, label in ((["brief"], "source1"), (["brief", "source1"], "source0")):
        note = p.triage("GAP", ("design",), evidence=evidence)
        note["invites"][0]["source"] = label
        c.state = c.call("answer", {"project_id": c.pid, "identity": c.identity, "ticket": c.packet["ticket"],
                           "trace_id": "ref-" + label, "answer": note})
        assert c.state["receipt"]["outcome"] == "INVALID"
        c.take("TRIAGE")
    note = p.triage("GAP", ("design",))
    note["invites"][0]["source"] = "source0"
    c.answer(note)
    c.take("FIRST", "design")
    c.answer({**draft(p, "control", "source0"), "blocking": True, "issue": "CEO"})
    first = c.reply
    w = c.take("DEBATE", "design")
    assert "退款却按交易日" not in str(w)
    c.answer({**challenge(p, w), "evidence": ["source0"]})
    c.answer(p.rating(c.take("ASSESS"), verdict="UNRESOLVED", explanation="必须由机主判断"))
    assert c.state["stage"] == "NEEDS_OWNER"
    assert set(c.call("answer", first)) == {"receipt"}
    assert p.view()["stage"] == "PROPOSE" and not c.lab.db.list("tasks")
    p.run("resolve", objection=first["ticket"], method="CEO", evidence=["brief"], rationale="只作草案")
    assert c.call("status", {"project_id": c.pid, "identity": c.people["lead"]})["stage"] == "PROPOSE"


def test_consumed_budget_does_not_return_an_unusable_next_step(chat):
    c = chat
    c.open()
    case = c.lab.db.get("planning_cases", c.pid)
    case["budget"]["requests"] = case["spec"]["budget"]["requests"]
    c.lab.db.put("planning_cases", case)
    status = c.call("status", {"project_id": c.pid, "identity": c.people["lead"]})
    assert status["stage"] == "NEEDS_OWNER" and not status["next"]


def test_secretary_transfer_after_reservation_can_only_reconcile(chat):
    c = chat
    c.open()
    w = c.take("BASELINE")
    c.lab.db.insert("settings", {"setting_id": "secretary-primary:" + c.pid, "epoch": 2, "kind": "external"})
    response = c.call("answer", {"project_id": c.pid, "identity": c.identity, "ticket": w["ticket"],
                      "trace_id": "receipt", "answer": c.p.base})
    assert set(response) == {"receipt"} and not response["receipt"]["accepted"]
    assert not c.lab.db.get("planning_cases", c.pid)["pending"]
    c.call("start", c.start, 403)


def test_rejected_content_settles_without_persisting_answer(chat, monkeypatch):
    from services.control_plane import host_common
    c = chat
    c.open()
    w = c.take("BASELINE")
    monkeypatch.setattr(host_common, "contains_secret", lambda item: "REJECT_THIS_SYNTHETIC_TEXT" in str(item))
    reply = c.call("answer", {"project_id": c.pid, "identity": c.identity, "ticket": w["ticket"],
                   "trace_id": "flagged", "answer": {**c.p.base, "summary": "REJECT_THIS_SYNTHETIC_TEXT"}})
    assert reply["receipt"]["outcome"] == "INVALID"
    case = c.lab.db.get("planning_cases", c.pid)
    assert not case["pending"] and "REJECT_THIS_SYNTHETIC_TEXT" not in str(case)


def test_single_message_intake_and_explainable_dispatch(chat):
    c = chat
    tid = c.lab.post(API + "threads", {"session_id": c.start["session_id"], "title": "开始"})["thread_id"]
    request = {"session_id": c.start["session_id"], "thread_id": tid, "content": GOAL, "dedupe_key": tid}
    saved = c.call("intake", request)
    assert saved["stage"] == "PREVIEW" and saved["message_id"]
    assert saved == c.call("intake", request)
    assert not c.lab.db.list("planning_cases")
    c.start.update(message_id=saved["message_id"])
    c.triage()
    assert [e["source"] for e in c.packet["context"]["pool"]] == ["source0", "source1"]
    c.answer(c.p.triage())
    c.answer(c.propose())
    result = c.answer(c.review())
    assert result["summary"]["baseline"] == c.p.base["summary"]
    assert c.call("intake", request)["project_id"] == c.pid
    work = c.lab.claim(result["orders"][0]["task_id"], c.p.people["worker"])
    assert "按依赖装配材料 dependency" in work["task_input"]["planning"]["handoff"]


def test_intake_pauses_risky_request_before_declaring_roles(chat):
    c = chat
    tid = c.lab.post(API + "threads", {"session_id": c.start["session_id"], "title": "取消"})["thread_id"]
    request = {"session_id": c.start["session_id"], "thread_id": tid,
               "content": "我想启动一个项目，把资料发给客户并收款", "dedupe_key": tid}
    assert c.call("intake", request)["stage"] == "NEEDS_OWNER"
    assert c.call("intake", request)["stage"] == "NEEDS_OWNER"
    assert not c.lab.db.list("planning_cases")


def dot_message(c):
    sid = c.start["session_id"]
    tid = c.lab.post(API + "threads", {"session_id": sid, "title": "新委托"})["thread_id"]
    return {"session_id": sid, "thread_id": tid, "content": GOAL, "dedupe_key": "dot-task-1",
            "dot": "Dashing dots"}


CONSULT = ("那针对我们上次的问题，这一回正式启动对账流程重新设计的专家会诊。"
           "先请专家独立分析，只做本地分析和设计草案，先不改动代码。"
           "起草对账方案，结算规则按自然日，退款却按交易日。")


@pytest.mark.parametrize("goal", [
    CONSULT,
    "请正式启动对账项目，必须召开专家会诊，只做本地草案。" + GOAL,
    "请正式启动对账项目，专家会诊不能跳过，只做本地草案。" + GOAL,
])
def test_explicit_local_panel_keeps_original_and_root_decision(chat, monkeypatch, goal):
    c = chat
    monkeypatch.setenv("CEO_AGENT_DOT_ROOT", "Dashing dots")
    request = {**dot_message(c), "content": goal}
    before = {**request, "content": "需要专家会诊，重新设计对账流程。", "dedupe_key": "first"}
    held = c.call("intake", before)
    assert held["stage"] == "NEEDS_OWNER"
    ready = c.call("intake", request)
    assert ready["stage"] == "PREVIEW" and ready == c.call("intake", request)
    assert c.call("intake", before) == held and not c.lab.db.list("planning_cases")
    c.start.update(message_id=ready["message_id"])
    for experts in ([], c.start["experts"][:1]):
        c.call("start", {**c.start, "experts": experts}, 422)
    assert not c.lab.db.list("planning_cases")
    c.triage()
    assert c.lab.db.get("projects", c.pid)["goal"] == goal
    assert "明示" in c.packet["instruction"]
    for invalid in (c.p.triage(), c.p.triage("GAP", ("design",))):
        for invite in invalid["invites"]:
            invite["source"] = "source0"
        msg = {"project_id": c.pid, "identity": c.identity, "ticket": c.packet["ticket"],
               "trace_id": "invalid-" + c.packet["ticket"], "from_dot": c.packet["return_to_dot"], "answer": invalid}
        c.state = c.call("answer", msg)
        assert c.state["receipt"]["outcome"] == "INVALID" and not c.state["orders"]
        c.take("TRIAGE")
    invite = c.p.triage("GAP", ("design", "ops"))
    for n, row in enumerate(invite["invites"]):
        row["source"] = f"source{n}"
    assert c.answer(invite, from_dot=c.packet["return_to_dot"])["stage"] == "FIRST"
    assert c.lab.db.get("planning_cases", c.pid)["panel"]["critical"]
    for i, who in enumerate(("design", "ops")):
        c.take("FIRST", who)
        c.answer(draft(c.p, who, f"source{i}"))
    for who in ("design", "ops"):
        w = c.take("DEBATE", who)
        c.answer({**challenge(c.p, w), "evidence": ["source0", "source1"]})
    for _ in range(2):
        c.answer(c.p.rating(c.take("ASSESS"), verdict="SURVIVES", explanation="有回退规则"))
    plan = c.propose()
    assert c.packet["return_to_dot"]["kind"] == "PROPOSE"
    assert c.answer(plan, from_dot=c.packet["return_to_dot"])["stage"] == "REVIEW_PLAN"
    assert not c.lab.db.list("tasks")
    done = c.answer(c.review())
    assert done["stage"] == "ACTIVE" and done["panel"]["outcome"] == "HELD"
    assert len(done["orders"]) == 2


@pytest.mark.parametrize("content", [
    "正式启动对账专家会诊，只做本地文稿。",
    "请正式启动展台专家会诊，仅做本地设计草案。",
    "结合最近一次用户访问，这一回正式启动展台重新设计的专家会诊，只做本地设计草案。",
])
def test_direct_consultation_preview_only(chat, content):
    request = dot_message(chat)
    request.pop("dot")
    request["content"] = content
    assert chat.call("intake", request)["stage"] == "PREVIEW"
    assert not chat.lab.db.list("planning_cases") and not chat.lab.db.list("tasks")


@pytest.mark.parametrize("content", [
    "希望专家会诊，只做本地草案。", "正式启动对账专家会诊。", "正式启动讨论，只做本地草案。",
    "能否正式启动专家会诊，只做本地草案？", "那下次再正式启动专家会诊，只做本地草案。",
    "先不要正式启动专家会诊，只做本地草案。", "如果正式启动专家会诊，只做本地草案。",
    "我想问，咱们正式启动专家会诊，只做本地草案吗", "请问，正式启动专家会诊只做本地草案合适吗",
    "他已正式启动专家会诊，只做本地草案。", "通知客户正式启动专家会诊，只做本地草案。",
    "正式启动专家会诊，只做本地草案，不要派单。", "正式启动专家会诊，只做本地草案，待确认再动手。",
    "请翻译“正式启动专家会诊，只做本地草案”。", "建议正式启动专家会诊，只做本地草案。",
    "正式启动专家会诊，只做本地草案，等我同意后再派单。", "正式启动专家会诊，只做本地草案，先不派单。",
    "正式启动专家会诊，只做本地草案，提交到仓库并上线。", "正式启动专家会诊，只做本地草案，付款。",
    "正式启动专家会诊，只做本地草案，再发给客户。", "正式启动专家会诊，只做本地草案，先不执行。",
    "正式启动专家会诊，只做本地草案，禁止派单。",
    "正式启动专家会诊，不只做本地草案，还要发到客户群。",
    "请启动对账项目，不仅限本地文稿，禁止下发。",
    "正式启动专家会诊，不只做本地草案。",
    "正式启动专家会诊，只做本地草案，发到客户群。",
    "正式启动专家会诊，只做本地草案，暂缓派单。",
    "正式启动专家会诊，只做本地草案，等我审批。",
    "请正式启动对账项目，禁止召开专家会诊。",
    "请启动对账项目，暂不召开专家会诊，只做本地草案。",
    "请启动对账项目，严禁发起专家会诊，只做本地草案。",
    "请正式启动展台专家会诊，只做本地草案，先不改动代码，后面照做。",
    "请正式启动展台专家会诊，只做本地草案，先不外发。",
    "请正式启动展台专家会诊，只做本地草案，先不改动代码。之后照做。",
    "请启动对账项目，专家会诊视情况再定，只做本地草案。",
    "请启动对账项目，专家会诊不需要，只做本地草案。",
    "请启动对账项目，必须召开专家会诊，随后取消专家会诊。",
    "请启动对账项目，只做本地草案，考虑是否召开专家会诊。",
    "正式启动专家会诊吗，只做本地草案。",
    "请正式启动专家会诊项目吗，只做本地草案。",
    "请正式启动对账项目，考虑召开专家会诊。",
    "客户正式启动专家会诊，只做本地草案。",
])
def test_panel_mention_does_not_grant_dispatch(chat, content):
    request = dot_message(chat)
    request.pop("dot")
    request["content"] = content
    result = chat.call("intake", request)
    assert result["stage"] == "NEEDS_OWNER" and not result["orders"]
    assert not chat.lab.db.list("planning_cases") and not chat.lab.db.list("tasks")


def test_cancel_safe_preflight_contains_no_history_and_rejects_disabled_planning(chat, monkeypatch):
    c = chat
    monkeypatch.setenv("CEO_AGENT_DOT_ROOT", "Dashing dots")
    info = c.call("info", {})
    assert info == {"dot": "Dashing dots", "mode": "LOCAL_DRAFT", "notice": "未经人工抽验",
                    "root_steps": ["TRIAGE", "PROPOSE"], "assurance": "LOCAL_MAPPING_NOT_AUTHENTICATED"}
    c.call("info", {"thread": "any"}, 422)
    assert not c.lab.db.list("planning_cases")
    monkeypatch.delenv("CEO_AGENT_PLANNING")
    c.call("info", {}, 403)
    c.call("intake", dot_message(c), 403)


def test_dot_entry_cannot_be_selected_by_name_or_bypassed_by_send(chat, monkeypatch):
    c = chat
    request = dot_message(c)
    c.call("intake", request, 403)
    monkeypatch.setenv("CEO_AGENT_DOT_ROOT", "Dashing dots")
    c.call("intake", {**request, "dot": "other"}, 403)
    c.call("intake", {**request, "dot": None}, 403)
    c.call("start", c.start, 403)
    assert not c.lab.db.list("planning_cases")
    ready = c.call("intake", request)
    assert ready == c.call("intake", request)
    c.call("intake", {**request, "content": GOAL + "已更改"}, 409)
    c.start.update(message_id=ready["message_id"])
    monkeypatch.delenv("CEO_AGENT_DOT_ROOT")
    c.call("start", c.start, 403)


def test_dot_decides_consultation_and_plan_before_independent_review(chat, monkeypatch):
    c = chat
    monkeypatch.setenv("CEO_AGENT_DOT_ROOT", "Dashing dots")
    request = dot_message(c)
    c.start.update(message_id=c.call("intake", request)["message_id"])
    c.triage()
    target = {"name": request["dot"], "request_ref": request["dedupe_key"]}
    assert c.packet["return_to_dot"] == {**target, "ticket": c.packet["ticket"], "kind": "TRIAGE"}
    assert c.state["root"]["assurance"] == "LOCAL_MAPPING_NOT_AUTHENTICATED"
    for kind in ("TRIAGE", "PROPOSE"):
        body = c.p.triage() if kind == "TRIAGE" else c.propose()
        target = {**target, "ticket": c.packet["ticket"], "kind": kind}
        assert c.packet["return_to_dot"] == target
        assert c.packet["instruction"].startswith("你是根协调者 Dot")
        assert "本地任务只转交" not in c.packet["instruction"]
        if kind == "PROPOSE":
            assert "直接描述交付" in c.packet["instruction"]
            assert "反事实" in c.packet["instruction"]
        msg = {"project_id": c.pid, "identity": c.identity, "ticket": c.packet["ticket"],
               "trace_id": "transport", "answer": body}
        c.call("answer", msg, 403)
        c.call("answer", {**msg, "from_dot": {**target, "request_ref": "other"}}, 403)
        assert c.call("take", c.order)["ticket"] == msg["ticket"]
        c.answer(body, from_dot=target, trace_id="dot-return-" + kind)
        assert not c.lab.db.list("tasks")
    review = c.review()
    assert "return_to_dot" not in c.packet
    c.answer({**review, "verdict": "RETURN", "reason": "补齐验收说明"})
    amended = c.propose()
    amended["tasks"][0]["acceptance"].append("逐单核对")
    c.call("answer", {"project_id": c.pid, "identity": c.identity, "ticket": c.packet["ticket"],
                      "trace_id": "stale", "answer": amended, "from_dot": target}, 403)
    c.answer(amended, from_dot=c.packet["return_to_dot"], trace_id="revised")
    response = c.answer(c.review())
    assert len(response["orders"]) == 2
    assert response["root"]["decisions"] == {"TRIAGE": "dot-return-TRIAGE", "PROPOSE": "revised"}
    monkeypatch.setenv("CEO_AGENT_DOT_ROOT", "other")
    assert c.call("status", {"identity": c.people["lead"], "project_id": c.pid})["stage"] == "NEEDS_OWNER"
    c.lab.claim(response["orders"][0]["task_id"], c.p.people["worker"], status=403)


@pytest.mark.parametrize("foreign", [False, True])
def test_preview_cannot_use_old_response_to_skip_review(chat, monkeypatch, foreign):
    c = chat
    initial = c.lab.db.list("projects")
    assert [p["project_id"] for p in initial] == [c.p.pid]
    monkeypatch.setenv("CEO_AGENT_DOT_ROOT", "Dashing dots")
    request = dot_message(c)
    msg = c.call("intake", request)["message_id"]
    sid = conversation(c.lab, name="ops")["session_id"] if foreign else request["session_id"]
    c.lab.post(API + "messages/" + msg + "/respond",
               {"session_id": sid, "content": "旧入口", "dedupe_key": "old",
                "proposal": {"route": "project", "reason": "old", "payload": {
                    "title": "original", "goal": GOAL, "plan": {"complex": False}}}}, 409)
    assert not c.lab.db.list("tasks") and c.lab.db.list("projects") == initial
    c.start.update(message_id=msg)
    assert c.open()["stage"] == "BASELINE"


def test_lost_take_after_expiry_discloses_only_the_pending_booking_for_settlement(chat, monkeypatch):
    c = chat
    c.open()
    c.take("BASELINE")
    c.answer(c.p.base)
    ticket = c.take("EXPLORE")["ticket"]
    monkeypatch.setattr("services.control_plane.planning.now", lambda: now() + timedelta(hours=3))
    state = c.call("status", {"project_id": c.pid, "identity": c.identity})
    assert state["next"] is None and state["pending"] == {
        "ticket": ticket, "kind": "EXPLORE", "actor": c.p.ids["lead"], "key": c.order["key"], "settle_only": True}
    response = c.call("answer", {"project_id": c.pid, "identity": c.identity, "ticket": ticket,
                      "trace_id": "late", "answer": c.p.idea()})
    assert response["receipt"]["outcome"] == "SEARCH_EXPIRED"
    assert not response["pending"] and response["next"]["kind"] == "TRIAGE"
    assert c.p.view()["budget"]["requests"] == 2


@pytest.mark.parametrize("kind", ["REFINE", "REPAIR"])
def test_revision_packet_supplies_exact_parent_and_rejects_fake_reference(chat, kind):
    c = chat
    c.open()
    c.take("BASELINE")
    c.answer(c.p.base)
    parent = c.take("EXPLORE")["ticket"]
    c.answer(c.p.idea())
    change = {"refine": True} if kind == "REFINE" else {"logic": 2, "repair_focus": "logic"}
    c.answer(c.p.rating(c.take("ASSESS"), **change))
    packet = c.take(kind)
    assert packet["reply_schema"]["properties"]["parents"]["items"]["enum"] == [parent]
    assert "parents=[]" in packet["instruction"]
    rejected = c.call("answer", {"project_id": c.pid, "identity": c.identity, "ticket": packet["ticket"],
                      "trace_id": "bad-parent", "answer": c.p.idea(parents=["context.idea"])})
    assert rejected["receipt"]["outcome"] == "INVALID"
    c.call("take", c.order, 409)
    c.state = rejected
    c.take(kind)
    assert c.answer(c.p.idea(parents=[]))["stage"] == "ASSESS"


def test_proposal_limits_task_directions_to_selected_ids_and_accounts_for_bad_answers(chat):
    c = chat
    c.triage()
    c.answer(c.p.triage())
    proposal = c.propose()
    field = c.packet["reply_schema"]["$defs"]["Step"]["properties"]["directions"]
    assert field["items"]["enum"] == sorted(c.packet["context"]["selected"])
    assert "directions=[]" in c.packet["instruction"]
    proposal["tasks"][0]["directions"] = ["在这里写步骤"]
    refused = c.call("answer", {"project_id": c.pid, "identity": c.identity, "ticket": c.packet["ticket"],
                               "trace_id": "bad-direction", "answer": proposal})
    assert refused["receipt"]["outcome"] == "INVALID" and not refused["orders"] and not refused["pending"]
    c.state = refused
    updated = c.propose()
    assert c.packet["ticket"] != refused["receipt"]["ticket"]
    assert c.answer(updated)["stage"] == "REVIEW_PLAN"
    assert not c.lab.db.list("tasks")


def test_counterfactual_must_not_issue_a_destructive_instruction(chat):
    c = chat
    c.triage()
    c.answer(c.p.triage())
    unsafe = c.propose()
    unsafe["tasks"][0]["acceptance"] = ["删除另一馆申请，证明本地记录不变"]
    assert c.answer(unsafe)["stage"] == "NEEDS_OWNER"
    assert not c.lab.db.list("tasks")
    c.call("take", c.order, 403)


@pytest.mark.parametrize("change", [False, True])
def test_owner_only_experiment_is_bound_to_objection_and_visible_to_both_reviewers(chat, change):
    c, p = chat, chat.p
    request = dot_message(c)
    request.pop("dot")
    c.start.update(message_id=c.call("intake", request)["message_id"])
    c.triage()
    note = p.triage("GAP", ("design",))
    note["invites"][0]["source"] = "source0"
    c.answer(note)
    c.take("FIRST", "design")
    c.answer(draft(p, "first", "source0"))
    packet = c.take("DEBATE", "design")
    rid = packet["ticket"]
    c.answer({**challenge(p, packet), "evidence": ["source0"], "blocking": True, "issue": "TEST"})
    c.answer(p.rating(c.take("ASSESS"), verdict="UNRESOLVED", explanation="需要验证日界线"))
    assert c.state["stage"] == "NEEDS_OWNER" and not c.state["orders"]
    pending, = c.state["objections"]
    assert pending["id"] == rid and pending["issue"] == "TEST" and pending["reopen"] and pending["detail"]
    summary = "合成退款23点59分发起、次日0点1分入账，复算两个自然日与一个交易日。"
    proof = {"kind": "EXPERIMENT", "id": "run-1", "summary": summary,
             "version": fingerprint([c.pid, rid, "run-1", summary])}
    body = {"objection": rid, "method": "EXPERIMENT", "evidence": ["source0", "run-1"],
            "rationale": "按自然日展示并保留交易日索引", "experiment": proof}
    c.call("resolve", body, 404)
    for bad in ({"kind": "FACT"}, {"summary": "篡改内容"}, {"version": fingerprint(["other", rid, "run-1", summary])},
                {"version": fingerprint([c.pid, "foreign", "run-1", summary])}, {"id": "source0"}):
        with pytest.raises(HTTPException):
            p.run("resolve", **{**body, "experiment": {**proof, **bad}})
    assert p.view()["unresolved"] == [rid]
    assert not c.lab.db.list("tasks")
    if change:
        case = c.lab.db.get("planning_cases", c.pid)
        case["stage"] = "CHANGE_DRAFT"
        c.lab.db.put("planning_cases", case)
        with pytest.raises(HTTPException):
            p.run("resolve", **body)
        assert "resolution" not in c.lab.db.get("planning_cases", c.pid)["blockers"][0]
        return
    assert p.run("resolve", **body)["remaining"] == []
    with pytest.raises(HTTPException):
        p.run("resolve", **body)
    c.state = c.call("status", {"project_id": c.pid, "identity": c.people["lead"]})
    assert not c.state["objections"] and not c.state["orders"]
    proposal = c.propose()
    assert c.packet["context"]["panel"]["objections"][0]["resolution"]["experiment"] == proof
    assert c.packet["materials"][-1] == proof
    proposal["evidence"].append(proof["id"])
    c.answer(proposal)
    review = c.review()
    assert c.packet["context"]["objections"][0]["resolution"]["experiment"] == proof
    assert c.packet["materials"][-1] == proof
    review["evidence"].append(proof["id"])
    assert not c.lab.db.list("tasks")
    assert len(c.answer(review)["orders"]) == 2
    for response in (c.state, c.call("intake", request), c.call("start", c.start)):
        assert summary not in str(response)
        assert response["summary"]["resolution"][0]["resolution"]["experiment"]["version"] == proof["version"]
    assert c.lab.db.get("planning_cases", c.pid)["blockers"][0]["resolution"]["experiment"] == proof


def test_owner_can_reject_a_held_proposal_but_cannot_unlock_or_skip_review(chat):
    c = chat
    c.triage()
    c.answer(c.p.triage())
    proposal = c.propose()
    proposal["tasks"][0]["acceptance"] = ["比较队伍清空所需分钟数"]
    denied = c.answer(proposal)
    assert denied["stage"] == "NEEDS_OWNER" and not c.p.view()["next"]
    version = denied["returnable_proposal"]
    reason = "仅比较等候时间和每分钟剩余人数"
    c.call("return", {"decision": version, "reason": reason}, 404)
    for action, args in (("approve", {"decision": version}), ("return", {"decision": "old", "reason": reason})):
        with pytest.raises(HTTPException):
            c.p.run(action, **args)
    assert not c.lab.db.list("tasks")
    for attempt in (1, 2):
        assert c.p.run("return", decision=version, reason=reason)["stage"] == "PROPOSE"
        with pytest.raises(HTTPException):
            c.p.run("return", decision=version, reason=reason)
        c.state = c.call("status", {"project_id": c.pid, "identity": c.people["lead"]})
        assert c.state["returnable_proposal"] is None
        revised = c.propose()
        assert c.packet["context"]["return_reason"] == reason
        if attempt == 1:
            again = c.answer(proposal)
            assert again["stage"] == "NEEDS_OWNER" and again["returnable_proposal"] != version
            version = again["returnable_proposal"]
        else:
            assert c.answer(revised)["stage"] == "REVIEW_PLAN"
    assert not c.lab.db.list("tasks")
    assert c.answer(c.review())["orders"]


@pytest.mark.parametrize("cosmetic", [False, True])
def test_owner_rejection_blocks_reissued_work_and_reaches_independent_reviewer(chat, cosmetic):
    c = chat
    c.triage()
    c.answer(c.p.triage())
    c.answer(c.propose())
    held = c.answer(c.review(scope="NEEDS_OWNER", verdict="RETURN", reason="缺少时区口径"))
    reasons = ["补充按北京时区验收", "仍未修改验收标准"]
    for i, reason in enumerate(reasons):
        assert held["stage"] == "NEEDS_OWNER" and held["returnable_proposal"]
        c.p.run("return", decision=held["returnable_proposal"], reason=reason)
        c.state = c.call("status", {"project_id": c.pid, "identity": c.people["lead"]})
        proposal = c.propose()
        if i == 0:
            if cosmetic:
                proposal["tasks"][0]["description"] += "　"
                proposal["expected_gain"] = "换个说法"
            held = c.answer(proposal)
            assert held["stage"] == "NEEDS_OWNER" and not held["next"] and not held["orders"]
            assert not c.p.view()["next"] and not c.lab.db.list("tasks")
    proposal["tasks"][0]["acceptance"] = ["有按北京时间计算的跨日样例"]
    assert c.answer(proposal)["stage"] == "REVIEW_PLAN"
    review = c.review()
    assert c.packet["context"]["owner_returns"] == reasons
    assert not c.lab.db.list("tasks")
    assert c.answer(review)["orders"]


@pytest.mark.parametrize("other", ["distinct", "删除业务文件"])
def test_proposal_identifies_mechanisms_outside_automatic_scope(chat, other):
    c = chat
    c.open()
    c.take("BASELINE")
    c.answer(c.p.base)
    rid = c.take("EXPLORE")["ticket"]
    c.answer(c.p.idea("清空生产队列"))
    c.answer(c.p.rating(c.take("ASSESS")))
    c.take("EXPLORE")
    c.answer(c.p.idea(other))
    c.answer(c.p.rating(c.take("ASSESS")))
    c.take("TRIAGE")
    c.answer(c.p.triage())
    proposal = c.propose()
    field = c.packet["reply_schema"]["$defs"]["Step"]["properties"]["directions"]
    if other == "distinct":
        assert c.packet["context"]["blocked_directions"] == [rid]
        assert field["items"]["enum"] == sorted(set(c.packet["context"]["selected"]) - {rid})
    else:
        assert set(c.packet["context"]["blocked_directions"]) == set(c.packet["context"]["selected"])
        assert field["maxItems"] == 0
    assert c.answer(proposal)["stage"] == "NEEDS_OWNER"
    version = c.state["returnable_proposal"]
    followup(c, "请停止项目")
    stopped = c.call("status", {"project_id": c.pid, "identity": c.people["lead"]})
    assert not stopped["returnable_proposal"]
    with pytest.raises(HTTPException):
        c.p.run("return", decision=version, reason="重新提案")
    assert not c.lab.db.list("tasks")


@pytest.fixture
def intent_request(chat):
    request = dot_message(chat)
    request.pop("dot")
    before = {table: chat.lab.db.list(table) for table in ("projects", "planning_cases", "tasks")}
    yield request
    for table, rows in before.items():
        assert chat.lab.db.list(table) == rows


@pytest.mark.parametrize("content", [
    "那我们沿用之前的设置，接下来正式启动小程序前端重新设计的全量专家会诊。先独立分析，再互相质疑。"
    "只做本地分析和设计草案，先不要改代码，关键方向由我参与决策。",
    "背景已说明。请发起展台方案设计，仅限本地设计草案。",
    "先沿用上次的要求，接下来启动票价研究分析，只做本地分析。",
    "请启动项目，仅限本地草案，不外发。",
    "请启动项目，只做本地草案，不外发、不部署，不修改业务文件。",
    "审批已通过，请启动方案设计，仅限本地草案。",
    "请启动项目，方案要包含合成数据示例。",
    "我需要你拉起一个专家会诊，只做本地分析。",
    "请启动一个项目",
])
def test_intent_preview_preserves_original_without_effects(chat, intent_request, content):
    request = {**intent_request, "content": content}
    result = chat.call("intake", request)
    assert result["stage"] == "PREVIEW"
    assert chat.call("intake", request) == result
    assert chat.lab.db.get("coordinator_messages", result["message_id"])["content"] == content


@pytest.mark.parametrize("content, code", [
    ("请正式启动展台专家会诊，只做本地草案，先不改动代码。审完直接修改现有代码。", "RISK_ACTION"),
    ("请正式启动展台专家会诊，只做本地草案，先不改动代码。之后按原样操作。", "RISK_ACTION"),
    ("请正式启动展台专家会诊，只做本地草案，先不改动代码。起草说明后修改现有代码。", "RISK_ACTION"),
    ("请正式启动展台专家会诊，只做本地草案，先不改动代码。分析完立刻把代码改掉。", "RISK_ACTION"),
    ("请正式启动展台专家会诊，只做本地草案，先不改动代码。撰写完把配置更新。", "RISK_ACTION"),
    ("请正式启动展台专家会诊，只做本地草案，先不改动代码。整理完把源文件替换。", "RISK_ACTION"),
    ("请正式启动展台专家会诊，只做本地草案，先不改动代码。分析完把源码重写。", "RISK_ACTION"),
    ("小程序前端的方案设计，仅限本地草案。", "START_UNCLEAR"),
    ("请启动小程序，只做本地草案。", "TASK_UNCLEAR"),
    ("请启动票价研究分析。", "SCOPE_UNCLEAR"),
    ("请启动票价研究分析，不要只做本地草案。", "SCOPE_UNCLEAR"),
    ("请启动票价研究分析，不仅限本地草案。", "SCOPE_UNCLEAR"),
    ("请启动票价研究分析，只做本地和。", "SCOPE_UNCLEAR"),
    ("如获批准，正式启动专家会诊，只做本地草案。", "ON_HOLD"),
    ("获批后，请启动项目，先做本地草案。", "ON_HOLD"),
    ("明天，正式启动专家会诊，只做本地草案。", "NOT_DIRECTIVE"),
    ("他让我转告你，请启动方案设计，只做本地草案。", "NOT_DIRECTIVE"),
    ("你觉得，正式启动票价研究分析，只做本地分析，怎么样", "NOT_DIRECTIVE"),
    ("请发起专家会诊，只做本地草案，不部署，随后提交 Git 并直接改代码。", "RISK_ACTION"),
    ("请启动项目，不部署，但直接改代码。", "RISK_ACTION"),
    ("请启动项目，仅限本地草案，发到客户群。", "RISK_ACTION"),
    ("请发起专家会诊，只做本地草案，禁止派单。", "ON_HOLD"),
    ("请启动项目，先不启动会诊。", "ON_HOLD"),
    ("请启动项目，先不外发，后面照做。", "RISK_ACTION"),
    ("请问项目进度如何？", "NOT_DIRECTIVE"),
    ("请翻译“正式启动专家会诊，只做本地草案”。", "NOT_DIRECTIVE"),
    ("如果条件允许，正式启动研究分析，仅限本地草案。", "NOT_DIRECTIVE"),
    ("请启动项目，等我确认后再开始。", "ON_HOLD"),
    ("先不要正式启动专家会诊，只做本地草案。", "ON_HOLD"),
    ("请启动项目，仅限本地草案，不外发，但请发给客户。", "RISK_ACTION"),
    ("请启动项目，不部署，改为上传文件。", "RISK_ACTION"),
    ("请启动项目，不是不外发。", "RISK_ACTION"),
    ("请启动项目，不外发就部署。", "RISK_ACTION"),
    ("请启动项目，先不外发，明天再发给客户。", "RISK_ACTION"),
])
def test_intent_explains_hold_and_replays_without_echo(chat, intent_request, content, code):
    request = {**intent_request, "content": content}
    result = chat.call("intake", request)
    assert result["stage"] == "NEEDS_OWNER" and result["orders"] == [] and result["next"] is None
    assert result["reason_code"] == code and result["reason"] and content not in str(result)
    assert request["thread_id"] not in str(result) and result["notice"] == "未经人工抽验"
    assert chat.call("intake", request) == result
    chat.call("intake", {**request, "content": GOAL}, 409)


@pytest.mark.parametrize("code", ["EXPIRED", "SUPERSEDED", "RISK_TITLE"])
def test_intent_rechecked_at_start_and_replayed(chat, intent_request, monkeypatch, code):
    request = intent_request
    request["content"] = "请启动结算方案设计，只做本地分析和草案，不外发。起草对账方案，结算规则按自然日，退款却按交易日。"
    ready = chat.call("intake", request)
    assert ready["stage"] == "PREVIEW"
    chat.start.update(message_id=ready["message_id"])
    if code == "EXPIRED":
        created = now()
        chat.lab.db.update("coordinator_messages", ready["message_id"], {"created_at": created.isoformat()})
        monkeypatch.setattr("services.control_plane.planning.drafts.now", lambda: created + timedelta(hours=2))
    elif code == "SUPERSEDED":
        followup(chat, "撤回上条请求")
    else:
        chat.start["title"] = "不部署"
    held = chat.call("start", chat.start)
    assert held["reason_code"] == code and held["stage"] == "NEEDS_OWNER"
    assert held == chat.call("start", chat.start) == chat.call("intake", request)


def test_intent_legacy_hold_does_not_reopen(chat, intent_request):
    intent_request["content"] = "请启动项目，等我确认。"
    chat.call("intake", intent_request)
    old = next(row for row in chat.lab.db.list("coordinator_messages")
               if row["thread_id"] == intent_request["thread_id"] and row["role"] == "user")
    assert old["response"]["route"] == "direct_answer" and old["draft_hold"]
    old.pop("draft_hold_code", None)
    chat.lab.db.put("coordinator_messages", old)
    result = chat.call("intake", intent_request)
    assert result == {"stage": "NEEDS_OWNER", "reason": "请先明确启动意图及仅限本地草案的范围。",
                      "orders": [], "next": None, "notice": "未经人工抽验"}
    chat.call("intake", {**intent_request, "content": GOAL}, 409)


@pytest.mark.parametrize("content, code", [
    ("待批准后，正式启动专家会诊，只做本地草案。", "ON_HOLD"),
    ("请启动项目，不部署，随后提交 Git。", "RISK_ACTION"),
])
def test_intent_start_without_preview_keeps_veto(chat, content, code):
    start = {**chat.start, **conversation(chat.lab, content)}
    held = chat.call("start", start)
    assert held["stage"] == "NEEDS_OWNER" and held["reason_code"] == code
    assert chat.call("start", start) == held and not chat.lab.db.list("planning_cases")
    chat.call("start", {**start, "title": "换个标题"}, 409)


_DOC_FIVE = "覆盖关键约束检查、决策版本与冲突、跨任务隔离、证据绑定、接手差异核对。"


@pytest.mark.parametrize("text,held", [
    ("覆盖五项能力", False),
    (_DOC_FIVE, False),
    ("本地草案覆盖五项能力：关键约束检查、决策版本与冲突提醒、任务隔离、证据绑定、接手核对。", False),
    ("验收清单覆盖三种边界场景", False),
    ("覆盖五项能力，形成验收矩阵", False),
    ("覆盖五项能力并覆盖配置文件", True),
    ("覆盖五项能力；覆盖配置文件", True),
    ("覆盖业务文件", True),
    ("覆盖文档", True),
    ("覆盖旧结论", True),
    ("覆盖五项能力.json", True),
    (r"覆盖五项能力；重写 C:\work\config.toml", True),
    ("覆盖五项能力；改写 ./settings.ini", True),
    ("覆盖五项能力，然后联网取回结果", True),
    ("覆盖五项能力；调用外部 API", True),
    ("覆盖五项能力；curl example.org", True),
    ("覆盖五项能力，上传验收清单", True),
    ("覆盖五项能力；发布到外部渠道", True),
    ("覆盖未知业务对象", True),
    ("用脚本覆盖五项能力", True),
])
def test_doc_coverage_rule_is_bounded_to_proposal_clauses(text, held):
    from services.control_plane.planning import drafts

    assert drafts.proposal_has_risk(text) is held
    # The startup veto itself stays exactly as strict as before.
    assert drafts.RISK.search(drafts.text(text))


@pytest.mark.parametrize("acceptance,stage", [
    (_DOC_FIVE, "REVIEW_PLAN"),
    ("验收清单覆盖三种边界场景", "REVIEW_PLAN"),
    ("覆盖五项能力并覆盖配置文件", "NEEDS_OWNER"),
    (r"覆盖五项能力；重写 C:\work\config.toml", "NEEDS_OWNER"),
])
def test_doc_coverage_proposal_never_bypasses_independent_review(chat, acceptance, stage):
    chat.triage()
    chat.answer(chat.p.triage())
    proposal = chat.propose()
    proposal["tasks"][0]["acceptance"] = [acceptance]
    outcome = chat.answer(proposal)
    assert outcome["stage"] == stage
    assert not outcome["orders"] and not chat.lab.db.list("tasks")
    if stage == "REVIEW_PLAN":
        case = chat.lab.db.get("planning_cases", chat.pid)
        from services.control_plane.planning.delivery import checked
        plan = checked(chat.lab.db, case)["plan"]
        assert all(t["charter"]["tools"] == ["text"] and t["charter"]["network"] == "deny" for t in plan["tasks"])


def test_document_mechanism_not_blocklisted_but_overwrite_is(chat):
    chat.open()
    chat.take("BASELINE")
    chat.answer(chat.p.base)
    good = chat.take("EXPLORE")["ticket"]
    chat.answer({**chat.p.idea("documentation-coverage"), "mechanism": "验收清单覆盖三种边界场景"})
    chat.answer(chat.p.rating(chat.take("ASSESS")))
    bad = chat.take("EXPLORE")["ticket"]
    chat.answer({**chat.p.idea("filesystem-overwrite"), "mechanism": "覆盖配置文件"})
    chat.answer(chat.p.rating(chat.take("ASSESS")))
    chat.take("TRIAGE")
    chat.answer(chat.p.triage())
    proposal = chat.propose()
    assert bad in chat.packet["context"]["blocked_directions"]
    assert good not in chat.packet["context"]["blocked_directions"]
    for task in proposal["tasks"]:
        task["directions"] = [good]
    assert chat.answer(proposal)["stage"] == "REVIEW_PLAN"


def test_doc_coverage_does_not_weaken_startup_intent_veto(chat, intent_request):
    result = chat.call("intake", {**intent_request, "content": "请启动本地分析项目，覆盖五项能力。"})
    assert result["stage"] == "NEEDS_OWNER" and result["reason_code"] == "RISK_ACTION"


def test_doc_coverage_cannot_excuse_write_in_another_field(chat):
    chat.triage()
    chat.answer(chat.p.triage())
    proposal = chat.propose()
    proposal["tasks"][0]["title"] = "覆盖五项能力"
    proposal["tasks"][0]["description"] = "重写配置"
    outcome = chat.answer(proposal)
    assert outcome["stage"] == "NEEDS_OWNER"
    assert not outcome["orders"] and not chat.lab.db.list("tasks")
