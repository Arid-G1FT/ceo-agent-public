"""Local owner's post-acceptance notes. A delivery receipt is not evidence of user benefit."""
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Literal
import re

from fastapi import HTTPException, Request
from pydantic import AwareDatetime, Field, model_validator

from packages.contracts.schemas import now
from services.control_plane import governance
from services.control_plane.host_common import fingerprint, get, locked, reject_secret
from services.control_plane.planning import _enabled, delivery, require
from services.control_plane.planning.contracts import Cap, Form, Key
from services.control_plane.store import Store
from services.coordinator.core import require_local

TABLE = "outcome_records"
MAX_PROOF_CHECKS = 16  # Per read, with newest active notes first and identical proofs checked only once.
MAX_ORIGINAL_BYTES = 800_000  # 200,000 permitted submitted characters at most four UTF-8 bytes each.
Short = Annotated[str, Field(min_length=1, max_length=240)]
Count = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
# The workbench stores short operator summaries, not contact details, file paths,
# copied transcripts, raw URLs or bearer tokens. No external source is fetched.
PRIVATE = re.compile(r"(?:https?://|[a-z]:[\\/]|\\\\|(?:^|\s)/(?:home|users|mnt|tmp)/|\S+@\S+\.\S+|[\x00-\x1f])", re.I)


class Target(Form):
    artifact_id: Key
    version: Key
    sha256: Cap
    review_id: Key


class Plan(Form):
    kind: Literal["PLAN"]
    key: Key
    target: Target
    goal: Short
    scope: Short
    starts_at: AwareDatetime
    ends_at: AwareDatetime


class Observation(Form):
    kind: Literal["OBSERVE"]
    key: Key
    plan: Key
    observed_at: AwareDatetime
    source: Literal["OWNER_REPORT", "OWNER_ESTIMATE", "REFERENCED_MEASUREMENT"]
    source_record: Target | None = None
    result: Short
    human_minutes: Count | None = None
    rework_count: Count | None = None
    cost_minor_units: Count | None = None
    currency: Annotated[str, Field(pattern="^[A-Z]{3}$")] | None = None
    next_decision: Literal["PENDING", "CONTINUE", "ADJUST", "STOP"] = "PENDING"
    recommendation: Short | None = None

    @model_validator(mode="after")
    def paired(self):
        if ((self.cost_minor_units is None) != (self.currency is None)
                or (self.source == "REFERENCED_MEASUREMENT") != (self.source_record is not None)):
            raise ValueError("currency and cost must be paired; reference required only for measured source")
        return self


class Withdrawal(Form):
    kind: Literal["WITHDRAW"]
    key: Key
    observation: Key
    reason: Short


Command = Annotated[Plan | Observation | Withdrawal, Field(discriminator="kind")]


def _target(db, state, artifact_id):
    pid = state["project_id"]
    task, item, _ = governance.reviewed(db, artifact_id, pid, max_bytes=MAX_ORIGINAL_BYTES)
    aid = item["attempt_id"]
    bound = state.get("bindings", {}).get(task["task_id"])
    require(bound and task["status"] == "DONE" and task["attempt_ids"][-1:] == [aid],
            "not the current accepted project delivery")
    delivery.authority(db, task, bound["handoff"]["receiver"])
    attempt = get(db, "attempts", aid)
    receipt = get(db, "host_reviews", attempt["review_id"])
    require(receipt.get("artifact_stamps", {}).get(artifact_id) == governance.artifact_stamp(item)
            and bool(receipt.get("evidence_stamps")), "version-stamped independent receipt required")
    # Refuse to attach new observations to a superseded or pending revision.
    family = item.get("logical_artifact_id") or artifact_id
    for other in db.list("artifacts", "logical_artifact_id", family):
        if other.get("project_id") == pid and int(other["version"]) > int(item["version"]):
            latest = get(db, "attempts", other["attempt_id"]).get("review_id")
            require(latest and get(db, "reviews", latest)["conclusion"] != "PASSED", "superseded delivery")
    ref = {"artifact_id": artifact_id, "version": str(item["version"]), "sha256": item["sha256"],
           "review_id": attempt["review_id"]}
    return {"target": ref, "task_id": task["task_id"], "attempt_id": aid,
            "evidence_ids": sorted(attempt["evidence_ids"]), "accepted_at": receipt["created_at"]}


