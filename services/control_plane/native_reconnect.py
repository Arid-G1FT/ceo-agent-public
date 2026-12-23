"""Operator-authorized seat replacement before development, never a lease transfer."""
from contextlib import nullcontext
from datetime import datetime
import json

from fastapi import HTTPException

from packages.contracts.schemas import now
from . import native_admission
from services.control_plane import governance, local_workbench, native_controls, native_receipt, planning, windows_consent
from services.control_plane.host_common import fingerprint, get, locked
from services.control_plane.planning import delivery, participant, require
from services.coordinator.core import require_local


def current(state):
    work = state.get("engineering", {})
    origin = native_admission.original_binding(work)
    if work.get("initial_roster") and (work.get("seat_links") or work.get("execution_link")):
        raise HTTPException(403, "no supported first-roster recovery on a replacement transport")
    if work.get("implementation_generation"):
        from .native_implementation_generation import current as generation
        return generation(work)
    if links := work.get("seat_links"):
        owner = work.get("execution_link", {})
        require(owner.get("temporary") and owner.get("method") == "WINDOWS_HELLO"
                and links[-1].get("grant") == owner["digest"], "missing seat grant", 403)
        return links[-1]
    return work.get("execution_link") or origin


def roles(state):
    """Keep the original plan, decision, scope and grant immutable."""
    if state.get("engineering", {}).keys() & {"execution_link","implementation_generation"}:
        link = current(state)
        if link.get("mission_recovery"):
            from .native_mission_recovery import execution_roles
            return execution_roles(state["spec"], link["actors"])
        from .native_team import rebound
        return rebound(state["spec"], link["actors"])
    return state.get("spec", {})


def _approved(db, state):
    # Reconstruct the exact pre-attestation owner display. The proofs issued after consent
    # are validated separately; neither a new approval nor a second activation is created.
    pid = state["project_id"]
    work = state["engineering"]
    grant, spec = work["receipt"], state["spec"]
    original = delivery.reviewed(db, state)
    plan = delivery._verified(db, state, state["decision"])
    actors = {}
    for actor in (spec["lead"], spec["reviewer"], *spec["executors"]):
        cap = participant(db, actor)
        actors[actor] = {"agent": cap["identity"]["agent_id"], "declaration": fingerprint(cap)}
    view = {k: grant[k] for k in ("instance", "project_id", "build", "version", "proposal", "scope", "decision")}
    view.update(project=state["input"], expires_at=spec["expires_at"], budget=planning.execution_budget(state),
                plan=plan.model_dump(mode="json"), lead=spec["lead"], reviewer=spec["reviewer"], actors=actors,
                assignments=original["assignments"], risks=original["risks"], proofs={}, blocked=[], notice=planning.NOTICE)
    if "managed_solo" in grant:
        # Native reports are attested after consent; already registered proofs were shown before it.
        view["proofs"] = {actor: proof for actor, proof in grant["proofs"].items()
                          if actor not in grant.get("control_reports", {})}
    if "test_digest" in grant:
        from .planning.panel import signed_tests
        tests = signed_tests(state)
        require(tests, "unverified experimental evidence", 403)
        view.update(pending_tests=tests, test_digest=fingerprint(tests))
    for key in ("baseline", "control_reports", "iteration", "managed_solo"):
        if key in grant:
            view[key] = grant[key]
    require(grant["digest"] == fingerprint(view) and grant["method"] == "WINDOWS_HELLO" and grant["action"] == "approve"
            and grant["project_id"] == pid and grant["scope"] == work["scope"] and grant["proposal"] == state["proposal"]
            and grant["decision"] == state["approval"] == state["activation"]["decision"] == state["decision"],
            "original implementation approval changed", 403)
    return plan, original["assignments"]


