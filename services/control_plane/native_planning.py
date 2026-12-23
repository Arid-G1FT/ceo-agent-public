"""The launching Codex session owns the only root stream. No public role RPC."""
from contextlib import contextmanager
import json
import os
import sqlite3
from typing import Literal

from fastapi import HTTPException

from services.control_plane.native_original_binding import require_original

from services.control_plane import local_workbench, native_admission, planning, workbench_roles
from services.control_plane.codex_session import TurnFailure, TurnNotStarted
from services.control_plane.dsh_sdk_pipe import DshUnavailable
from services.control_plane.host_common import fingerprint, get, locked
from services.control_plane.planning import participant, persist, require
from services.control_plane.planning.contracts import Brief, Form, ImportedUsage, Key
from services.control_plane.store import Store
from services.coordinator.core import require_local


class Request(Form):
    op: Literal["binding", "next", "next_ready", "run", "pause_run", "resume_run",
                "reply", "board", "message", "resolve", "observe", "iteration", "renew_seats", "reconcile_request", "continuation_check"]
    ticket: Key | None = None
    answer: dict | None = None


def verify(db, team):
    state = bound_roster(db, team)
    require(native_admission.confirmed(team), "native roster unavailable", 403)
    return state


def bound_roster(db, team):
    """Structural check only. Never authorizes an action or asserts the old transport is live."""
    from . import native_reconnect
    pid = team.pid
    require_local(db, pid)
    state = get(db, "planning_cases", pid)
    receipt = native_reconnect.current(state)
    if state.get("engineering", {}).get("execution_link"):
        native_reconnect.validate(db, state)
    if state.get("engineering",{}).get("implementation_generation"):
        from . import native_implementation_generation as generation
        require(type(team) is generation.DshImplementationTeam and generation.validate(db,state)==receipt and
                generation.source(db,team,state)==receipt["source"], "unverified live implementation channel",403)
    require(receipt and receipt.get("launch_ref") == team.launch_ref and not state["revoked"] and getattr(team, "client", None)
            and receipt["instance"] == team.instance == get(db, "settings", local_workbench.INSTANCE)["instance"]
            and receipt["build"] == team.build == local_workbench.RUNNING_BUILD
            and receipt["project_id"] == pid and receipt["actors"] == team.actors
            and len(receipt["roles"]) == len(team.actors) and team.actors
            and native_reconnect.roles(state)["lead"] == team.actors[0], "not the approved native session", 403)
    declarations = []
    spec = native_reconnect.roles(state)
    require(fingerprint(Brief.model_validate(spec).model_dump(mode="json")) == receipt["replacement"]
            and planning.engineering_grant(state) == state["authorization"],
            "approved materials or roles changed", 403)
    for i, row in enumerate(receipt["roles"]):
        actor = row["actor"]
        declaration = participant(db, actor)
        require(actor == team.actors[i] and fingerprint(declaration) == row["declaration"],
                "participant changed", 403)
        declarations.append(declaration)
    driver = native_admission.controller_driver(team)
    require(driver is native_admission.recorded_driver(require_original(state["engineering"]))
            and driver.matches_roster(team, declarations),
            "native roster unavailable", 403)
    return state


@contextmanager
def session(state, actor):
    digest = require_original(state["engineering"])["digest"]
    token = planning._session.set((state["project_id"], actor, digest))
    try:
        yield
    finally:
        planning._session.reset(token)


