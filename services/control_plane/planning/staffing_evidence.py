"""Project-scoped native receipts only; opt-in comparisons never enumerate other projects."""
from datetime import datetime
from typing import Literal

from pydantic import PositiveInt

from fastapi import HTTPException

from services.control_plane import native_receipt
from services.control_plane.host_common import fingerprint, get, reject_secret
from . import participant, require
from .staffing import Profile, choose
from .contracts import Form


class Preference(Form):
    version: PositiveInt
    mode: Literal["solo", "specialists", "parallel", "auto"]
    profile: Profile | None = None


class Preview(Form):
    version: PositiveInt
    profile: Profile


def preview(db, pid, body):
    from services.coordinator.core import require_local
    require_local(db, pid)
    state = get(db, "planning_cases", pid)
    require(state.get("engineering") and not state["revoked"] and state["version"] == body.version,
            "refresh current planning revision", 409)
    reject_secret(body.profile.model_dump(mode="json"))
    return recommendation(db, pid, body.profile)


def set_preference(db, pid, body):
    from services.coordinator.core import require_local
    from services.control_plane.host_common import emit, locked
    require_local(db, pid)
    with db.transaction():
        locked(db)
        old = get(db, "planning_cases", pid)
        draft = old.get("engineering", {})
        require("scope" in draft and not draft.get("source") and not old.get("authorization")
                and old["stage"] == "SCOPING" and not old["revoked"] and old["version"] == body.version
                and get(db, "projects", pid)["status"] == "DRAFT", "existing or approved roster cannot change", 409)
        if body.profile is not None:
            reject_secret(body.profile.model_dump(mode="json"))
            require(body.profile.preference == body.mode, "preference differs from proposed profile", 422)
            advice = recommendation(db, pid, body.profile)
            draft["proposed_staffing"] = body.profile.model_dump(mode="json")
            draft["proposed_advice"] = advice
        else:
            draft.pop("proposed_staffing", None)
            draft.pop("proposed_advice", None)
        draft["staffing_selection"] = body.mode
        saved = db.put("planning_cases", old, expected_version=body.version)
        emit(db, pid, "WORKBENCH_UPDATED", {"stage": "SCOPING", "version": saved["version"]})
        return {"mode": body.mode, "version": saved["version"], "authority": "NONE"}


def cost(state):
    """Cheap read-only workbench projection: no history scans on each UI poll."""
    ledger = state["engineering"].get("execution", [])
    measured = [c for c in ledger if c.get("usage", {}).get("status") == "OBSERVED"]
    actual = {c["actor"] for c in ledger if c.get("channel") and c.get("status") == "APPLIED"}
    duration = sum(max(0, (datetime.fromisoformat(c["settled_at"]) - datetime.fromisoformat(c["at"])).total_seconds())
                   for c in ledger if c.get("at") and c.get("settled_at"))
    return dict(orders=len(state.get("bindings", {})), actual_participants=len(actual), native_calls=len(ledger),
                measured_calls=len(measured), input_tokens=sum(c["usage"]["input_tokens"] for c in measured),
                timed_calls=sum(bool(c.get("at") and c.get("settled_at")) for c in ledger),
                summed_call_seconds=round(duration, 3))


def owner_interventions(db, state):
    """One intervention per recorded question/request or control event; never per sample task."""
    work = state["engineering"]
    items = {m["id"]: m.get("task_id") for m in work.get("messages", {}).values()
             if "OWNER" in (m.get("sender"), m.get("target"))}
    for row in work.get("message_keys", {}).values():
        record = row.get("receipt", {})
        if record.get("sender") == "OWNER" and record.get("status") in ("CLAIM_REQUESTED", "REWORK_REQUESTED"):
            # A claim consumes its pending request. The original idempotent receipt remains.
            items[record["id"]] = record["task_id"]
    for event in native_receipt._events(db, state["project_id"]):
        p = event["payload"]
        if (event["event_type"] == "WORKBENCH_UPDATED" and p.get("authorization") == state["authorization"]
                and p.get("operation") == "dispatch_control" and p.get("source") == "OWNER"):
            items[event["event_id"]] = None
    return items