def _row(db, pid, key, kind):
    row = get(db, TABLE, fingerprint([pid, key]))
    require(row["project_id"] == pid and row["record"]["kind"] == kind, "not a matching follow-up")
    return row


def _current(db, state, ref):
    source = _target(db, state, ref["artifact_id"])
    require(source["target"] == ref, "refresh the exact accepted revision")
    return source


def _content(data):
    reject_secret(data)
    for field in ("goal", "scope", "result", "reason", "recommendation"):
        text = data.get(field)
        require(not text or not PRIVATE.search(text), "provide a short de-identified summary", 422)


def _append(db, state, body):
    pid = state["project_id"]
    data = body.model_dump(mode="json", exclude_none=False)
    _content(data)
    rid = fingerprint([pid, body.key])
    # Validate the current authorization and reference even on replay.
    source = None
    if isinstance(body, Plan):
        proof = _current(db, state, data["target"])
        require(body.starts_at < body.ends_at and body.ends_at >= datetime.fromisoformat(proof["accepted_at"]),
                "invalid post-acceptance observation window", 422)
    elif isinstance(body, Observation):
        plan = _row(db, pid, body.plan, "PLAN")
        proof = _current(db, state, plan["proof"]["target"])
        window = plan["record"]
        require(max(datetime.fromisoformat(window["starts_at"]), datetime.fromisoformat(proof["accepted_at"]))
                <= body.observed_at <= min(now(), datetime.fromisoformat(window["ends_at"])),
                "observation must have happened after acceptance and within its window", 422)
        if body.source_record:
            source = _current(db, state, data["source_record"])
            require(source["attempt_id"] != proof["attempt_id"] and source["target"]["sha256"] != proof["target"]["sha256"],
                    "delivery is not evidence of actual use", 422)
    else:
        previous = _row(db, pid, body.observation, "OBSERVE")
        # Retractions apply to the original note even when its version has since been superseded.
        proof = previous["proof"]
    old = db.list(TABLE, "record_id", rid)
    if old:
        require(old[0]["record"] == data, "follow-up idempotency key conflict")
        return old[0]
    if isinstance(body, Withdrawal):
        require(not any(row["project_id"] == pid for row in db.list(TABLE, "record.observation", body.observation)),
                "observation already withdrawn")
    row = db.insert(TABLE, {"record_id": rid, "project_id": pid, "record": data, "proof": proof, "source_proof": source})
    db.event(pid, "OUTCOME_NOTE_RECORDED", {"record_id": rid, "kind": body.kind, "stamp": fingerprint(row)}, rid)
    return row


def _proof_status(db, state, pinned, cache):
    if not pinned:
        return "MISSING"
    key = fingerprint(pinned)
    if key in cache:
        return cache[key]
    if len(cache) >= MAX_PROOF_CHECKS:
        return "UNVERIFIED"
    try:
        current = _target(db, state, pinned["target"]["artifact_id"])
        status = "VERIFIED" if current == pinned else "CONFLICT"
    except governance.OriginalProofError as exc:
        # The ledger describes a known original, not a not-yet-started step.
        status = "MISSING" if exc.reason == "ORIGINAL_MISSING" else exc.proof_status
    except HTTPException as exc:
        if exc.status_code == 404:
            status = "MISSING"
        elif exc.status_code == 409 and exc.detail in (
                "accepted evidence no longer covers the submission",
                "superseded delivery", "not the current accepted project delivery",
                "independent acceptance required"):
            status = "CONFLICT"
        else:
            status = "UNVERIFIED"
    except FileNotFoundError:
        status = "MISSING"
    except (OSError, KeyError, TypeError, ValueError):
        status = "UNVERIFIED"
    cache[key] = status
    return status