def packet(work):
    """Send the ticket-specific material view. Keep long generated schemas out of native context."""
    kind = work["kind"]
    common = {k: v for k, v in work.items() if k not in ("actor", "reply_schema", "notice")}
    notes = ("position,challenge,issue(FACT|TEST|CEO),blocking(bool),evidence(材料 id 数组),reopen。"
             "可选 idea 含 problem,mechanism,mechanism_key,novelty,hypothesis,effect,value,delta,experiment,"
             "evidence,parents=[]。字段默认非空短字符串。")
    if common.get("context", {}).get("design_phase"):
        common["reply_schema"] = work["reply_schema"]
    elif kind == "FIRST":
        common["json"] = notes + "须引用 source。"
        if "peer_summary" in work["reply_schema"]["properties"]:
            options = work["reply_schema"]["$defs"]["PeerPoint"]["properties"]
            common["json"] += "另附 peer_summary 对象，各字段只选一项。"
            common["peer_options"] = {key: value["enum"] for key, value in options.items()}
    elif kind == "DEBATE":
        if "condition" in work["reply_schema"]["properties"]:
            common["json"] = notes + ("另含 action(COUNTER 质询不带 idea，或 PIVOT 修订自己必须含 idea)，"
                                      "targets=[target 原值],condition,expected,test。")
        else:
            common["json"] = notes + "另含 action(QUESTION/SUPPORT/COUNTER/COMBINE/PIVOT)，targets 填 options 的 0–2 个键。"
    elif kind in ("REVIEW_PLAN", "REVIEW_CHANGE"):
        common["json"] = ("proposal 原值,verdict(ACCEPT|RETURN),originals_verified,boundary_verified,"
                          "budget_verified(三项均为布尔值),evidence(材料 id 数组),reason。"
                          "原决策人已由机主验证接续为当前根协调者。未获实施批准，不得声称已验收工程。")
        if kind == "REVIEW_PLAN" and any(c["index"].get("design_iteration")
                                         for c in common.get("context", {}).get("cards", {}).values()):
            common["json"] += ("逐席检查独立设计、备选或无替代理由、依据、依赖、风险应对、验证、质询、原作者回应和"
                               "修订稿及派单引用。复制、占位、纯测试或没有实质设计必须 RETURN。")
        if kind == "REVIEW_PLAN" and common.get("context", {}).get("pending_tests"):
            common["json"] += ("pending_tests 是待机主核实的根协调者实验记录。逐项独立核查测试条件、证据及结论是否支持方案，"
                               "缺失、矛盾或以协议实验冒充成品验收则退回。切勿代签或视为已核实。")
        if common.get("context", {}).get("budget") == {"requests": None, "tokens": None}:
            common["json"] += "机主已验证本项目请求数和 tokens 不设上限，节点两项均须为 null。继续对账，现金为零。"
    else:
        common["reply_schema"] = work["reply_schema"]
    common["response"] = "只交一个紧凑 JSON 对象，短答，避免重复输入。不代行其他角色，未经人工抽验。"
    return common


def _release_unsent(db, pid, actor, step, ticket, authorization, failure):
    with db.transaction():
        locked(db)
        state = get(db, "planning_cases", pid)
        planning.require_session(state, actor)
        booking = state["calls"][-1] if state["calls"] else None
        budget = state["budget"]
        require(booking and state["authorization"] == authorization and state["pending"] == booking["ticket"] == ticket
                and booking["actor"] == actor and booking["key"] == step["key"] and booking["kind"] == step["kind"]
                and not booking.get("receipt") and budget["reserved"] == booking["reserved_tokens"]
                and budget["requests"] > 0, "unsent planning reservation changed", 403)
        state["calls"].pop()
        state["pending"] = None
        budget.update(requests=budget["requests"] - 1, reserved=0)
        persist(db, state, "PLANNING_SETTLED", ticket=ticket, key=step["key"], actor=actor, kind=step["kind"],
                outcome="NOT_STARTED", failure=failure, booking=fingerprint(booking))
        return {"ticket": ticket, "stage": state["stage"], "outcome": "NOT_STARTED", "accepted": False,
                "failure": failure, "notice": planning.NOTICE}