def checkpoint(db, team, state):
    from .native_renewal import _previous_digest
    from .native_team import rebound
    pid, work = team.pid, state["engineering"]
    require_local(db, pid)
    planning.live(db, state)
    old, grant = work["succession"], work["receipt"]
    if work.get("iteration"):
        from .native_mission_recovery import checkpoint as missions
        return missions(db, team, state)
    spec = state["spec"]
    project = get(db, "projects", pid)
    entry = project["metadata"]["engineering"]
    require(team.build == local_workbench.RUNNING_BUILD and team.instance == old["instance"] == grant["instance"]
            == get(db, "settings", local_workbench.INSTANCE)["instance"]
            and state["project_id"] == pid == old["project_id"] and project["status"] == "ACTIVE"
            and old["launch_ref"] != team.launch_ref and old["build"] == grant["build"]
            and old["method"] == "WINDOWS_HELLO" and old["original"] == fingerprint(entry)
            and planning.uncapped(state) and old["digest"] == _previous_digest(state, old, entry["request"]["spec"])
            and old["replacement"] == fingerprint(rebound(spec, old["actors"]))
            and old["actors"] == [spec["lead"], *spec["executors"], spec["reviewer"], *(i["actor"] for i in spec["experts"])]
            and all(row["declaration"] == fingerprint(participant(db, k)) and row["actor"] == k
                    for k, row in zip(old["actors"], old["roles"], strict=True))
            and participant(db, spec["lead"])["identity"]["provider_session_id"] == team.root,
            "wrong project, registration or coordinator", 403)
    require(state["stage"] == "ACTIVE" and not state["pending"] and not state["holds"] and not state.get("changes")
            and "execution_link" not in work and "snapshot" not in work and not work.get("requests")
            and not work.get("returns") and all(m["status"] == "CLOSED" for m in work.get("messages", {}).values()),
            "active work cannot be transferred", 403)
    require(not state["budget"]["reserved"] and not state["budget"]["cash_micros"]
            and all(t["actor"] in old["actors"] for t in work["execution"]), "unsettled usage or unknown role", 403)
    timeline = native_receipt.history(db, state, checkpoint=True)
    plan, assignments = _approved(db, state)
    require(len(plan.tasks) == len(state["bindings"]) == len(db.list("tasks", "project_id", pid)) == 2
            and len(spec["executors"]) == 2 and native_controls.baseline(state, plan, assignments, team) == grant.get("baseline"),
            "scope or baseline changed", 403)
    tasks = {}
    for task, definition in zip(state["activation"]["tasks"], plan.tasks, strict=True):
        tid = task["task_id"]
        live = get(db, "tasks", tid)
        binding = state["bindings"][tid]
        assignment = assignments[definition.key]
        require(binding["handoff"] == dict(assignment, decision=state["decision"], version=1)
                and binding["stamp"] == delivery.task_stamp(db, live, binding["handoff"])
                and live["project_id"] == pid and get(db, "responsibility_nodes", live["node_id"])["status"] == "ACTIVE",
                "original work order changed", 403)
        tasks[assignment["receiver"]] = live
    manager, worker = (tasks[k] for k in spec["executors"])
    require(manager["status"] == "UNVERIFIED" and manager["attempt_ids"]
            and not manager["charter_spec"]["write"] and manager["charter_spec"]["tools"] == ["text"]
            and worker["status"] == "READY" and not worker["attempt_ids"]
            and worker["dependencies"] == [manager["task_id"]]
            and not db.list("host_work_orders", "task_id", worker["task_id"]),
            "not a returned pre-development checkpoint", 403)
    for task in (manager, worker):
        require(set(task["attempt_ids"]) == {a["attempt_id"] for a in db.list("attempts", "task_id", task["task_id"])},
                "unaccounted attempts", 403)
    native_receipt.returned(db, state, manager, timeline)
    cap = participant(db, spec["executors"][1])
    proof = governance.proof_for(db, cap)
    require(proof and proof["build"] == grant["build"] and fingerprint(proof) == grant["proofs"][spec["executors"][1]]
            and proof["verified"] == grant["control_reports"][spec["executors"][1]]["verified"],
            "original control evidence withdrawn", 403)
    return plan, assignments


