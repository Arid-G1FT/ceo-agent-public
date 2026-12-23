"""First native planning enrollment on a direct workbench registration.

A service-selected private controller supplies the frozen brief. A distinct owner
funding decision covers only the initial probes and conditional opening of planning.
"""
from copy import deepcopy

from packages.contracts.schemas import now
from services.coordinator.core import require_local
from . import local_workbench, native_admission, planning
from .host_common import fingerprint, get, locked, reject_secret
from .planning import participant, require
from .planning.contracts import Brief
from .planning.engineering import Intake


def _intent(db, team):
    from .native_receipt import _events

    pid = team.pid
    require_local(db, pid)
    driver = native_admission.controller_driver(team)
    require(driver.harness == "dsh" and getattr(team, "mode", None) == "INITIAL"
            and team.build == local_workbench.RUNNING_BUILD and bool(team.build)
            and team.instance == get(db, "settings", local_workbench.INSTANCE)["instance"]
            and bool(team.launch_ref) and planning._enabled(), "initial native controller unavailable", 403)
    state, project = get(db, "planning_cases", pid), get(db, "projects", pid)
    work = state.get("engineering", {})
    require(state["stage"] == "SCOPING" and not state["authorization"] and not state["revoked"]
            and not state["calls"] and not state["bindings"] and not state["pending"]
            and work.get("source") is None and bool(work.get("scope"))
            and not any(k in work for k in ("initial_roster", "succession", "receipt",
                                            "execution", "execution_link", "iteration"))
            and project["status"] == "DRAFT" and state["input"] == planning.project_input(project)
            and not db.list("tasks", "project_id", pid)
            and not db.list("responsibility_nodes", "project_id", pid),
            "expected an unassigned new local project and saved scope", 409)
    meta = project["metadata"]
    require(set(meta) == {"execution_mode", "engineering"} and meta["execution_mode"] == "host"
            and set(meta["engineering"]) == {"request"}, "not an initial workbench registration", 403)
    req = meta["engineering"]["request"]
    require(set(req) == {"key", "goal"} and Intake.model_validate(req).goal == project["goal"],
            "not the original new-project request", 403)
    goals = db.list("goals", "project_id", pid)
    require(len(goals) == 1 and goals[0]["description"] == req["goal"] and goals[0]["status"] == "PENDING",
            "registration goal changed", 403)
    goals = db.list("goals", "project_id", pid)
    require(len(goals) == 1 and goals[0]["description"] == req["goal"] and goals[0]["status"] == "PENDING",
            "registration goal changed", 403)
    registrations = [e for e in _events(db, pid) if e["event_type"] == "ENGINEERING_REGISTERED"]
    require(len(registrations) == 1 and registrations[0]["payload"] == {"request": fingerprint(req)},
            "original registration unavailable", 403)
    config = Brief.model_validate_json(team.initial_brief_json)
    require(config.search_until > now() and len(config.executors) >= 2, "initial plan expired or incomplete", 403)
    spec = config.model_dump(mode="json")
    people = [config.lead, *config.executors, config.reviewer, *(e.actor for e in config.experts)]
    require(list(team.actors) == people and len(set(people)) == len(people),
            "different lead, manager, executor and reviewer required", 403)
    manifest = team.bootstrap_manifest()
    proposed = manifest["roles"]
    require(manifest["project_id"] == pid and manifest["instance"] == team.instance
            and manifest["build"] == team.build and manifest["launch_ref"] == team.launch_ref
            and manifest["revision"] == state["version"] and len(proposed) == len(people)
            and len({r["sid"] for r in proposed}) == len(people)
            and [r["role"] for r in proposed] == [
                "lead", "manager", *["worker"] * (len(config.executors) - 1), "reviewer",
                *["expert"] * len(config.experts)], "changed staged native roster or draft", 403)
    details = {"kind": "INITIAL", **native_admission.source_stamp(driver),
               "project_id": pid, "instance": team.instance, "build": team.build,
               "version": state["version"], "launch_ref": team.launch_ref,
               "original": fingerprint(req), "registration_event": registrations[0]["event_id"],
               "input": state["input"], "scope": work["scope"], "brief": spec,
               "replacement": fingerprint(spec), "manifest_digest": fingerprint(manifest),
               "proposed_roles": [{"role": r["role"], "sid": r["sid"], "actor": k, "provider": r["provider"],
                                   "model": r["model"], "effort": r["effort"]}
                                  for r, k in zip(proposed, people, strict=True)],
               "planning_only": True, "external_funding_authority": "SEPARATE_EXPLICIT_PROBE_GRANT",
               "execution_authority": "NONE"}
    reject_secret([state["input"], spec, work["scope"]])
    return state, details


def proposed_intent(db, team):
    """Private owner dialog. Proposed roles are not observed seats or a planning grant."""
    _, details = _intent(db, team)
    return {**details, "digest": fingerprint(details)}


def _read(db, team):
    from .native_team import role_names
    state, details = _intent(db, team)
    driver = native_admission.controller_driver(team)
    spec, people = details["brief"], list(team.actors)
    claims = [participant(db, k) for k in people]
    identities = [c["identity"] for c in claims]
    require(all(i["harness"] == driver.harness for i in identities)
            and all(len({i[k] for i in identities}) == len(people)
                    for k in ("agent_id", "provider_session_id"))
            and driver.matches_roster(team, claims), "initial roster no longer matches native sources", 403)
    roles = [{"role": r, "actor": a, "agent": c["identity"]["agent_id"], "model": c["model"],
              "declaration": fingerprint(c)} for r, a, c in zip(role_names(spec), people, claims, strict=True)]
    require(all(p["sid"] == c["identity"]["provider_session_id"] and p["model"] == c["model"]
                for p, c in zip(details["proposed_roles"], claims, strict=True)),
            "verified native source differs from the initial proposal", 403)
    details = {**details, "intent_digest": fingerprint(details), "roles": roles}
    return state, details, fingerprint(details)


