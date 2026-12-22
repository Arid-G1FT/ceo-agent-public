"""Replace an interrupted team only at verified, owner-confirmed checkpoints."""
from datetime import datetime

from packages.contracts import schemas
from services.control_plane import governance, local_workbench, native_controls, native_receipt, planning
from services.control_plane.host_common import emit, fingerprint, get
from services.control_plane.planning import delegation, delivery, iteration, participant, require
from services.coordinator.core import require_local


def execution_roles(spec, actors):
    # The experts and their originals remain historical. The execution link changes only the live seats.
    return dict(spec, executors=actors[1:-1], reviewer=actors[-1])


def _expired(db, state, task, attempt, events, *, worker=False):
    tid, aid = task["task_id"], attempt["attempt_id"]
    work = state["engineering"]
    actor = state["bindings"][tid]["handoff"]["receiver"]
    identity = participant(db, actor)["identity"]
    saved = get(db, "host_work_orders", aid)
    order = saved["order"]
    delivery.verify_order(order, state["bindings"][tid])
    require(task["status"] == "IN_PROGRESS" and attempt["provider"] == "host" and attempt["status"] == "RUNNING"
            and not attempt["artifact_ids"] and not attempt["evidence_ids"] and not attempt["review_id"]
            and order["lease_id"] == attempt["lease_id"] and order["fencing_token"] == attempt["fencing_token"]
            and datetime.fromisoformat(order["lease_expires_at"]) == datetime.fromisoformat(attempt["lease_expires_at"])
            <= schemas.now()
            and order["attempt_id"] == aid == saved["attempt_id"] and order["project_id"] == state["project_id"]
            and order["task_id"] == saved["task_id"] == attempt["task_id"] == tid
            and attempt["capability_id"] == actor and attempt["session_id"] == identity["provider_session_id"]
            and [k for k, e in events] == ["claim", "start"]
            and order["identity"] == events[0][1]["payload"]["identity"] == attempt["host_identity"] == identity
            and not db.list("host_results", "result.attempt_id", aid)
            and not any(db.list(table, "attempt_id", aid) for table in
                        ("artifacts", "evidence", "reviews")), "unsettled manager claim", 403)
    actions = [t for t in work["execution"] if t["attempt"] == aid and t["status"] == "APPLIED"
               and t["action"] in ("claim", "start", "submit", "files", "review", "copy")]
    if worker:
        require(work["delegated"][tid]["kind"] == "worker" and all(t["actor"] == actor and t["task"] == tid
                for t in actions), "wrong worker lease", 403)
        actions = [t for t in actions if t["action"] != "files"]
    require([t["action"] for t in actions] in (["claim"], ["claim", "start"])
            and actions[0]["key"] == saved["claim_key"]
            and all(t["actor"] == actor and t["task"] == tid for t in actions)
            and datetime.fromisoformat(actions[0]["at"]) <= datetime.fromisoformat(work["started"][aid])
            <= datetime.fromisoformat(actions[-1]["settled_at"]), "incomplete claim or unexpected write", 403)


