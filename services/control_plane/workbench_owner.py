"""Local, interactive approval of one independently reviewed implementation scope."""
from services.control_plane.native_admission import original_binding

from datetime import datetime
import json
from threading import Lock
from typing import Literal

from fastapi import HTTPException
from pydantic import Field, PositiveInt

from packages.contracts.schemas import new_id, now
from services.control_plane import governance, planning
from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from services.control_plane.local_workbench import INSTANCE
from services.control_plane.planning import delivery, feedback, original, participant, persist, require
from services.control_plane.planning.contracts import Cap, Form, Key, Text
from services.control_plane.round_receipts import approval_verification_time
from services.coordinator.core import require_local

_PROMPT = Lock()


class Action(Form):
    action: Literal["approve", "return"]
    digest: Cap
    test_digest: Cap | None = None
    reason: str = Field(default="", max_length=2000)
    choice_id: str | None = Field(default=None,max_length=36, pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class Objection(Form):
    objection: Key
    version: PositiveInt
    rationale: Text


class Revocation(Form):
    digest: Cap
    reason: Text


def resolve(db, native, command, consent_sha, *, on_verified=None):
    """CEO decisions and new experiment observations require the operator, not the coordinator."""
    from services.control_plane import native_planning, windows_consent
    reject_secret(command.rationale)
    require(_PROMPT.acquire(blocking=False), "owner confirmation already pending")
    try:
        def check():
            state = native_planning.verify(db, native)
            planning.live(db, state)
            issue = next((b for b in state["blockers"] if b["id"] == command.objection), None)
            require(state["version"] == command.version and state["stage"] in ("PROPOSE", "CHANGE_DRAFT")
                    and not state["pending"] and issue and not issue.get("pending_test")
                    and issue["id"] in planning.panel.unresolved(state)
                    and (issue["issue"] == "CEO" or state["stage"] == "PROPOSE" and issue["issue"] == "TEST"),
                    "refresh the unresolved objection")
            return state, issue

        state, issue = check()
        pid = native.pid
        decision = issue["issue"] == "CEO"
        method = "CEO" if decision else "EXPERIMENT"
        title = f"CEO Agent · {'机主裁决' if decision else '确认实验记录'} · {pid} · v{command.version}"
        data = {"objection": issue, "response": command.rationale, "instance": native.instance, "build": native.build}
        windows_consent._confirm(db.path, consent_sha, title, title + windows_consent.notice(on_verified)
                                 + "\r\n只处理这条异议，未批准实施。以下为待核对资料。\r\n"
                                 + json.dumps(data, ensure_ascii=False, indent=2))
        with db.transaction():
            locked(db)
            current, item = check()
            require(item == issue and state["authorization"] == current["authorization"], "objection changed")
            evidence = issue["evidence"]
            run = None
            if not decision:
                key = "observation-" + fingerprint(data)[:24]
                evidence = [key]
                run = {"id": key, "kind": "EXPERIMENT", "summary": command.rationale,
                       "version": fingerprint([pid, issue["id"], key, command.rationale])}
            with native_planning.session(current, "OWNER"):
                result = planning.panel.resolve(db, pid, issue["id"], method, evidence, command.rationale, experiment=run)
            db.event(pid, "WORKBENCH_UPDATED", {"objection": issue["id"], "method": "WINDOWS_HELLO",
                     "digest": fingerprint(data), "at": now().isoformat()}, new_id())
            if on_verified:
                on_verified()
            return result
    finally:
        _PROMPT.release()


def require_connected(db, pid, native):
    if original_binding(get(db, "planning_cases", pid).get("engineering", {})):
        from services.control_plane.native_planning import verify
        require(native and native.pid == pid, "original live session required", 403)
        verify(db, native)


def preview(db, pid, build, instance, *, native=None):
    from services.control_plane import native_controls
    state = get(db, "planning_cases", pid)
    require_local(db, pid)
    from . import native_implementation_generation as ig
    if state.get("engineering",{}).get("cold_held_original"):
        require(type(native) is ig.DshImplementationTeam,"same recovered project needs its verified new implementation seats",403)
    if type(native) is ig.DshImplementationTeam:
        return ig.offered(db,native,state,pid,build,instance)
    require("engineering" in state and state["stage"] in ("AWAITING_APPROVAL", "CHANGE_APPROVAL")
            and get(db, "settings", INSTANCE)["instance"] == instance, "no matching proposal")
    plan = delivery._verified(db, state, state["decision"], preview=True)
    proposal = delivery.checked(db, state)
    spec = state["spec"]
    scope = state["engineering"]["scope"]
    require(state["authorization"] == planning.engineering_grant(state),
            "planning scope changed")
    actors = [spec["lead"], spec["reviewer"], *spec["executors"]]
    people = {k: participant(db, k) for k in actors}
    controls = {}
    blocked = []
    pending = {}
    source = None
    initial = original_binding(state["engineering"]) and state["stage"] == "AWAITING_APPROVAL"
    if initial:
        try:
            source = native_controls.baseline(state, plan, proposal["assignments"], native)
        except HTTPException:
            blocked.append({"task": "基线", "missing": ["原始目录与本轮副本路径不匹配"]})
    if iteration := state["engineering"].get("iteration"):
        from services.control_plane.host import TaskProposal
        from .planning.delegation import charter
        from .planning.iteration import fresh
        if initial:
            fresh(db, pid, iteration["workspace"])
        for branch in iteration["branches"]:
            for actor in branch["workers"]:
                require(not db.list("settings", "setting_id", "verified-host:" + fingerprint(people[actor])),
                        "unexpected prior worker control record", 403)
                base = iteration["workspace"]
                rules = charter([base, *iteration["sources"]], [base + "/" + branch["key"]])
                pending[actor] = [TaskProposal(key=branch["key"], node=branch["key"], title=branch["title"],
                                               description=branch["brief"], charter=rules)]
    for task in plan.tasks:
        actor = proposal["assignments"][task.key]["receiver"]
        if not task.charter.require:
            continue
        proof = governance.proof_for(db, people[actor])
        missing = set(task.charter.require) - proof.get("verified", {}).keys()
        if initial and not db.list("settings", "setting_id", "verified-host:" + fingerprint(people[actor])):
            pending.setdefault(actor, []).append(task)
            continue
        if missing or proof.get("build") != build:
            blocked.append({"task": task.key, "missing": sorted(missing) or ["build"]})
        else:
            controls[actor] = fingerprint(proof)
    result = {
        "instance": instance, "build": build, "project_id": pid, "version": state["version"],
        "project": state["input"], "scope": scope, "proposal": state["proposal"],
        "decision": state["decision"], "expires_at": spec["expires_at"],
        "budget": planning.execution_budget(state), "plan": plan.model_dump(mode="json"),
        "lead": spec["lead"], "reviewer": spec["reviewer"], "actors": {
            k: {"agent": row["identity"]["agent_id"], "declaration": fingerprint(row)}
            for k, row in people.items()},
        "assignments": proposal["assignments"], "risks": proposal["risks"],
        "proofs": controls, "blocked": blocked, "notice": planning.NOTICE,
    }
    if initial:
        from .planning.staffing import managed_solo_stamp
        if stamp := managed_solo_stamp(state):
            result["managed_solo"] = stamp
    if iteration:
        result["iteration"] = iteration
        if initial and (tests := planning.panel.pending_tests(state)):
            result.update(pending_tests=tests, test_digest=fingerprint(tests))
    if source:
        result["baseline"] = source
    if pending:
        reports = result["control_reports"] = {}
        for actor, tasks in pending.items():
            try:
                reports[actor] = native_controls.report(state, actor, people[actor], tasks, native)
            except (HTTPException, KeyError, TypeError, ValueError):
                blocked.extend({"task": task.key, "missing": task.charter.require} for task in tasks)
    if state["stage"] == "CHANGE_APPROVAL":
        change = state["changes"][state["current_change"]]
        receipt = state["engineering"]["receipt"]
        require((receipt["build"], receipt["instance"]) == (build, instance), "release changed", 403)
        draft = original(db, state, change["draft"])
        review = original(db, state, change["review"])
        require(review["verdict"] == "ACCEPT" and review["proposal"] == change["proposal"]
                and feedback._proof(db, state, change["draft"], draft) == change["proposal"]
                and fingerprint([change["proposal"], change["review"], review]) == change["decision"],
                "revision review changed")
        result.update(proposal=change["proposal"], decision=change["decision"],
                      delta=feedback.delta(db, state), changes=draft["updates"], reason=draft["reason"])
        require(result["delta"], "nothing to expand")
    return {**result, "digest": fingerprint(result)}


def verify_owner(db, shown, command, consent_sha):
    from services.control_plane.windows_consent import verify
    verify(db.path, shown, command, consent_sha)


def implementation(db, state, build, instance):
    """Show the recorded approval and expose a stop request only for its current active scope."""
    work = state["engineering"]
    receipt = work["receipt"]
    pid = state["project_id"]
    project_status = get(db, "projects", pid)["status"]
    expires_at = receipt.get("expires_at", state["spec"]["expires_at"])
    increments = [{k: entry[k] for k in ("digest", "verified_at", "delta")}
                  for change in state.get("changes", {}).values() if change.get("result")
                  and (entry := change.get("receipt")) and "delta" in entry]
    result = {"scope": receipt["scope"], "expires_at": expires_at, "digest": receipt["digest"],
              "verified_at": receipt["verified_at"], "status": "INACTIVE", "increments": increments}
    if work.get("implementation_generation"):
        from .native_implementation_generation import funding
        result["execution_cost"]=funding().readback(db,pid)
        runs=db.list("settings","setting_id","owner:implementation-run:"+receipt["digest"])
        if runs:
            result["signed_run"]={"status":runs[0]["status"],"observed_turns":runs[0]["turns"]}
    if state["revoked"]:
        result.update(status="REVOKED", revocation=work.get("revocation"))
    elif project_status == "COMPLETED":
        result["status"] = "COMPLETED"
    elif datetime.fromisoformat(expires_at) <= now():
        result["status"] = "EXPIRED"
    elif (project_status == "ACTIVE" and receipt["project_id"] == pid and receipt["instance"] == instance
          and work.get("execution_link", receipt)["build"] == build and receipt["scope"] == work["scope"]
          and state.get("activation", {}).get("decision") == state["approval"] == state["decision"] == receipt["decision"]):
        result["status"] = "ACTIVE"
        result["revoke_digest"] = fingerprint(["revoke", build, instance, pid, result, state["authorization"],
                                               {key: bound["stamp"] for key, bound in state["bindings"].items()}])
    return result


def implementation_readback(db, state, build, instance):
    """Redact uncertain approval evidence without changing the original stop target."""
    receipt = state["engineering"]["receipt"]
    if "verified_at" not in receipt:
        # A missing field never had a stop reference. Do not synthesize one.
        return {"status": "UNVERIFIED"}
    entries = [entry for change in state.get("changes", {}).values() if change.get("result")
               and (entry := change.get("receipt")) and "delta" in entry]
    if any("verified_at" not in entry for entry in entries):
        # Only the main approval can be read through the strict projection.
        # Its stop reference would describe a different history and cannot be used.
        current = implementation(db, {**state, "changes": {}}, build, instance)
        current.pop("revoke_digest", None)
    else:
        # Even malformed values participate in the original stop reference.
        current = implementation(db, state, build, instance)
    if approval_verification_time(receipt) is not None:
        valid, pending = [], []
        for position, entry in enumerate(entries, 1):
            if approval_verification_time(entry) is None:
                pending.append({"position": position, "status": "UNVERIFIED", "reason": "APPROVAL_TIME_UNAVAILABLE"})
            else:
                valid.append({k: entry[k] for k in ("digest", "verified_at", "delta")})
        if pending:
            current.update(increments=valid, unverified_increments=pending)
        return current
    result = {"status": "UNVERIFIED"}
    if "revoke_digest" in current:
        result["revoke_digest"] = current["revoke_digest"]
    return result


def revoke(db, pid, build, instance, command, consent_sha):
    from services.control_plane import windows_consent

    reject_secret(command.reason)
    require(get(db, "settings", INSTANCE)["instance"] == instance, "wrong Kernel instance", 403)

    def current():
        require_local(db, pid)
        state = get(db, "planning_cases", pid)
        require(state.get("engineering", {}).get("receipt"), "no workbench implementation approval", 403)
        return state, implementation(db, state, build, instance)

    require(_PROMPT.acquire(blocking=False), "owner confirmation already pending")
    try:
        state, shown = current()
        saved = state["engineering"].get("revocation")
        if state["revoked"] and saved:
            require((saved["project_id"], saved["instance"], saved["build"], saved["digest"], saved["reason"])
                    == (pid, instance, build, command.digest, command.reason), "approval already revoked")
            return saved
        require(shown.get("revoke_digest") == command.digest, "refresh the active authorization")
        windows_consent.revoke(db.path, pid, shown, command.reason, consent_sha)
        with db.transaction():
            locked(db)
            state, exact = current()
            require(exact == shown and get(db, "settings", INSTANCE)["instance"] == instance,
                    "authorization changed during verification")
            receipt = {"project_id": pid, "instance": instance, "build": build, "digest": command.digest,
                       "approval": shown["digest"], "verified_at": now().isoformat(), "method": "WINDOWS_HELLO",
                       "reason": command.reason, "revoked": True}
            state["engineering"]["revocation"] = receipt
            state.update(revoked=True, stop_reason=command.reason)
            persist(db, state, "PLANNING_REVOKED", receipt=command.digest)
            return receipt
    finally:
        _PROMPT.release()


def _replay(db, pid, build, instance, command):
    state = get(db, "planning_cases", pid)
    receipt = state.get("engineering", {}).get("receipt")
    if receipt and receipt["digest"] != command.digest:
        receipt = next((c["receipt"] for c in state.get("changes", {}).values()
                        if c.get("receipt", {}).get("digest") == command.digest and c.get("result")), None)
    if not receipt:
        return None
    require(not state["revoked"] and command.action == "approve" and receipt["digest"] == command.digest
            and receipt.get("test_digest") == command.test_digest
            and receipt["build"] == build and receipt["project_id"] == pid and receipt["instance"] == instance
            and get(db, "settings", INSTANCE)["instance"] == instance
            and state.get("activation", {}).get("decision") == state.get("decision"),
            "scope already processed, refresh status")
    return receipt


def decide(db, pid, build, instance, command, consent_sha=None, *, on_verified=None, native=None):
    require((command.action == "return") == bool(command.reason), "return requires a reason", 422)
    reject_secret(command.reason)
    if saved := _replay(db, pid, build, instance, command):
        return saved
    require(_PROMPT.acquire(blocking=False), "owner confirmation already pending")
    try:
        if saved := _replay(db, pid, build, instance, command):
            return saved
        from . import native_implementation_generation as ig
        if type(native) is ig.DshImplementationTeam:
            shown=preview(db,pid,build,instance,native=native)
            return ig.approve(db,native,get(db,"planning_cases",pid),shown,command,consent_sha,on_verified)
        require_connected(db, pid, native)
        shown = preview(db, pid, build, instance, native=native)
        require(shown["digest"] == command.digest, "refresh the displayed scope")
        expected_tests = shown.get("test_digest") if command.action == "approve" else None
        require(command.test_digest == expected_tests, "请核对待确认的实验记录。", 403)
        require(command.action == "return" or not shown["blocked"], "missing host controls", 403)
        # Do not hold the SQLite writer lock while the human checks the Windows dialog.
        verify_owner(db, shown, command, consent_sha)
        require_connected(db, pid, native)
        with db.transaction():
            locked(db)
            if native and original_binding(get(db, "planning_cases", pid).get("engineering", {})):
                require(native.live(), "native connection closed", 403)
            require(preview(db, pid, build, instance, native=native) == shown, "scope changed during verification")
            state = get(db, "planning_cases", pid)
            decision = shown["decision"]
            stamp = {"digest": command.digest, "decision": decision, "verified_at": now().isoformat(),
                     "method": "WINDOWS_HELLO", "action": command.action}
            if command.action == "return":
                state["history"].append({**stamp, "returned": decision, "reason": command.reason})
                if "delta" in shown:
                    change = state["changes"][state["current_change"]]
                    change.update(return_reason=command.reason, decision=None)
                    state.update(stage="CHANGE_DRAFT")
                else:
                    state.update(approval=None, decision=None, stage="PROPOSE", return_reason=command.reason)
                persist(db, state, "PLANNING_RETURNED", decision=decision)
                if on_verified:
                    on_verified()
                return {"stage": state["stage"], **stamp}
            receipt = {**stamp, "stage": "ACTIVE", **{k: shown[k] for k in
                       ("instance", "project_id", "build", "version", "proposal", "scope", "proofs", "expires_at")}}
            if "delta" in shown:
                receipt["delta"] = shown["delta"]
                state["changes"][state["current_change"]]["receipt"] = receipt
                persist(db, state, "PLANNING_APPROVED", decision=decision, receipt=command.digest)
                feedback.reapprove(db, pid, decision)
                if on_verified:
                    on_verified()
                return receipt
            if "iteration" in shown:
                if expected_tests:
                    receipt["test_digest"] = expected_tests
                receipt["iteration"] = shown["iteration"]
                receipt["expires_at"] = shown["expires_at"]
            if "managed_solo" in shown:
                receipt["managed_solo"] = shown["managed_solo"]
            if "baseline" in shown:
                receipt["baseline"] = shown["baseline"]
            if reports := shown.get("control_reports"):
                receipt["control_reports"] = reports
                receipt["proofs"] = dict(receipt["proofs"])
                for actor, report in reports.items():
                    proof = governance.attest(db, actor, report["verified"],
                                              datetime.fromisoformat(shown["expires_at"]), build)
                    receipt["proofs"][actor] = fingerprint(proof)
            state["engineering"]["receipt"] = receipt
            state.update(stage="APPROVED", approval=decision)
            persist(db, state, "PLANNING_APPROVED", decision=decision, receipt=command.digest)
            delivery.activate(db, pid, decision)
            if on_verified:
                on_verified()
            return receipt
    finally:
        _PROMPT.release()