def offer(db, team, state):
    from .native_team import rebound, role_names
    from .native_renewal import fresh_seats
    if state["engineering"].get("iteration"):
        from .native_mission_recovery import offer as mission_offer
        return mission_offer(db, team, state)
    plan, assignments = checkpoint(db, team, state)
    work = state["engineering"]
    old = work["succession"]
    actors, people = fresh_seats(db, team, old)
    outgoing = [participant(db, actor) for actor in old["actors"]]
    require(all(p["model"] == q["model"] and set(p["tools"]) == set(q["tools"]) and p["workspace"] == q["workspace"]
                for p, q in zip(people, outgoing, strict=True)), "different tools or models", 403)
    require(not {p["identity"]["provider_session_id"] for p in outgoing}.intersection(team.client.threads),
            "previous channel reused", 403)
    spec = rebound(state["spec"], actors)
    channel = dict(project_id=team.pid, instance=team.instance, build=team.build, launch_ref=team.launch_ref)
    context = {**state, "spec": spec, "engineering": {"succession": channel}}
    worker = actors[2]
    tasks = [t for t in plan.tasks if assignments[t.key]["receiver"] == old["actors"][2]]
    report = native_controls.report(context, worker, people[2], tasks, team)
    require(not db.list("settings", "setting_id", "verified-host:" + fingerprint(people[2])),
            "worker already has a control record", 403)
    bindings = {}
    orders = []
    for tid, original in state["bindings"].items():
        task = get(db, "tasks", tid)
        actor = actors[old["actors"].index(original["handoff"]["receiver"])]
        handoff = dict(original["handoff"], receiver=actor)
        bindings[tid] = {"handoff": handoff, "stamp": delivery.task_stamp(db, task, handoff)}
        orders.append(dict(task_id=tid, title=task["title"], attempts=len(task["attempt_ids"]),
                           original=original["stamp"], replacement=bindings[tid]["stamp"]))
    shown = dict(**channel, desktop=team.desktop.sha, version=state["version"], checkpoint=fingerprint(state),
                 previous=old["digest"], prior_build=old["build"], decision=state["decision"], scope=work["scope"],
                 approval=work["receipt"]["digest"], approval_record=fingerprint(work["receipt"]),
                 metering="UNCAPPED", expires_at=spec["expires_at"], orders=orders, controls=report["verified"],
                 turns=len(work["execution"]), actors=actors, replacement=fingerprint(spec), notice=planning.NOTICE,
                 roles=[dict(role=role, agent=p["identity"]["agent_id"], actor=key, previous=before,
                             model=p["model"], declaration=fingerprint(p))
                        for role, key, p, before in zip(role_names(spec), actors, people, old["actors"], strict=True)])
    return {**shown, "digest": fingerprint(shown)}, bindings


def _check_chain(db, state, link, previous):
    """Integrity check for a recorded link. It grants no live authority."""
    work = state["engineering"]
    authority = {k: v for k, v in link.items() if k not in ("digest", "method", "verified_at", "proofs")}
    require(link["method"] == "WINDOWS_HELLO" and link["digest"] == fingerprint(authority)
            and link["project_id"] == state["project_id"] and link["decision"] == state["decision"]
            and link["previous"] == previous["digest"] and link["prior_build"] == previous["build"]
            and link["instance"] == get(db, "settings", local_workbench.INSTANCE)["instance"]
            and link["approval_record"] == fingerprint(work["receipt"]) and link["scope"] == work["scope"]
            and link["replacement"] == fingerprint(roles(state))
            and bool(work.get("iteration")) == bool(link.get("mission_recovery")),
            "execution link superseded", 403)


def validate(db, state):
    require(state["engineering"]["execution_link"]["build"] == local_workbench.RUNNING_BUILD,
            "wrong execution release", 403)
    return validate_history(db, state)


def validate_history(db, state):
    """Verify completed historical identities, including rotations, without activating their old release."""
    # SQLite's Store.transaction shares the connection without BEGIN for plain reads.
    # Recheck every row, inherit any caller transaction, and release before the native turn.
    with db.transaction() if db.backend == "sqlite" else nullcontext():
        work = state["engineering"]
        if work["execution_link"].get("temporary") or "seat_links" in work or "seat_stop" in work:
            from .native_seat_history import validate as validate_seats
            return validate_seats(db, state)
        return _validate_chain(db, state)


def _validate_chain(db, state, *, timeline=None):
    """Verify previous signatures only. Call validate for any active execution authority."""
    work = state["engineering"]
    link = work["execution_link"]
    previous = (work.get("correction_history", {}).get("link") or work.get("acceptance_history", {}).get("link")
                or work.get("development_history", {}).get("link") or
                work.get("dispatch_history", {}).get("link") or work["succession"])
    require(bool(link.get("correction")) == ("correction_history" in work)
            and bool(link.get("correction") or link.get("acceptance_recovery")) == ("acceptance_history" in work)
            and bool(link.get("development_recovery")) == ("development_history" in work)
            and bool(link.get("worker_recovery")) == ("dispatch_history" in work or "development_history" in work),
            "wrong execution release", 403)
    _check_chain(db, state, link, previous)
    if link.get("mission_recovery"):
        from .native_mission_recovery import validate as validate_missions
        validate_missions(db, state, link, timeline=timeline)
        return link
    require({r["task_id"]: r["replacement"] for r in link["orders"]} ==
            {key: b["stamp"] for key, b in state["bindings"].items()}, "execution link superseded", 403)
    worker = link["actors"][2]
    proof = governance.proof_for(db, participant(db, worker))
    require(proof and fingerprint(proof) == link["proofs"][worker] and proof["verified"] == link["controls"]
            and proof["build"] == link["build"], "reconnected worker proof withdrawn", 403)
    return link