def checkpoint(db, team, state):
    from .native_reconnect import _approved
    pid, spec, work = team.pid, state["spec"], state["engineering"]
    old, grant = work["succession"], work["receipt"]
    require_local(db, pid)
    planning.live(db, state)
    project = get(db, "projects", pid)
    require(team.build == local_workbench.RUNNING_BUILD and old["launch_ref"] != team.launch_ref
            and team.instance == grant["instance"] == old["instance"] == get(db, "settings", local_workbench.INSTANCE)["instance"]
            and old["project_id"] == state["project_id"] == pid and old["build"] == grant["build"]
            and old["method"] == "PRIVATE_ROOT_PLANNING_ONLY" and old["replacement"] == fingerprint(spec)
            and old["digest"] == fingerprint({k: v for k, v in old.items() if k != "digest"})
            and old["actors"] == [spec["lead"], *spec["executors"], spec["reviewer"]]
            and all(row["actor"] == k and row["declaration"] == fingerprint(participant(db, k))
                    for k, row in zip(old["actors"], old["roles"], strict=True))
            and participant(db, spec["lead"])["identity"]["provider_session_id"] == team.root
            and state["authorization"] == planning.engineering_grant(state)
            and work["iteration"] == grant["iteration"] and spec["expires_at"] == grant["expires_at"]
            and state["input"] == delivery.project_input(project), "changed project, coordinator or approval", 403)
    require(project["status"] == state["stage"] == "ACTIVE" and not state["pending"] and not state["holds"]
            and not state.get("changes") and not state["budget"]["reserved"] and not state["budget"]["cash_micros"]
            and "snapshot" not in work
            and ("development_history" not in work or work.get("delegated") and work.get("acceptance_orders"))
            and not any(d["status"] == "PENDING" for d in db.list("decisions", "project_id", pid)),
            "active work cannot be transferred", 403)
    plan, assignments = _approved(db, state)
    tasks = {t["task_id"]: t for t in db.list("tasks", "project_id", pid)}
    prior = iteration.previous_tasks(state)
    require(len(plan.tasks) == len(delegation.branches(state))
            and prior and prior.isdisjoint(state["bindings"]) and all(tasks[t]["status"] == "DONE" for t in prior)
            and tasks.keys() == prior.union(state["bindings"]), "unaccounted historical or delegated work", 403)
    if work.get("delegated") and work.get("acceptance_orders"):
        from .native_worker_recovery import checkpoint as before_claim
        return before_claim(db, team, state, plan, assignments, tasks, prior)
    require("dispatch_history" not in work and all(m["status"] == "CLOSED"
            for m in work.get("messages", {}).values()), "unsettled mission", 403)
    require(not work.get("requests") and len(plan.tasks) == len(state["bindings"])
            and not any(k in work for k in ("execution_link", "delegated", "acceptance_orders"))
            and all(t["actor"] in old["actors"] for t in work["execution"]), "not an initial assignment", 403)
    iteration.fresh(db, pid, work["iteration"]["workspace"])
    timeline = native_receipt.history(db, state, checkpoint=True)
    seen, attempts, expired = set(), set(), {}
    for initial, definition in zip(state["activation"]["tasks"], plan.tasks, strict=True):
        tid = initial["task_id"]
        task = tasks[tid]
        binding = state["bindings"][tid]
        require(tid not in seen and binding["handoff"] == dict(assignments[definition.key], decision=state["decision"], version=1)
                and binding["stamp"] == delivery.task_stamp(db, task, binding["handoff"])
                and get(db, "responsibility_nodes", task["node_id"])["status"] == "ACTIVE"
                and task["charter_spec"]["tools"] == ["text"] and not task["charter_spec"]["write"]
                and not task["dependencies"], "manager order changed", 403)
        seen.add(tid)
        ids = task["attempt_ids"]
        require(ids and len(ids) == len(set(ids)) and not attempts.intersection(ids)
                and set(ids) == {a["attempt_id"] for a in db.list("attempts", "task_id", tid)}
                == {o["attempt_id"] for o in db.list("host_work_orders", "task_id", tid)},
                "unaccounted attempts", 403)
        attempts.update(ids)
        if task["status"] == "UNVERIFIED":
            native_receipt.returned_attempts(db, state, task, timeline)
        else:
            require(len(ids) == 1 and ids[0] not in work.get("returns", {}), "not an initial claim", 403)
            aid = ids[0]
            _expired(db, state, task, get(db, "attempts", aid), timeline[aid])
            expired[aid] = tid
    require(seen == state["bindings"].keys() and attempts == work["started"].keys()
            and attempts == timeline.keys() - {a for t in prior for a in tasks[t]["attempt_ids"]},
            "incomplete native history", 403)
    for key, stamp in grant["proofs"].items():
        proof = governance.proof_for(db, participant(db, key))
        require(proof and proof["build"] == grant["build"] and fingerprint(proof) == stamp
                and proof["verified"] == grant["control_reports"][key]["verified"], "old worker proof withdrawn", 403)
    require(grant["proofs"].keys() == {a for b in delegation.branches(state) for a in b["workers"]},
            "missing control evidence", 403)
    return expired


def worker_controls(db, team, state, mapping, spec, channel):
    from services.control_plane.host import TaskProposal
    context = {**state, "spec": spec, "engineering": {"succession": channel}}
    controls, it = {}, state["engineering"]["iteration"]
    base = it["workspace"]
    for branch in delegation.branches(state):
        key = branch["key"]
        rules = delegation.charter([base, *it["sources"]], [base + "/" + key])
        tasks = [TaskProposal(key=key, node=key, title=branch["title"], description=branch["brief"], charter=rules)]
        for previous in branch["workers"]:
            actor = mapping[previous]
            person = participant(db, actor)
            require(not db.list("settings", "setting_id", "verified-host:" + fingerprint(person)),
                    "unexpected existing controls", 403)
            controls[actor] = native_controls.report(context, actor, person, tasks, team)["verified"]
    return controls