def telemetry(db, state):
    """Comparable history uses independent review events, not just a status or reservation."""
    info = {**cost(state), "observations": []}
    work, pid = state["engineering"], state["project_id"]
    ledger = work.get("execution", [])
    tasks = {t["task_id"]: t for t in db.list("tasks", "project_id", pid)}
    actor_ids = set(state.get("spec", {}).get("executors", []))
    worker_calls = [c for c in ledger if c["actor"] in actor_ids and c.get("task") in tasks]
    if not ledger:
        return info
    # A reservation is not a real run; an unverifiable ledger contributes no positive evidence.
    try:
        timeline = native_receipt.history(db, state, checkpoint=True)
    except (HTTPException, KeyError, ValueError):
        return {**info, "verified": False}
    info["verified"] = True
    interventions = owner_interventions(db, state)
    info["interventions"] = len(interventions)
    # Repaired metering is still evidence of an interrupted run, not a pristine first run.
    recovered = {e["payload"]["key"] for e in native_receipt._events(db, pid)
                 if e["event_type"] == "WORKBENCH_UPDATED" and e["payload"].get("operation") == "execution"
                 and e["payload"].get("authorization") == state["authorization"] and e["payload"].get("recovery")}
    run_id = work.get("autonomy", {}).get("id")
    digest = work.get("receipt", {}).get("digest")
    for tid in sorted({c["task"] for c in worker_calls}):
        task = tasks[tid]
        binding = state.get("bindings", {}).get(tid, {}).get("handoff", {})
        actor = binding.get("receiver")
        if actor not in actor_ids or not task.get("charter_spec", {}).get("write"):
            continue
        calls = [c for c in worker_calls if c["task"] == tid and c["actor"] == actor]
        if not calls:
            continue
        person = participant(db, actor)
        reviews = [r for aid in task["attempt_ids"] for r in db.list("reviews", "attempt_id", aid)
                   if r.get("reviewer_type") == "HOST_INDEPENDENT" and r["reviewer_id"] != actor]
        accepted = {e["payload"]["review_id"] for aid in task["attempt_ids"]
                    for kind, e in timeline.get(aid, []) if kind == "review"
                    and e["payload"].get("independent") and e["payload"].get("accepted")}
        passed = bool(reviews and task["status"] == "DONE" and reviews[-1]["conclusion"] == "PASSED"
                      and reviews[-1]["review_id"] in accepted and all(
                          get(db, "attempts", aid)["model"] == person["model"] for aid in task["attempt_ids"]))
        # A PASS contains an informational review reason; it is not a defect.
        defects = sum(1 for r in reviews for item in r.get("findings", []) if item.get("severity") != "info")
        interrupted = any(c["status"] != "APPLIED" or c.get("conflict") or c["key"] in recovered for c in calls)
        touches = sum(task_id in (None, tid) for task_id in interventions.values())
        if passed:
            try:
                for number, aid in enumerate(task["attempt_ids"], 1):
                    native_receipt.reviewed_attempt(db, state, task, aid, timeline[aid], number,
                        state["spec"]["reviewer"], accepted=aid == task["attempt_ids"][-1])
            except (HTTPException, KeyError, ValueError, OSError):
                passed = False
        rework = max(len(task["attempt_ids"]) - 1, sum(r["conclusion"] != "PASSED" for r in reviews))
        # Cost is secondary. "Unattended" means observed autonomous calls *and* no owner intervention.
        turns = [c for c in ledger if c.get("task") == tid]  # Includes independent review, not just the worker.
        unattended = bool(passed and not touches and run_id and digest and all(
            c.get("channel") and c.get("dispatch", {}).get("mode") == "AUTO"
            and c["dispatch"].get("run") == run_id and c["dispatch"].get("approval") == digest
            and c["dispatch"].get("task") == tid for c in turns))
        info["observations"].append(dict(model=person["model"], tools=sorted(task["charter_spec"]["tools"]),
            first_pass=passed and len(reviews) == 1 and not rework, defects=defects, rework=rework,
            interrupted=interrupted, interventions=touches, unattended=unattended,
            start=min(c["at"] for c in calls), end=max(c.get("settled_at") or c["at"] for c in calls)))
    return info


