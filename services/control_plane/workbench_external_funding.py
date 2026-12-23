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


def historical_hold(db, state, team=None):
    """Read only the exact original, owner-funded, pending planning booking.

    This does not evaluate a fresh offer, call any model, or turn an old approval
    into authority. A disconnected service (or one with no bank at all) can read it.
    """
    import json
    from .native_dsh_interruption import suspended_planning, peek_original_usage
    try:
        pid, key = state["project_id"], state.get("pending")
        if state.get("revoked") or not state.get("authorization") or not isinstance(key, str):
            return None
        roster = native_admission.original_binding(state["engineering"])
        if not (roster and roster.get("kind") == "INITIAL" and roster.get("seat_source_v1") == "dsh"
                and roster.get("method") == "WINDOWS_HELLO_INITIAL" and roster.get("owner_bootstrap_digest")
                and roster.get("project_id") == pid):
            return None
        rows = db.list("settings", "setting_id", external._row_id(pid, key))
        grants = db.list("settings", "setting_id", external._OWNER + pid)
        if len(rows) != 1 or len(grants) != 1:
            return None
        row, owner = rows[0], grants[0]
        terms, original = owner["terms"], row["original"]
        if not (row["phase"] == "STARTED" and row["kind"] == "planning" and row["project_id"] == pid
                and row["key"] == key and terms["mode"] == external.MODE and terms["project_id"] == pid
                and terms["launch"] == roster["launch_ref"] and terms["build"] == roster["build"]
                and terms["instance"] == roster["instance"] and terms["authorization"] == state["authorization"]
                and row["direct_window"] == terms["digest"] == fingerprint({k:v for k,v in terms.items() if k!="digest"})
                and owner["stamp"] == fingerprint([external.MODE,pid,terms["digest"]])
                and row["actor"] in roster["actors"]
                and any(s["actor"] == row["actor"] and s["session"] == row["session"] for s in terms["seats"])):
            return None
        calls = [c for c in state["calls"] if c["ticket"] == key]
        if len(calls) != 1 or calls[0]["actor"] != row["actor"] or calls[0].get("receipt") or fingerprint(calls[0]) != original:
            return None
        with db.connect() as conn:
            hit = conn.execute("SELECT data FROM events WHERE project_id=? AND event_id=?", (pid,owner["stamp"])).fetchone()
        event = json.loads(hit["data"]) if hit else {}
        if (event.get("event_type") != "NATIVE_EXTERNAL_WINDOW_APPROVED" or
                event.get("payload") != {"digest":terms["digest"], "method":"WINDOWS_HELLO"}):
            return None
        blocked = suspended_planning(db, state)
        if blocked and team is not None and team.pid == pid:
            if result := peek_original_usage(db, team, key):
                blocked["interruption"]["original_usage"] = result
        if blocked is not None:
            from .dsh_historical_accounting import project_report
            blocked["host_token_report"] = project_report(db,pid)
        return blocked
    except (HTTPException, KeyError, IndexError, ValueError, TypeError, AttributeError):
        return None  # No verified history, not a reason to offer fresh funding.


def view(db, team, state):
    if not offered(team, state):
        return None
    try:
        # A dead seat cannot reconstruct a *live grant*. Its original durable
        # hold can still be read without authorizing, launching or retrying anything.
        blocked = historical_hold(db, state, team)
        if blocked is not None:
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
    from .dsh_historical_accounting import project_report
    return dict(status=status, host_token_report=project_report(db,team.pid) if approved else None, digest=terms["digest"],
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