def offer(db, team, state):
    from .native_renewal import fresh_seats
    expired = checkpoint(db, team, state)
    work = state["engineering"]
    old = work.get("execution_link") or work["succession"]
    dispatched = bool(work.get("delegated"))
    development = dispatched and (bool(expired) or "development_history" in work)
    correction = None
    if old.get("acceptance_recovery"):
        from . import native_correction
        correction, _, _ = native_correction.proposal(db, state)
        for history in (work["acceptance_history"], work["development_history"]["prior_stage"]["development_history"]):
            earlier = history["link"]
            fresh_seats(db, team, earlier)
            require(not {participant(db, k)["identity"]["provider_session_id"] for k in earlier["actors"]}
                    .intersection(team.client.threads), "reused historical channel", 403)
    actors, people = fresh_seats(db, team, old)
    if development and (earlier := work.get("development_history", {}).get("link")):
        fresh_seats(db, team, earlier)
        require(not {participant(db, k)["identity"]["provider_session_id"] for k in earlier["actors"]}
                .intersection(team.client.threads), "reused development channel", 403)
    if development and old.get("prior_interruption"):
        first = work["development_history"]["prior_stage"]["development_history"]["link"]
        fresh_seats(db, team, first)
        require(not {participant(db, k)["identity"]["provider_session_id"] for k in first["actors"]}
                .intersection(team.client.threads), "reused original worker channel", 403)
    if development and (prior := work.get("dispatch_history", {}).get("link")):
        fresh_seats(db, team, prior)
        require(not {participant(db, k)["identity"]["provider_session_id"] for k in prior["actors"]}
                .intersection(team.client.threads), "reused assignment channel", 403)
    if old is not work["succession"]:
        fresh_seats(db, team, work["succession"])
        require(not {participant(db, k)["identity"]["provider_session_id"] for k in work["succession"]["actors"]}
                .intersection(team.client.threads), "reused original channel", 403)
    outgoing = [participant(db, actor) for actor in old["actors"]]
    require(all(p["model"] == q["model"] and set(p["tools"]) == set(q["tools"]) and p["workspace"] == q["workspace"]
                for p, q in zip(people, outgoing, strict=True))
            and not {p["identity"]["provider_session_id"] for p in outgoing}.intersection(team.client.threads),
            "changed tools, models or reused channels", 403)
    mapping = dict(zip(old["actors"], actors, strict=True))
    spec = execution_roles(state["spec"], actors)
    channel = dict(project_id=team.pid, instance=team.instance, build=team.build, launch_ref=team.launch_ref)
    controls = worker_controls(db, team, state, mapping, spec, channel)
    bindings, orders = {}, []
    it = work["iteration"]
    for tid, original in state["bindings"].items():
        task = get(db, "tasks", tid)
        handoff = original["handoff"]
        if correction and tid == correction["task"]:
            handoff = native_correction.replacement(state, tid, actors)
        elif task["status"] != "DONE" and not (development and task["status"] == "UNVERIFIED"):
            handoff = dict(handoff, receiver=mapping[handoff["receiver"]])
            if dispatched:
                info = handoff["delegation"]
                handoff["delegation"] = dict(info, manager=mapping[info["manager"]])
        bindings[tid] = {"handoff": handoff, "stamp": delivery.task_stamp(db, task, handoff)}
        claims = [(get(db, "attempts", a), get(db, "host_work_orders", a)) for a in task["attempt_ids"]]
        orders.append(dict(task_id=tid, title=task["title"], completed=task["status"] == "DONE",
                           attempts=len(claims), snapshot=fingerprint([task, claims]),
                           original=original["stamp"], replacement=bindings[tid]["stamp"]))
    shown = dict(**channel, mission_recovery=True, desktop=team.desktop.sha, version=state["version"],
                 checkpoint=fingerprint(state), previous=old["digest"], prior_build=old["build"],
                 decision=state["decision"], scope=work["scope"], approval=work["receipt"]["digest"],
                 approval_record=fingerprint(work["receipt"]), budget=planning.execution_budget(state),
                 expires_at=spec["expires_at"], orders=orders, controls=controls, expired=expired, iteration=it,
                 turns=len(work["execution"]), actors=actors, replacement=fingerprint(spec), notice=planning.NOTICE,
                 roles=[dict(role=row["role"], agent=p["identity"]["agent_id"], actor=key, previous=row["actor"],
                             model=p["model"], declaration=fingerprint(p))
                        for row, key, p in zip(old["roles"], actors, people, strict=True)])
    if dispatched:
        from .native_worker_recovery import archive
        shown.update(worker_recovery=True, orders_done=len(it["branches"]), archive=fingerprint(archive(state)),
                     retiring_requests=list(work.get("requests", {})))
        if correction:
            native_correction.details(db, state, shown, correction, bindings)
        elif development and old.get("prior_interruption"):
            from .native_acceptance_recovery import details
            details(state, shown)
        elif development:
            from .native_development_recovery import details
            details(db, state, shown)
    return {**shown, "digest": fingerprint(shown)}, bindings


