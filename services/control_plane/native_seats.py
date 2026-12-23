"""One explicit, short-lived delegation to the original private coordinator. Never a public rotate API."""
from copy import copy
from datetime import datetime
import os

from fastapi import HTTPException

from packages.contracts import schemas
from . import native_admission
from . import governance, native_checkpoint, native_development_recovery as development
from . import native_mission_recovery as missions, native_planning, native_receipt, native_reconnect, native_renewal
from . import native_seat_history as history, planning, windows_consent
from .host_common import fingerprint, get, locked
from .planning import require


def _epoch(team):
    try:
        return team.broker.epoch() if team.broker else None
    except (OSError, HTTPException):
        return None


def _enabled(team, policy):
    if (not policy["epoch"] or os.environ.get("CEO_AGENT_TEMPORARY_SEATS") != policy["scope"]
            or team.closed or team.login or policy["epoch"] != _epoch(team)):
        return False
    # Only an unavailable old transport may try the SAME sealed bank again.
    # The replacement must still prove the account and workspace before any state is changed.
    failure = getattr(team.client, "account_failure", None)
    return not team.account_failure and (not failure or failure == "CONNECTION_UNAVAILABLE" and not team.live())


def option(team, state, shown):
    if not (shown.get("correction") and team.broker and os.environ.get("CEO_AGENT_TEMPORARY_SEATS")):
        return None
    policy = history.policy(state, shown, _epoch(team))
    if _enabled(team, policy) and schemas.now() < datetime.fromisoformat(policy["expires_at"]):
        payload = {k: v for k, v in shown.items() if k != "digest"}
        return dict(policy=policy, digest=fingerprint(dict(payload, temporary=policy)))
    return None


def status(db, team, state):
    work = state["engineering"]
    grant = work["execution_link"]
    policy = grant["temporary"]
    details = dict(grant=grant["digest"], rotations=len(work.get("seat_links", [])), expires_at=policy["expires_at"])
    if state["revoked"] or state["stage"] != "ACTIVE" or get(db, "projects", team.pid)["status"] != "ACTIVE":
        return dict(details, state="ENDED")
    if work.get("seat_stop"):
        return dict(details, state="STOPPED")
    if schemas.now() >= datetime.fromisoformat(policy["expires_at"]):
        return dict(details, state="EXPIRED")
    if (team.build != grant["build"] or team.instance != grant["instance"] or team.desktop.sha != grant["desktop"]
            or not _enabled(team, policy)):
        return dict(details, state="UNAVAILABLE", stop_digest=history.stop_digest(state))
    return dict(details, state="ACTIVE", stop_digest=history.stop_digest(state))


def stop(db, team, digest, consent_sha):
    def checked():
        snapshot = get(db, "planning_cases", team.pid)
        require(snapshot.get("engineering", {}).get("execution_link", {}).get("temporary")
                and status(db, team, snapshot).get("stop_digest") == digest, "refresh seat status", 403)
        native_reconnect.validate(db, snapshot)
        return snapshot

    shown = checked()
    boundary = history.boundary(shown["engineering"])
    title = f"CEO Agent · 停用本轮自动接续 · {team.pid} · {digest[:12]}"
    pending = f"未结算请求 {boundary['pending']} 继续保留，不做结算或重发。" if boundary["pending"] else ""
    windows_consent._confirm(db.path, consent_sha, title, title +
        f"\r\n请核对本轮标识 {team.launch_ref}。仅停用之后的自动换席，现有席位、实施批准和全部原单保留。" + pending)
    with db.transaction():
        locked(db)
        state = checked()
        require(shown == state, "seat status changed", 403)
        work = state["engineering"]
        record = dict(method="WINDOWS_HELLO", digest=digest, **boundary, verified_at=schemas.now().isoformat())
        work["seat_stop"] = record
        planning.persist(db, state, "WORKBENCH_UPDATED", operation="stop_temporary", digest=fingerprint(record))
        native_reconnect.validate(db, get(db, "planning_cases", team.pid))
        return record


def _eligible(db, team, state):
    work = state["engineering"]
    grant = work.get("execution_link", {})
    require(grant.get("temporary") and status(db, team, state)["state"] == "ACTIVE",
            "temporary seat permission missing, expired or interrupted", 403)
    planning.live(db, state)
    require(not state.get("changes") and not work.get("requests") and not state["holds"] and not state["pending"]
            and not state["budget"]["reserved"] and not state["budget"]["cash_micros"]
            and not any(d["status"] == "PENDING" for d in db.list("decisions", "project_id", team.pid))
            and all(t["status"] in ("APPLIED", "REJECTED") and t["usage"]["status"] == "OBSERVED"
                    and not t.get("conflict") for t in work["execution"][grant["turns"]:]),
            "pending action, question or unknown usage", 403)
    team._require_profile()


