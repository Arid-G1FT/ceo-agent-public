"""Owner presentation only for an already admitted, isolated DSH project."""
from datetime import datetime, timedelta
from fastapi import HTTPException
from pydantic import UUID4

from . import native_admission, native_direct_meter as external, workbench_owner
from .host_common import fingerprint, locked
from .planning import require
from .planning.contracts import Cap, Form


class Choice(Form):
    digest: Cap
    # An idempotency key per deliberate click, never a credential.
    choice_id: UUID4


def offered(team, state):
    return bool(team and getattr(team, "mode", None) == "INITIAL"
                and getattr(team, "seat_verifier", None) is native_admission.DSH
                and getattr(team, "direct_external_project_id", None) == team.pid == state["project_id"]
                and not state["revoked"] and state["stage"] != "SCOPING"
                and state.get("authorization") and state["engineering"].get("initial_roster"))


def _args(db, team, state):
    from .native_planning import bound_roster
    require(offered(team, state), "no initial DSH external policy for this project", 403)
    bound_roster(db, team)  # Revalidates original grant, exact launch, roster, and source.
    initial = native_admission.original_binding(state["engineering"])
    require(initial and initial["method"] == "WINDOWS_HELLO_INITIAL"
            and initial.get("owner_bootstrap_digest") and native_admission.confirmed(team),
            "original admitted seats and owner verification required", 403)
    manifest = team.bootstrap_manifest()
    limits = {seat["sdk_output_tokens"] for seat in manifest["roles"]}
    require(len(limits) == 1 and len(manifest["roles"]) == len(team.actors)
            and manifest["project_id"] == team.pid and manifest["instance"] == team.instance
            and manifest["build"] == team.build and manifest["launch_ref"] == team.launch_ref
            and fingerprint(manifest) == initial.get("manifest_digest"),
            "original external model configuration changed", 403)
    spec = state["spec"]
    return dict(logical_turns=min(96, spec["budget"]["requests"] + spec["execution_budget"]["requests"]),
                sdk_output_tokens=limits.pop(),
                expires_at=min(datetime.fromisoformat(initial["verified_at"]) + timedelta(hours=8),
                               datetime.fromisoformat(spec["expires_at"])))


def _offer(db, team, state):
    args = _args(db, team, state)
    terms = external.preview(db, team, **args)
    existing = db.list("settings", "setting_id", external._OWNER + team.pid)
    if existing:
        require(external._verified_window(db, team) == terms, "current external window terms differ", 409)
    return args, terms, bool(existing)


def view(db, team, state):
    if not offered(team, state):
        return None
    try:
        # A dead seat cannot reconstruct a *live grant*. Its original durable
        # hold can still be read without authorizing, launching or retrying anything.
        from .native_dsh_interruption import suspended_planning, peek_original_usage
        blocked = suspended_planning(db, state)
        if blocked is not None:
            if result := peek_original_usage(db, team, state["pending"]):
                blocked["interruption"]["original_usage"] = result
            return blocked
        _, terms, approved = _offer(db, team, state)
    except (HTTPException, KeyError, IndexError, ValueError, TypeError):
        # Do not disclose a stale digest or produce a new funding request on reconnect.
        return {"status": "UNAVAILABLE"}
    status = "NEEDS_CONFIRMATION"
    slot = db.list("settings", "setting_id", _slot(team))
    if slot and slot[0]["active"]:
        status = "CONFIRMING"
    if approved:
        rows = db.list("settings", "direct_window", terms["digest"])
        if any(row["phase"] not in {"OBSERVED", "NEVER_SENT"} for row in rows):
            status = "UNSETTLED"
        elif sum(row["phase"] == "OBSERVED" for row in rows) >= terms["limits"]["logical_turns"]:
            status = "EXHAUSTED"
        else:
            status = "APPROVED"
    return dict(status=status, digest=terms["digest"],
                limits=terms["limits"], provider=terms["provider"], model=terms["model"], reasoning=terms["reasoning"],
                bill_status=terms["external_cost_status"])


def _slot(team):
    return "workbench:external-presenting:" + team.pid


def _present(db, team, key, binding):
    """Fence each request before the OS call, including across process loss. Never mint a grant."""
    with db.transaction():
        locked(db)
        require(not db.list("settings", "setting_id", key), "previous click already presented; refresh and click again", 409)
        name = _slot(team)
        rows = db.list("settings", "setting_id", name)
        require(not rows or not rows[0]["active"], "prior presentation unresolved; no new prompt", 409)
        db.insert("settings", dict(setting_id=key, binding=binding))
        if rows:
            row=rows[0]
            db.put("settings", {**row, "active":key}, expected_version=row["version"])
        else:
            db.insert("settings", dict(setting_id=name, active=key))


def _finished(db, team, key):
    # Called only on normal control returning from the OS presenter. An abandoned
    # process leaves the fence in place rather than guessing an owner decision.
    with db.transaction():
        locked(db)
        row=db.get("settings", _slot(team))
        require(row["active"] == key, "external confirmation fence changed", 409)
        db.put("settings", {**row, "active":None}, expected_version=row["version"])


def accept(db, team, *, digest, choice_id, window, consent_sha):
    """Caller serializes the live project. This financial confirmation unlocks no other action."""
    state = db.get("planning_cases", team.pid)
    args, terms, approved = _offer(db, team, state)
    require(digest == terms["digest"], "external window changed; refresh", 409)
    key = "workbench:external-click:" + fingerprint(str(choice_id))
    binding = fingerprint([team.pid, team.build, team.instance, digest, window])
    history = db.list("settings", "setting_id", key)
    require(not history or history[0]["binding"] == binding, "foreign funding click", 403)
    if not approved:
        require(workbench_owner._PROMPT.acquire(blocking=False), "owner confirmation already pending", 409)
        try:
            _present(db, team, key, binding)
            try:
                external.approve(db, team, **args, digest=digest, consent_sha=consent_sha)
            finally:
                _finished(db, team, key)
        finally:
            workbench_owner._PROMPT.release()
    return {"status": "APPROVED", "digest": digest}