def retire(db, pid, shown):
    for aid, tid in shown["expired"].items():
        timestamp = schemas.now().isoformat()
        db.update("attempts", aid, {"status": "CANCELLED", "fencing_token": schemas.new_id(),
                  "lease_expires_at": None, "updated_at": timestamp})
        db.update("tasks", tid, {"status": "READY", "updated_at": timestamp})
        emit(db, pid, "WORKBENCH_UPDATED", {"operation": "retire_expired_mission", "attempt_id": aid,
                                           "task_id": tid, "digest": shown["digest"]})


def validate(db, state, link, *, timeline=None, archived=None):
    work = state["engineering"]
    if link.get("correction"):
        from .native_correction import validate_archive
        validate_archive(db, state, link, timeline=timeline)
        originals = work["correction_history"]["bindings"]
    elif link.get("acceptance_recovery"):
        from .native_acceptance_recovery import validate_archive
        validate_archive(db, state, link, archived=archived, timeline=timeline)
        originals = work["acceptance_history"]["bindings"]
    elif link.get("development_recovery"):
        from .native_development_recovery import validate_archive
        validate_archive(db, state, link, timeline=timeline, archived=archived)
        originals = work["development_history"]["bindings"]
    elif link.get("worker_recovery"):
        from .native_worker_recovery import validate_archive
        validate_archive(db, state, link)
        originals = work["dispatch_history"]["bindings"]
    else:
        originals = work["initial_bindings"]
    bound = state["bindings"]
    replacements = {r["task_id"]: r["replacement"] for r in link["orders"]}
    if link.get("development_recovery") and "development_return" in work:
        returned = link["on_return"]
        replacements[returned["task"]] = returned["stamp"]
    require(link["iteration"] == work["iteration"] == work["receipt"]["iteration"]
            and state["authorization"] == planning.engineering_grant(state)
            and link["actors"][0] == state["spec"]["lead"] and link["expires_at"] == state["spec"]["expires_at"]
            and {r["task_id"]: r["original"] for r in link["orders"]} == {k: b["stamp"] for k, b in originals.items()}
            and replacements == {k: bound[k]["stamp"] for k in originals}
            and bound.keys() == originals.keys() | work.get("delegated", {}).keys(), "changed mission link", 403)
    previous = work.get("dispatch_history", {}).get("link") or link
    for aid, tid in ({} if link.get("development_recovery") else previous["expired"]).items():
        attempt = get(db, "attempts", aid)
        require(tid in originals and attempt["task_id"] == tid and attempt["status"] == "CANCELLED"
                and attempt["capability_id"] == work["initial_bindings"][tid]["handoff"]["receiver"]
                and get(db, "tasks", tid)["attempt_ids"][0] == aid and attempt["lease_expires_at"] is None
                and not attempt["review_id"] and not attempt["artifact_ids"] and not attempt["evidence_ids"],
                "retired lease changed", 403)
    verify_controls(db, state, link)


def verify_controls(db, state, link):
    workers = {k for branch in delegation.branches(state) for k in branch["workers"]}
    require(workers == link["controls"].keys() == link["proofs"].keys(), "incomplete isolation checks", 403)
    for worker in workers:
        proof = governance.proof_for(db, participant(db, worker))
        require(proof and fingerprint(proof) == link["proofs"][worker] and proof["verified"] == link["controls"][worker]
                and proof["build"] == link["build"], "reconnected worker proof withdrawn", 403)