def _checkpoint(db, team, state):
    _eligible(db, team, state)
    work = state["engineering"]
    # Also checked in the commit transaction if the owner paused during seat creation.
    require(work.get("autonomy", {}).get("mode") != "PAUSED", "paused dispatch must retain its seats", 403)
    grant = work["execution_link"]
    tasks, attempts = native_checkpoint.quiescent(db, team.pid, state)
    moved = {k: b for k, b in state["bindings"].items() if tasks[k]["status"] != "DONE"}
    change = grant["correction"]["task"]
    require(moved and all(tasks[k]["status"] == "READY" and tasks[k]["attempt_ids"] ==
                          (work["correction_history"]["task"]["attempt_ids"] if k == change else [])
                          for k in moved), "only unclaimed duties can change seats")
    require(set(attempts) == {a["attempt_id"] for k in state["bindings"] for a in db.list("attempts", "task_id", k)},
            "unaccounted claim", 403)
    newly_frozen = state["bindings"].keys() - set(grant["frozen"]) - moved.keys()
    if newly_frozen:
        history.verify_completed(db, state, newly_frozen, native_receipt.history(db, state, checkpoint=True))
    development._workspace(state, tasks, development._writes(work, tasks))
    return moved, fingerprint([state, tasks, attempts])


def _proposal(db, candidate, state):
    previous = native_reconnect.current(state)
    actors, _ = native_renewal.fresh_seats(db, candidate, previous)
    spec = missions.execution_roles(state["spec"], actors)
    driver = native_admission.controller_driver(candidate)
    roles = history.roles(db, previous, actors, driver=driver)
    mapping = dict(zip(previous["actors"], actors, strict=True))
    channel = dict(project_id=candidate.pid, instance=candidate.instance, build=candidate.build,
                   launch_ref=candidate.launch_ref)
    controls = missions.worker_controls(db, candidate, state, mapping, spec, channel)
    return dict(**channel, **native_admission.source_stamp(driver), desktop=candidate.desktop.sha, mission_recovery=True, expired={},
                previous=previous["digest"], grant=state["engineering"]["execution_link"]["digest"],
                method="DELEGATED_SAME_ROLE", roles=roles, actors=actors, replacement=fingerprint(spec),
                controls=controls)


def _commit(db, team, candidate, checkpoint):
    with db.transaction():
        locked(db)
        state = native_planning.bound_roster(db, team)
        moved, stamp = _checkpoint(db, team, state)
        require(stamp == checkpoint and native_admission.confirmed(candidate), "checkpoint changed during seat creation", 403)
        link = _proposal(db, candidate, state)
        work = state["engineering"]
        expires = datetime.fromisoformat(state["spec"]["expires_at"])
        proofs = {k: fingerprint(governance.attest(db, k, verified, expires, team.build))
                  for k, verified in link["controls"].items()}
        bindings = history.remap(db, state, link["actors"], moved)
        link.update(prior_bindings=moved, turns=len(work["execution"]), messages=list(work.get("messages", {}).values()),
                    proofs=proofs, created_at=schemas.now().isoformat())
        link["digest"] = fingerprint(link)
        work.setdefault("seat_links", []).append(link)
        work["messages"] = {}
        state["bindings"] = bindings
        work["delegated"] = {k: bindings[k]["handoff"]["delegation"] for k in work["delegated"]}
        planning.persist(db, state, "WORKBENCH_UPDATED", operation="renew_seats", digest=link["digest"])
        # The event, handoffs and attestations must all validate in this same transaction.
        native_planning.verify(db, candidate)
        _eligible(db, candidate, state)
        return link


def _receipt(link):
    return dict(status="RECONNECTED", digest=link["digest"], launch_ref=link["launch_ref"],
                previous=link["previous"], grant=link["grant"], moved=list(link["prior_bindings"]))


def renew(db, team, digest):
    state = native_planning.bound_roster(db, team)
    previous = native_reconnect.current(state)
    _eligible(db, team, state)
    if previous["method"] == "DELEGATED_SAME_ROLE" and previous["previous"] == digest:
        require(native_admission.confirmed(team), "last replacement no longer live", 403)
        return _receipt(previous)
    require(previous["digest"] == digest, "stale private seat request", 403)
    if team.live():
        require(native_admission.confirmed(team), "original account or roster changed", 403)
    _, checkpoint = _checkpoint(db, team, state)
    # Open on the same sealed Bank, outside the SQLite transaction. Leave the old client intact on failure.
    candidate = copy(team)
    candidate.client, candidate.actors = None, []
    candidate.launch_ref = fingerprint([schemas.new_id(), previous["digest"]])[:16]
    managers = len(state["engineering"]["iteration"]["branches"])
    n = len(state["spec"]["executors"])
    try:
        candidate._create_seats(db, n, managers, n + 1)
        link = _commit(db, team, candidate, checkpoint)
    except Exception:
        if candidate.client:
            candidate.client.close()
        raise
    old = team.client
    team.client, team.actors, team.launch_ref = candidate.client, candidate.actors, candidate.launch_ref
    old.close()
    return _receipt(link)