def _open(db, team, state, current, stamp, *, funding):
    receipt = {k: current[k] for k in ("kind", "project_id", "instance", "build", "version", "launch_ref",
                                       "original", "registration_event", "replacement", "roles", "intent_digest",
                                       "manifest_digest", "seat_source_v1", "planning_only")}
    receipt.update(method="WINDOWS_HELLO_INITIAL", actors=list(team.actors), digest=stamp,
                   verified_at=funding["verified_at"], owner_bootstrap_digest=funding["digest"])
    draft = deepcopy(state["engineering"])
    draft.update(initial_roster=receipt, scope_version=state["version"])
    planning._open(db, team.pid, current["brief"], draft)
    return receipt


def activate_bootstrap(db, team, *, intent_digest):
    """Consumed prior consent and the new planning grant commit (or roll back) together."""
    from . import native_bootstrap_meter
    with db.transaction():
        locked(db)
        state, details, stamp = _read(db, team)
        require(details["intent_digest"] == intent_digest and native_admission.confirmed(team),
                "registered intent or proof no longer matches", 403)
        verified = native_bootstrap_meter.consume_initial(db, team, intent_digest=intent_digest)
        require(verified["intent_digest"] == intent_digest, "wrong original consent", 403)
        return _open(db, team, state, details, stamp, funding=verified)


def workbench_view(db, team):
    """No model calls or owner prompts on GET; never publish private brief bodies."""
    from . import native_bootstrap_meter as funds
    status = funds.bootstrap_state(db, team)
    phase = status["status"]
    if phase in {"HELD", "CONSUMED", "EXPIRED_OR_CHANGED"}:
        return {"status": "BLOCKED", "reason": "INITIAL_BOOTSTRAP_" + phase,
                "launch_ref": team.launch_ref, "bootstrap_status": phase}
    require(phase in {"NO_GRANT", "READY", "ALL_OBSERVED"}, "unknown initial enrollment stage", 403)
    intent = proposed_intent(db, team)
    if phase == "NO_GRANT":
        offer = funds.preview(db, team, expires_at=team.bootstrap_expires_at)
        digest, expires = offer["digest"], offer["expires_at"]
        if getattr(team, "_initial_presented_digest", None) == digest:
            # A rejected, expired, interrupted or indeterminate dialog is not an
            # invitation to present it again. A fresh deliberate launch has a new
            # launch nonce; no project, grant or enrollment is created by a restart.
            reason = "OWNER_PROMPT_PENDING" if getattr(team, "_initial_prompt_pending", False) else "NEW_LAUNCH_REQUIRED"
            return {"status":"BLOCKED","reason":reason,"launch_ref":team.launch_ref,"bootstrap_status":reason}
    else:
        digest, expires = status["digest"], status["expires_at"]
    roles = [{"role": r["role"], "agent": r["sid"], "model": r["model"]} for r in intent["proposed_roles"]]
    return {"status": "INITIAL_BOOTSTRAP_READY", "bootstrap_status": phase, "roles": roles,
            "digest": digest, "launch_ref": team.launch_ref, "expires_at": expires}


def workbench_act(db, team, *, digest, consent_sha, on_verified=None):
    """One bounded native prompt, then actual probes; recovery never re-unlocks a browser."""
    from . import native_bootstrap_meter as funds
    shown = workbench_view(db, team)
    require(shown["status"] == "INITIAL_BOOTSTRAP_READY" and shown["digest"] == digest,
            "refresh initial enrollment", 403)
    if shown["bootstrap_status"] == "NO_GRANT":
        from .workbench_owner import _PROMPT
        require(_PROMPT.acquire(blocking=False), "owner confirmation already pending", 409)
        try:
            require(workbench_view(db,team) == shown, "refresh initial owner decision", 409)
            team._initial_presented_digest,team._initial_prompt_pending = digest,True
            try:
                funds.approve(db, team, expires_at=team.bootstrap_expires_at, digest=digest, consent_sha=consent_sha)
            finally:
                team._initial_prompt_pending = False
        finally:
            _PROMPT.release()  # Never hold during paid work, or an open DB transaction over the OS UI.
    for _ in range(len(team.actors) + 1):
        state = funds.bootstrap_state(db, team)
        require(state["status"] in {"READY", "ALL_OBSERVED"} and state["digest"] == digest,
                "initial probe status changed or needs reconciliation", 409)
        if state["status"] == "ALL_OBSERVED":
            break
        indices = state["indices"]
        require(len(indices) == len(team.actors)
                and [i["index"] for i in indices] == list(range(len(team.actors)))
                and all(i["status"] in {"OBSERVED", "UNPROBED"} for i in indices),
                "unfinished initial probe requires reconciliation", 409)
        remaining = [i["index"] for i in indices if i["status"] == "UNPROBED"]
        require(remaining, "initial probe receipt not available", 409)
        index = remaining[0]
        funds.probe(db, team, index)
        after = funds.bootstrap_state(db, team)
        require(after["status"] in {"READY", "ALL_OBSERVED"} and after["digest"] == digest
                and any(i["index"] == index and i["status"] == "OBSERVED" for i in after["indices"]),
                "unreconciled initial probe; not retrying", 409)
    else:
        require(False, "native probe count exceeded initial roster", 409)
    team.finish_bootstrap()
    # No existing owner window is restored by an idempotent HTTP request.
    # This approval explicitly covers conditional first planning only.
    return activate_bootstrap(db, team, intent_digest=proposed_intent(db, team)["digest"])