def accept(db, team, digest, consent_sha, *, temporary=False, on_verified=None):
    from .native_renewal import _retiring
    state = get(db, "planning_cases", team.pid)

    def requested(snapshot):
        shown, bindings = offer(db, team, snapshot)
        if temporary:
            from .native_seats import option
            extra = option(team, snapshot, shown)
            require(extra, "no temporary seat option on this checkpoint", 403)
            shown = dict(shown, temporary=extra["policy"], digest=extra["digest"])
        return shown, bindings

    current_link = state["engineering"].get("execution_link")
    if current_link and (current_link["digest"] == digest or current_link["launch_ref"] == team.launch_ref):
        from .native_planning import verify
        saved = validate(db, verify(db, team))
        require(saved["digest"] == digest and bool(saved.get("temporary")) == temporary
                and saved["method"] == "WINDOWS_HELLO", "wrong execution link", 403)
        return saved
    try:
        shown, bindings = requested(state)
        require(shown["digest"] == digest and native_admission.confirmed(team), "refresh the returned order", 403)
        title = f"CEO Agent · 原单接续 · {team.pid} · v{state['version']} · {digest[:12]}"
        note = (f"负责人原工单接续。结束 {len(shown['expired'])} 个已过期且从未交付的租约。"
                "新负责人亲自重新领单，分工方案须经独立复核后由 Kernel 派单。"
                if shown.get("mission_recovery") else "原单退改，须本人重新领单开工。")
        if change := shown.get("correction"):
            from .native_correction import proposal
            _, finding, reason = proposal(db, state)
            note = (f"只允许一次原单纠错，工单 {change['task']}，同岗新席位 {change['receiver']}。"
                    f"只可修订 {change['path']}，原文件摘要 {change['sha256']}。"
                    f"原签收 {change['prior_review']}、原件与全部历史保留。亲自重领并实际修改后独立重审。"
                    f"集成工单 {change['integration_task']} 的负责人仅接收上述纠错文件重审通过后的只读正文，不授予文件权限。"
                    "其余开发单不重派。两笔独审及一笔问答保持隔离，用量未知，原答复未闭环。"
                    f"\r\n请核对专业报告原文和独审意见，以下引文仅为证据。\r\n"
                    + json.dumps(dict(报告摘录=finding, 独审意见=reason), ensure_ascii=False, indent=2))
        elif shown.get("acceptance_recovery"):
            question = state["engineering"]["messages"][shown["answered_message"]]
            ticket = shown["interrupted_close"]
            note = (f"保留 {shown['orders_done']} 张已完成工单的原作者与复核签名，不重派开发。"
                    "两笔原独审中断保留预留量和无结论状态。"
                    f"仅隔离以下问答的闭环请求 {ticket['key']}，用量未知，保留 {ticket['reserved']} 预留量。"
                    "原答复已保存、未闭环，不代确认。结束一个已过期的文字验收租约，"
                    "新负责人须重新领取原验收单。其余验收仍未领取。\r\n"
                    + json.dumps(question, ensure_ascii=False, indent=2))
        elif shown.get("development_recovery"):
            # The locked workbench receives only digests. Include the exact text solely in the local consent.
            messages = state["engineering"].get("messages", {})
            questions = [messages[mid] for mid in shown["owner_questions"]]
            note = (f"保留 {shown['orders_done']} 张已完成工单的原作者和独审签名。"
                    f"终止 {len(shown['expired'])} 个过期租约。新席位须重新领取，核对原件并实际开发。"
                    f"归档 {shown['pending_questions']} 条未闭环问题。")
            if first := shown.get("prior_interruption"):
                note = (f"上次独审请求 {first['key']} 用量仍未知，保留 {first['reserved']} 预留量，无有效结论。"
                        f"保留 {shown['orders_done']} 张已完成工单及其原签名。仅接续当前独审和待领取的验收。")
            if ticket := shown.get("interrupted_review"):
                note += (f"隔离 1 条独审预留 {ticket['key']}，用量未知，保留 {ticket['reserved']} 预留量。"
                         "无有效结论。新复核人从第一页重新核对原作者提交。仅在新独审正式退回后，"
                         f"由同角色新席位 {shown['on_return']['receiver'][:12]} 重新领取原单、核对原件并改交。")
            if questions:
                note += "\r\n请核对以下原工单问答。未答问题仅归档，不作授权。\r\n" + json.dumps(
                    questions, ensure_ascii=False, indent=2)
        elif shown.get("worker_recovery"):
            note = (f"保留 {shown['orders_done']} 张已完成的负责人拆单及其原作者、独立复核者签名。"
                    f"仅接续 {len(shown['orders']) - shown['orders_done']} 张未领取工单，不重新派单。"
                    f"归档 {len(shown['retiring_requests'])} 条原领单提醒，不转交、不算作领取。"
                    "新席位本人可请求领取、开工、范围内文件操作和提交。仅由 Kernel 校验并执行。")
        if temporary:
            note = (f"同时授权同岗自动接续，限本项目、本轮、同一原协调者、登录会话和版本，最迟至 {shown['expires_at']}。"
                    "仅在无在途或新增未知用量时，可自动更换为同角色、同模型、同权限的席位。只接手未领单，"
                    "须亲自领取，保留全部原件、签名和预算。工作台可停用，验收结束或到期自动失效。\r\n" + note)
        windows_consent._confirm(db.path, consent_sha, title, title + windows_consent.notice(on_verified) +
            f"\r\n请与发起对话核对标识 {team.launch_ref}、版本、新角色和控制摘要。"
            + ("\r\n" if temporary else "\r\n仅授权新版本和所列原生角色按原批准内容接续。") + note +
            "\r\n原工单、复核记录和用量保留。实施范围、现金零、期限及离线限制不变。不转移租约。\r\n"
            + json.dumps(shown, ensure_ascii=False, indent=2))
        with db.transaction():
            locked(db)
            state = get(db, "planning_cases", team.pid)
            require(native_admission.confirmed(team) and requested(state) == (shown, bindings), "seat or order changed", 403)
            if shown.get("mission_recovery"):
                from .native_mission_recovery import retire
                retire(db, team.pid, shown)
                controls = shown["controls"]
            else:
                controls = {team.actors[2]: shown["controls"]}
            expires = datetime.fromisoformat(shown["expires_at"])
            proofs = {k: fingerprint(governance.attest(db, k, verified, expires, team.build))
                      for k, verified in controls.items()}
            link = {**shown, "method": "WINDOWS_HELLO", "verified_at": now().isoformat(), "proofs": proofs}
            work = state["engineering"]
            if shown.get("worker_recovery"):
                if shown.get("correction"):
                    from .native_correction import reopen
                    history = reopen(db, state, link)
                elif shown.get("acceptance_recovery"):
                    from .native_acceptance_recovery import archive
                    from .native_development_recovery import isolate
                    history = work["acceptance_history"] = archive(state)
                    isolate(db, state, link)
                elif shown.get("development_recovery"):
                    from .native_development_recovery import archive, isolate
                    history = work["development_history"] = archive(state, link["frozen"])
                    work.pop("development_return", None)
                    isolate(db, state, link)
                else:
                    from .native_worker_recovery import archive
                    history = work["dispatch_history"] = archive(state)
                work.pop("requests", None)
                for message in history["messages"]:
                    del work["messages"][message["id"]]
                work["delegated"] = {tid: bindings[tid]["handoff"]["delegation"] for tid in work["delegated"]}
            else:
                work["retired_messages"] = [work["messages"].pop(key) for key in _retiring(state)]
                work["initial_bindings"] = state["bindings"]
            state["bindings"] = bindings
            work["execution_link"] = link
            validate(db, state)
            planning.persist(db, state, "WORKBENCH_UPDATED", operation="reconnect_orders", digest=digest)
            if on_verified:
                on_verified()
            return link
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        raise HTTPException(403, "incomplete execution checkpoint") from None
