"""Synthetic design seats and local Store only. Never contact a desktop or provider."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from services.control_plane import local_workbench, native_planning, planning
from services.control_plane.host_common import fingerprint
from services.control_plane.native_team import Controller
from services.control_plane.planning import engineering
from services.control_plane.planning.contracts import ImportedUsage
from tests.addendum.conftest import lab
from tests.addendum.plan_case import Pilot
from tests.addendum.test_native_renewal import plan


@pytest.fixture
def iteration(lab, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_PLANNING", "1")
    p = Pilot(lab, panel_policy="EVIDENCE_V2")
    p.db = lab.db
    p.pid = engineering.register(p.db, key="design", goal="Offline edition")["project_id"]
    engineering.revise(p.db, p.pid, 1, "Shared scope")
    p.spec["executors"] = [p.ids["developer"], p.ids["worker"]]
    for seat in p.spec["experts"]:
        seat["sources"] = ["brief", "rule", "test"]
    engineering.begin(p.db, p.pid, p.ids["lead"], 2, p.spec)
    state = p.db.get("planning_cases", p.pid)
    state["engineering"]["iteration"] = {"id": "round-2", "peer_policy": "DESIGN_V1"}
    state["authorization"] = planning.engineering_grant(state)
    p.db.put("planning_cases", state, expected_version=state["version"])
    p.do("BASELINE", p.base)
    return p


def start(p):
    p.do("TRIAGE", p.triage("CONFLICT", ("design", "ops")))


def draft(role):
    if role == "design":
        return dict(design=dict(solution="规则编辑器用版本对照表显示修改前后的差异", contract="以规则号和版本号请求差异条目",
                   alternative="改用整页覆盖保存", tradeoff="逐条呈现需要排序但能避免漏看修改", basis="佣金按版本变化影响历史条目",
                   dependency="需要后端提供不可变版本号", risk="并发编辑覆盖新内容", mitigation="检测版本冲突保留草稿",
                   validation="两台设备修改同一条目应提示冲突"), evidence=["rule"])
    return dict(design=dict(solution="保存服务按规则标识和版本构造只追加的变更日志", contract="接收变更事件返回单调递增的版本号",
               no_alternative_reason="必须保留每次变更用于离线恢复", tradeoff="增加日志存储换取历史可恢复",
               basis="漏传历史变更会导致回放不完整", dependency="依赖本地事务支持", risk="重试写入重复事件",
               mitigation="事件标识设置唯一约束", validation="重放同一请求两次版本仅增加一次"), evidence=["test"])


def challenge(work):
    return dict(target=work["context"]["target"], challenge="同版发生两次写入时哪一次保留？",
                condition="客户端同时提交冲突版本", expected="返回版本冲突并保留两份编辑内容",
                test="用两个窗口并行交换请求顺序", evidence=["brief"])


def revise(work):
    context = work["context"]
    reply = draft(context["role"])
    reply["design"]["mitigation"] += "，并向发起方返回冲突状态及原始版本号"
    return dict(**reply, question=context["question_id"], response="保留在先版本并返回冲突，冲突方可对照修改")


def test_independent_seats_need_distinct_specialties(iteration):
    p = iteration
    state = p.db.get("planning_cases", p.pid)
    state["spec"]["experts"][1]["role"] = "ＤＥＳＩＧＮ "
    state["authorization"] = planning.engineering_grant(state)
    p.db.put("planning_cases", state, expected_version=state["version"])
    assert not p.finish(p.book("TRIAGE"), p.triage("CONFLICT", ("design", "ops")))["accepted"]


@pytest.mark.parametrize("slot", ["need", "question"])
def test_first_prompt_may_not_include_another_specialtys_focus(iteration, slot):
    p = iteration
    triage = p.triage("CONFLICT", ("design", "ops"))
    target = triage if slot == "question" else triage["invites"][0]
    target[slot] = "考虑回放显示漏传这一点"
    assert not p.finish(p.book("TRIAGE"), triage)["accepted"]


def test_round_policy_cannot_be_grafted_onto_old_authorization(iteration):
    state = iteration.db.get("planning_cases", iteration.pid)
    prior = state["authorization"]
    del state["engineering"]["iteration"]
    assert planning.engineering_grant(state) != prior


def test_a_rewritten_row_cannot_replace_a_sealed_answer(iteration, monkeypatch):
    p = iteration
    start(p)
    rid = p.do("FIRST", draft("design"), "design")["ticket"]
    state = p.db.get("planning_cases", p.pid)
    record = p.db.get("planning_records", rid)
    record["answer"]["design"]["contract"] = "different version"
    record["stamp"] = fingerprint(record["answer"])
    read = p.db.get
    monkeypatch.setattr(p.db, "get", lambda t, k: record if (t, k) == ("planning_records", rid) else read(t, k))
    with pytest.raises(HTTPException):
        planning.original(p.db, state, rid)


def test_mandatory_seats_no_skip_no_absence(iteration):
    p = iteration
    for answer in [p.triage(), p.triage("GAP", ("design",))]:
        assert p.finish(p.book("TRIAGE"), answer)["outcome"] == "INVALID"
    start(p)
    with pytest.raises(HTTPException):
        p.run("unavailable", actor=p.ids["design"], reason="busy")
    assert p.view()["stage"] == "FIRST"


def test_shared_brief_and_legitimate_test_environment_design(iteration):
    p = iteration
    p.do("TRIAGE", p.triage("GAP", invites=[dict(actor=p.ids[r], source="brief", need="离线版本设计")
                                            for r in ("design", "ops")]))
    answer = draft("design")
    answer["evidence"] = ["brief"]
    answer["design"]["solution"] = "仅测试环境显示左右两列版本差异，生产环境采用单列折叠"
    p.do("FIRST", answer, "design")


@pytest.mark.parametrize("bad", ["no_grant", "mismatched_sources"])
def test_no_implicit_upgrade_of_sharing(iteration, bad):
    p = iteration
    state = p.db.get("planning_cases", p.pid)
    if bad == "no_grant":
        state["engineering"]["iteration"].pop("peer_policy")
    else:
        state["spec"]["experts"][1]["sources"].remove("rule")
    p.db.put("planning_cases", state, expected_version=state["version"])
    assert not p.finish(p.book("TRIAGE"), p.triage("CONFLICT", ("design", "ops")))["accepted"]


def test_sealed_materials_substance_and_replay(iteration):
    p = iteration
    start(p)
    for changes in [dict(solution="TODO"), dict(solution="仅执行测试并输出测试报告"),
                    dict(alternative=None), dict(tradeoff="改用整页覆盖保存")]:
        first = draft("design")
        first["design"].update(changes)
        assert p.finish(p.book("FIRST", "design"), first)["outcome"] == "INVALID"
    assert not p.finish(p.book("FIRST", "design"), dict(draft("design"), evidence=["lead_only"]))["accepted"]
    first = p.do("FIRST", draft("design"), "design")
    other = p.book("FIRST", "ops")
    assert "规则编辑器" not in str(other) and "SENSITIVE_LEAD_NOTE" not in str(other)
    assert first["ticket"] not in str(other) and "input" not in other
    assert not p.finish(other, dict(draft("design"), evidence=["test"]))["accepted"]
    p.do("FIRST", draft("ops"), "ops")
    ticket = p.book("DEBATE", "design")
    assert "变更日志" in str(ticket) and p.ids["ops"] not in str(ticket)
    assert not p.finish(ticket, dict(challenge(ticket), target="other"))["accepted"]
    assert not p.db.list("tasks")


def test_anonymous_projection_refuses_known_identities_and_private_quotes(iteration):
    p = iteration
    triage = p.triage("CONFLICT", ("design", "ops"), question="SENSITIVE_LEAD_NOTE")
    assert not p.finish(p.book("TRIAGE"), triage)["accepted"]
    start(p)
    for value in (p.ids["design"], "session-ops"):
        leaked = draft("design")
        leaked["design"]["solution"] += value
        assert not p.finish(p.book("FIRST", "design"), leaked)["accepted"]
    assert p.view()["stage"] == "FIRST" and not p.view()["cards"]


def test_material_rights_do_not_expand_to_peers_after_sealing(iteration):
    p = iteration
    start(p)
    for role in ("design", "ops"):
        p.do("FIRST", draft(role), role)
    state = p.db.get("planning_cases", p.pid)
    state["spec"]["experts"][0]["sources"].remove("test")
    p.db.put("planning_cases", state, expected_version=state["version"])
    with pytest.raises(HTTPException):
        p.book("DEBATE", "design")


def test_return_to_author_and_objection_gate(iteration):
    p = iteration
    start(p)
    for role in ("design", "ops"):
        p.do("FIRST", draft(role), role)
    for role in ("design", "ops"):
        work = p.book("DEBATE", role)
        reply = challenge(work)
        if role == "design":
            reply.update(blocking=True, issue="CEO", reopen="选择冲突优先级")
        assert p.finish(work, reply)["accepted"]
    with pytest.raises(HTTPException):
        p.book("DEBATE", "ops")
    for bad in ("unchanged", "wrong_question", "placeholder"):
        work = p.book("DEBATE", "design")
        answer = revise(work)
        if bad == "unchanged":
            answer.update(draft("design"))
        elif bad == "wrong_question":
            answer["question"] = "unrelated"
        else:
            answer["response"] = "待补充"
        assert not p.finish(work, answer)["accepted"]
    for role in ("design", "ops"):
        work = p.book("DEBATE", role)
        assert p.finish(work, revise(work))["accepted"]
    work = p.book("ASSESS")
    decisions = {k: dict(action="ADOPT", reason="保留冲突信息且能回查版本") for k in work["context"]["designs"]}
    assert p.finish(work, dict(decisions=decisions, evidence=["brief"]))["accepted"]
    assert p.view()["unresolved"] and not p.view()["next"]
    with pytest.raises(HTTPException):
        p.book("PROPOSE")
    assert not p.db.list("tasks")


def test_native_design_to_independent_review(iteration, monkeypatch):
    p = iteration
    state = p.db.get("planning_cases", p.pid)
    users = [p.people[k] for k in ("lead", "developer", "worker", "judge", "design", "ops")]
    actors = [u["capability_id"] for u in users]
    members = [u["declaration"] for u in users]
    monkeypatch.setattr(local_workbench, "RUNNING_BUILD", "b" * 40)
    team = SimpleNamespace(pid=p.pid, launch_ref="test-round", build=local_workbench.RUNNING_BUILD,
        seat_verifier=Controller.seat_verifier,
        instance=local_workbench.identify(p.db), actors=actors, root="session-lead", live=lambda: True)
    state["engineering"]["succession"] = {
        "digest": "a" * 64, "project_id": p.pid, "launch_ref": team.launch_ref, "build": team.build,
        "instance": team.instance, "actors": actors, "replacement": fingerprint(state["spec"]),
        "roles": [dict(actor=a, declaration=fingerprint(d)) for a, d in zip(actors, members)]}
    state["authorization"] = planning.engineering_grant(state)
    p.db.put("planning_cases", state, expected_version=state["version"])

    def turn(thread, work):
        context = work["context"]
        if work["kind"] == "REVIEW_PLAN":
            assert thread == "session-judge" and "原作者" in work["json"] and "冲突状态" in str(context)
            assert context["designs"] == selected
            timeline = context["design_records"]
            assert returned in timeline and "导出冲突副本" not in str(timeline[returned])
            assert any(returned in r["original"].get("decisions", {}) for r in timeline.values())
            for rid, design in selected.items():
                assert timeline[rid]["role"] == design["role"]
                assert timeline[rid]["original"]["design"] == design["design"]
                assert timeline[timeline[rid]["question_id"]]["role"] != design["role"]
                assert timeline[timeline[rid]["draft_id"]]["role"] == design["role"]
            answer = dict(proposal=context["proposal"], verdict="ACCEPT", originals_verified=True,
                          boundary_verified=True, budget_verified=True, evidence=["brief"], reason="核对设计及边界")
        else:
            assert thread == "session-" + context["role"]
            assert "reply_schema" in work and "SENSITIVE_LEAD_NOTE" not in str(work)
            if work["kind"] == "FIRST":
                answer = draft(context["role"])
            elif context["design_phase"] == "CHALLENGE":
                answer = challenge(work)
            else:
                assert "哪一次保留" in str(context)
                answer = revise(work)
                if "return_reason" in context:
                    answer["design"]["mitigation"] += "，允许导出冲突副本"
        return SimpleNamespace(usage=ImportedUsage(ref=work["ticket"]), answer=answer)

    team.client = SimpleNamespace(turn=turn, confirmed=lambda: True, preflight_turn=lambda sid: None, threads={
        d["identity"]["provider_session_id"]: d["model"] for d in members[1:]})

    def step():
        return native_planning.command(team, {"op": "next"})

    def submit(work, answer):
        msg = dict(op="reply", ticket=work["ticket"], answer=answer)
        result = native_planning.command(team, msg)
        assert result == native_planning.command(team, msg)
        return result

    triage = step()
    assert submit(triage, p.triage("CONFLICT", ("design", "ops")))["accepted"]
    for _ in range(6):
        assert step()["accepted"]
    assess = step()
    assert assess["kind"] == "ASSESS" and "冲突状态" in str(assess["context"])
    choices = {key: dict(action="ADOPT", reason="按版本提交兼顾可恢复性") for key in assess["context"]["designs"]}
    assert not submit(assess, dict(decisions={}, evidence=["brief"]))["accepted"]
    returned = next(iter(choices))
    choices[returned] = dict(action="RETURN", reason="冲突副本如何输出供复查")
    assert submit(step(), dict(decisions=choices, evidence=["brief"]))["stage"] == "DEBATE"
    assert step()["stage"] == "ASSESS"
    assess = step()
    assert "导出冲突副本" in str(assess["context"])
    choices = {key: dict(action="ADOPT", reason="冲突有记录且版本可回看") for key in assess["context"]["designs"]}
    assert returned not in choices
    assert submit(assess, dict(decisions=choices, evidence=["brief"]))["stage"] == "PROPOSE"
    from services.control_plane.planning import design
    selected = design.adopted(p.db, p.db.get("planning_cases", p.pid))
    assert len(selected) == 2 and selected.keys() == choices.keys()
    assert p.view()["panel"]["adopted"].keys() == selected.keys()
    changed = p.db.get("planning_cases", p.pid)
    changed["panel"]["latest"] = dict(zip(actors[-2:], reversed(selected)))
    with pytest.raises(HTTPException):
        design.adopted(p.db, changed)
    assert {s["actor"] for s in selected.values()} == set(actors[-2:])
    assert all(s["response"] and s["question"] and s["reason"] for s in selected.values())
    proposal = step()
    assert proposal["context"]["designs"] == selected and set(p.view()["selected"]) == selected.keys()
    answer = plan(actors)
    answer["decisions"] = {key: "采用本专业修订稿" for key in selected}
    answer["assignments"]["w"]["directions"] = list(selected)
    assert submit(proposal, answer)["stage"] == "REVIEW_PLAN"
    assert step()["stage"] == "AWAITING_APPROVAL"
    assert p.view()["summary"]["new_choices"].keys() == selected.keys()
    assert all(planning.card(p.db, p.pid, key)["challenges"] for key in selected)
    assert not p.db.list("tasks") and not p.db.list("grants")