def command(team, body):
    """One idempotent root reply or the next outstanding seat. Never accept another actor's result."""
    request = Request.model_validate(body)
    db = Store()
    pid = team.pid
    if request.op == "binding":
        return {"project_id": pid, "build": team.build, "instance": team.instance, "launch_ref": team.launch_ref}
    from . import native_direct_meter
    # Only the installed DSH controller owns its root session. Never adopt a client's root answers.
    if request.op in {"reply", "observe", "resolve", "message", "iteration"} and native_direct_meter.is_dsh(team):
        require(False, "external input cannot impersonate a native DSH planning root", 403)
    if request.op == "iteration":
        from .planning.iteration import begin
        require(request.ticket is None, "unexpected iteration ticket", 422)
        return begin(db, team, request.answer)
    if request.op == "renew_seats":
        from .native_seats import renew
        require(request.answer is None and request.ticket, "current seat digest required", 422)
        return renew(db, team, request.ticket)
    if (request.op == "next" and request.answer is None and getattr(team, "client", None)
            and os.environ.get("CEO_AGENT_TEMPORARY_SEATS")):
        from . import native_reconnect, native_seats
        case = get(db, "planning_cases", pid)
        grant = (case.get("engineering") or {}).get("execution_link")
        if grant and grant.get("temporary") and not case["engineering"].get("autonomy") and not team.live():
            require(request.ticket is None or request.ticket in case["bindings"], "unknown order", 403)
            # A reconnect is the only effect of this request. Never replay a model turn.
            return native_seats.renew(db, team, native_reconnect.current(case)["digest"])
    if request.op == "continuation_check":
        from .native_continuation import check
        try:
            with db.transaction():
                return check(db, team, verify(db, team), request.answer, request.ticket)
        except (KeyError, ValueError, TypeError, IndexError):
            raise HTTPException(409, "continuation binding is incomplete or expired") from None
    state = verify(db, team)
    from .native_reconnect import roles as active_roles
    root = active_roles(state)["lead"]
    if request.op == "board":
        board = workbench_roles.board(db, pid, root)
        from .native_dispatch import eligible, ticket
        if state["stage"] == "ACTIVE" and eligible(state):
            from .native_run import view
            board["dispatch_ticket"] = ticket(state)
            board["dispatch"] = view(state, team)
        return board
    if request.op in ("run", "pause_run", "resume_run"):
        from . import native_run
        require(request.answer is None, "the dispatcher accepts no answers", 422)
        if request.op == "run":
            return native_run.start(db, state, team, request.ticket)
        return native_run.control(db, team, request.op.removesuffix("_run"), request.ticket)
    if request.op == "reconcile_request":
        from .native_turn_recovery import reconcile_submit
        require(request.answer is None and request.ticket, "original request key required; no substitute answer", 422)
        result = reconcile_submit(db, team, state, request.ticket)
        driver = getattr(team, "driver", None)
        if driver and (result["status"] in ("RECONCILED", "RECONCILED_NOT_APPLIED") or result.get("reconciled") is True):
            current = get(db, "planning_cases", pid)
            ticket = next((t for t in current["engineering"]["execution"] if t["key"] == request.ticket), None)
            if ticket:
                driver.after_reconcile(current, ticket)
        return result
    if request.op == "next_ready":
        from . import native_dispatch
        require(request.answer is None, "the scheduler accepts no answers", 422)
        return native_dispatch.advance(db, state, team, request.ticket)
    if request.op == "message":
        return workbench_roles.message(db, pid, root, workbench_roles.Message.model_validate(request.answer))
    if request.op == "observe":
        require(request.ticket is None, "unexpected observation ticket", 422)
        with session(state, root):
            return planning.panel.stage_test(db, pid, request.answer or {})
    if request.op == "resolve":
        data = request.answer or {}
        require(data.keys() == {"objection", "evidence", "rationale"}, "invalid objection response", 422)
        issue = next((b for b in state["blockers"] if b["id"] == data["objection"]), None)
        require(issue and issue["issue"] in ("FACT", "TEST"), "owner decision required", 403)
        method = "EVIDENCE" if issue["issue"] == "FACT" else "EXPERIMENT"
        with session(state, root):
            return planning.panel.resolve(db, pid, method=method, **data)
    if request.op == "reply":
        require(request.ticket and request.answer and any(c["actor"] == root and c["ticket"] == request.ticket
                for c in state["calls"]), "not a coordinator ticket", 403)
        with session(state, root):
            usage = ImportedUsage(ref=fingerprint([team.root, request.ticket, request.answer]))
            return planning.settle(db, pid, root, request.ticket, usage, request.answer)
    require(request.answer is None, "unexpected root input", 422)
    if state["stage"] == "ACTIVE":
        from services.control_plane import native_execution
        return native_execution.advance(db, state, team, request.ticket)
    require(request.ticket is None, "unexpected root ticket", 422)
    info = planning.view(db, pid)
    step = info["next"]
    if not step:
        result = {k: info.get(k) for k in ("stage", "pending", "budget", "reason", "objections", "unresolved", "decision")}
        if (state["stage"] == "PROPOSE" and state["engineering"].get("iteration") and not state["pending"]
                and any(b["issue"] == "TEST" and b["id"] in info["unresolved"] for b in state["blockers"])):
            result["test_observation"] = ("仅已实测时，可用 observe 提交 objection、evidence（材料编号数组）、summary（条件、"
                                          "实测结果及出处）。仍须独审通过和本人随范围核实。禁止将预案当结果。")
        return result
    actor = step["actor"]
    require(actor in team.actors, "actor has no channel", 403)
    direct = native_direct_meter.is_dsh(team)
    require((actor == root and not direct) or not state["pending"], "pending native turn needs reconciliation")
    if actor != root or direct:
        thread = participant(db, actor)["identity"]["provider_session_id"]
        team.client.preflight_turn(thread)
    with session(state, actor):
        with db.transaction():
            work = planning.reserve(db, pid, **step)
            if actor == root and not direct:
                return work
            payload = packet(work)
            if direct:
                # The ordinary planner's zero cash is only its internal debit, not an external price.
                payload = native_direct_meter.planning_payload(work)
                native_direct_meter.reserve(db, team, actor, thread, payload, work["ticket"], "planning")
        try:
            reply = (native_direct_meter.turn(db, team, work["ticket"], thread, payload) if direct
                     else team.client.turn(thread, payload))
        except TurnNotStarted as failure:
            return _release_unsent(db, pid, actor, step, work["ticket"], state["authorization"], failure.reason)
        except TurnFailure as failure:
            receipt = planning.settle(db, pid, actor, work["ticket"], failure.usage, {}, failed=True)
            return {**receipt, "failure": failure.reason}
        try:
            verify(db, team)
        except (HTTPException, OSError, ValueError):
            return planning.settle(db, pid, actor, work["ticket"], reply.usage, {}, failed=True)
        # Do not resubmit interrupted requests. Unknown usage consumes the reservation.
        return planning.settle(db, pid, actor, work["ticket"], reply.usage, reply.answer or {},
                               failed=reply.answer is None)


def respond(team, line, *, restart=None):
    from services.control_plane.native_team import serialized
    try:
        require(len(line) <= 256000, "input too large", 413)
        with serialized(team):
            body = json.loads(line)
            if restart and body == {"op": "restart"}:
                return restart()
            return {"result": command(team, body)}
    except HTTPException as error:
        return {"error": error.status_code, "reason": error.detail}
    except (ValueError, TypeError, KeyError):
        return {"error": 422, "reason": "invalid native request or response"}
    except DshUnavailable:
        return {"error": 503, "reason": "DSH interrupted; check the original ticket. No automatic retry."}
    except (OSError, TimeoutError, sqlite3.Error):
        return {"error": 503, "reason": "native I/O interrupted, check the pending ticket"}


def serve(team, reader, writer):
    try:
        for line in reader:
            answer = respond(team, line)
            writer.write(json.dumps(answer, ensure_ascii=False).encode() + b"\n")
            writer.flush()
    finally:
        team.close()