def recommendation(db, pid, p):
    rows, unmatched = [], 0
    for key in map(str, p.reference_projects):
        # Only a caller-nominated project which opted into sharing these aggregate outcomes.
        # Missing, legacy, incompatible and withheld projects have the same response.
        records = db.list("planning_cases", "project_id", key)
        old = records[0] if records else {}
        spec = old.get("spec") or {}
        prior = spec.get("staffing") or {}
        if (key == pid or not prior.get("share_aggregate") or old.get("revoked")
                or not old.get("engineering", {}).get("receipt") or
                not all(prior.get(k) == v for k, v in dict(task_family=p.task_family, size=p.size,
                    risk=p.risk, independent_units=p.independent_units, model_version=p.model_version).items())
                or sorted(prior.get("specialties", [])) != sorted(p.specialties)
                or sorted(prior.get("tools", [])) != sorted(p.tools)):
            unmatched += 1
            continue
        info = telemetry(db, old)
        matching = [r for r in info["observations"] if r["model"] == p.model_version and r["tools"] == sorted(p.tools)]
        if not matching:
            unmatched += 1
            continue
        # One project = one sample: parallel teammates or slices of one project are not
        # independent demonstrations of a single worker completing an equivalent project.
        solo_fully_observed = (len(spec["executors"]) == 1 and len(matching) == len(old.get("bindings", {}))
                               and get(db, "projects", key)["status"] == "COMPLETED")
        rows.append(dict(start=min(r["start"] for r in matching), end=max(r["end"] for r in matching),
                         first_pass=all(r["first_pass"] for r in matching),
                         unattended=solo_fully_observed and all(r["unattended"] for r in matching),
                         interrupted=any(r["interrupted"] for r in matching),
                         interventions=info["interventions"],
                         **{k: sum(r[k] for r in matching) for k in ("defects", "rework")}))
    return {**choose(p, rows), "references_without_comparable_results": unmatched}


def bind(db, pid, spec, draft):
    """Check the offered roles rather than inventing seats or enlarging a previously authorized list."""
    p = Profile.model_validate(spec["staffing"])
    require(not draft.get("proposed_staffing") or p.model_dump(mode="json") == draft["proposed_staffing"],
            "submitted roster profile differs from selected planning draft", 409)
    result = recommendation(db, pid, p)
    frozen = draft.get("staffing_selection")
    require(not frozen or frozen == p.preference, "refresh planner: owner draft preference differs", 409)
    previous = draft.get("proposed_advice")
    require(not previous or (previous["mode"], previous["roles"]) == (result["mode"], result["roles"]),
            "evidence changed the team shape; refresh the draft", 409)
    roles = result["roles"]
    require(len(spec["executors"]) == roles["workers"] + roles["managers"]
            and len(set([spec["lead"], spec["reviewer"], *spec["executors"], *(e["actor"] for e in spec["experts"])]))
            == 2 + len(spec["executors"]) + len(spec["experts"]), "roster differs from staffing recommendation", 422)
    require(sorted(p.specialties) == sorted(e["role"] for e in spec["experts"]) and
            (not p.specialties or spec["roundtable"]), "mandatory specialty missing from planning roster", 422)
    require(sorted(p.tools) == sorted(spec["execution_tools"]), "declared planning tool boundary differs", 422)
    for worker in spec["executors"][roles["managers"]:]:
        cap = participant(db, worker)
        require(cap["model"] == p.model_version and set(p.tools) <= set(cap["tools"]),
                "worker model or tool declaration differs from selected profile", 422)
    return {**result, "scope_stamp": fingerprint([spec, draft["scope"]])}