def _ledger(db, state):
    pid = state["project_id"]
    records = db.list(TABLE, "project_id", pid)
    withdrawn = {r["record"]["observation"] for r in records if r["record"]["kind"] == "WITHDRAW"}
    checks, views = {}, {}
    active_count = current_count = measured_count = 0

    def active(row):
        return row["record"]["kind"] == "OBSERVE" and row["record"]["key"] not in withdrawn

    # Don't let old plans/withdrawals exhaust the verifications for a recent observation.
    for row in sorted(reversed(records), key=active, reverse=True):
        note = row["record"]
        source = note.get("source")
        accepted = _proof_status(db, state, row["proof"], checks)
        measured = source == "REFERENCED_MEASUREMENT"
        cited = _proof_status(db, state, row.get("source_proof"), checks) if measured else None
        if active(row):
            active_count += 1  # History: never subtract solely because an original cannot be read today.
            current = accepted == "VERIFIED" and (not measured or cited == "VERIFIED")
            current_count += int(current)
            measured_count += int(current and measured)
            basis = source if current else "UNVERIFIED"
        else:
            basis = "PLAN_ONLY" if note["kind"] == "PLAN" else "WITHDRAWN"
        views[row["record_id"]] = {"accepted_proof_status": accepted, "source_proof_status": cited,
                                   "basis": basis}
    status = "HAS_OBSERVATIONS" if current_count else "OBSERVATIONS_UNVERIFIED" if active_count else "UNKNOWN"
    return {"project_id": pid, "status": status, "active_observation_count": active_count,
            "currently_supported_observation_count": current_count, "current_measurement_source_count": measured_count,
            "ledger": [{**row, "current": views[row["record_id"]]} for row in records]}


def install(app, window, grant, connected):
    @contextmanager
    def authorized(pid, request, *, write=False):
        key = window(request, pid)
        db = Store()
        require_local(db, pid)
        state = get(db, "planning_cases", pid)
        access = grant(key, state)
        require(access, "verify the project window", 403)
        with connected(pid), db.transaction():
            if write:
                locked(db)
            state = get(db, "planning_cases", pid)
            require(grant(key, state) is access, "verify the project window", 403)
            if write:
                require_local(db, pid)
                until = state["spec"]["expires_at"]
                receipt = state.get("engineering", {}).get("receipt") or {}
                require(_enabled() and not state["revoked"] and state["stage"] != "ARCHIVED"
                        and not any(not row["enabled"] for row in db.list("settings", "setting_id", "execution"))
                        and get(db, "projects", pid)["status"] in ("ACTIVE", "COMPLETED")
                        and now() < min(datetime.fromisoformat(until), datetime.fromisoformat(receipt.get("expires_at", until))),
                        "project follow-up authority is inactive", 403)
            yield db, state
            require(grant(key, get(db, "planning_cases", pid)) is access, "project window ended", 403)

    base = "/api/v1/workbench/projects/{pid}/outcomes"

    @app.get(base)
    def ledger(pid: str, request: Request):
        with authorized(pid, request) as (db, state):
            return _ledger(db, state)

    @app.get(base + "/targets/{artifact_id}")
    def target(pid: str, artifact_id: str, request: Request):
        with authorized(pid, request) as (db, state):
            return _target(db, state, artifact_id)

    @app.post(base)
    def append(pid: str, body: Command, request: Request):
        with authorized(pid, request, write=True) as (db, state):
            return _append(db, state, body)

def check_snapshot(connection, actual):
    """A table added by a newer reader is optional only if its rows were never recorded."""
    receipts = {}
    if "events" in actual:
        receipts = {rid: (pid, stamp) for rid, pid, stamp in connection.execute(
            "SELECT event_id, project_id, json_extract(data,'$.payload.stamp') FROM events "
            "WHERE json_extract(data,'$.event_type')='OUTCOME_NOTE_RECORDED'")}
    if TABLE in actual:
        import json
        rows = {rid: (row["project_id"], fingerprint(row)) for rid, raw in
                connection.execute("SELECT id, data FROM outcome_records") for row in [json.loads(raw)]}
    else:
        rows = {}
    require(rows == receipts, "follow-up archive missing or changed")
    require(not rows or {"planning_cases", "planning_records"} <= actual, "planning archive missing")
