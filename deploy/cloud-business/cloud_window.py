"""A single absolute report window for the private validation project."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID, uuid5

from services.control_plane.routines import _execute_schedule, report_transaction
from packages.contracts.schemas import new_id
from verify_business import FIXTURE


KIND = "cloud_validation_once_utc"


class WindowRequestError(ValueError):
    pass


def instant(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() != timedelta(0) or result.microsecond:
        raise ValueError("expected an absolute UTC instant with second precision")
    return result.astimezone(timezone.utc)


def binding(schedule):
    return {key: schedule[key] for key in ("project_id", "routine_id", "schedule_id", "scheduled_at")}


def prepare(db, receipt, requested, current):
    if receipt.get("fixture") != FIXTURE:
        raise ValueError("unknown business receipt")
    project_id = str(UUID(receipt["project_id"]))
    projects = db.list("projects", "metadata.fixture", FIXTURE)
    if len(projects) != 1 or projects[0]["project_id"] != project_id:
        raise ValueError("unexpected validation project")
    routine_id = str(uuid5(UUID(project_id), KIND))
    try:
        due = instant(requested) if requested else None
    except ValueError as error:
        raise WindowRequestError("invalid_window_request") from error
    with db.transaction():
        with db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
        matches = [item for item in db.list("routines", "project_id", project_id) if item["routine_id"] == routine_id]
        routine = matches[0] if matches else None
        if routine:
            if routine.get("kind") != KIND:
                raise ValueError("unexpected routine owner")
            schedule = db.get("schedules", routine["current_schedule_id"])
            previous = instant(schedule["scheduled_at"])
            if (schedule.get("kind") != KIND or schedule["project_id"] != project_id
                    or schedule["routine_id"] != routine_id
                    or schedule["schedule_id"] != str(uuid5(UUID(routine_id), previous.isoformat()))):
                raise ValueError("unexpected schedule binding")
            if due is None or previous == due:
                return binding(schedule)
            if schedule.get("window_state") != "COMPLETED":
                raise WindowRequestError("another_window_is_active")
        elif due is None:
            return None
        if due <= current:
            raise WindowRequestError("registration_after_due")
        tasks = [t for t in db.list("tasks", "project_id", project_id) if t["task_id"] == receipt["task_id"]]
        if len(tasks) != 1 or tasks[0]["node_id"] not in {
            n["node_id"] for n in db.list("responsibility_nodes", "project_id", project_id) if n["status"] == "ACTIVE"
        }:
            raise ValueError("validation task has no active responsible node")
        schedule_id = str(uuid5(UUID(routine_id), due.isoformat()))
        if routine:
            db.update("routines", routine_id, {"enabled": True, "current_schedule_id": schedule_id})
        else:
            db.insert("routines", {"routine_id": routine_id, "project_id": project_id, "owner_node_id": tasks[0]["node_id"],
                      "kind": KIND, "name": "Private one-shot report", "enabled": True, "status": "ACTIVE",
                      "current_schedule_id": schedule_id})
            db.event(project_id, "ROUTINE_CREATED", {"routine_id": routine_id}, new_id())
        # The shared cron worker admits only rows with a next_run_at timestamp.
        # This absolute window has one dedicated owner and no cron recurrence.
        schedule = db.insert("schedules", {"schedule_id": schedule_id, "routine_id": routine_id, "project_id": project_id,
            "kind": KIND, "enabled": True, "window_state": "ARMED", "scheduled_at": due.isoformat(),
            "next_run_at": None, "timezone": "UTC", "catch_up_policy": "run_once", "max_catch_up_runs": 1,
            "quiet_hours": {"enabled": False}, "registered_at": current.isoformat()})
        db.event(project_id, "SCHEDULE_CREATED", {**binding(schedule), "schedule_type": KIND}, new_id())
        return binding(schedule)


def restore_or_register(db, receipt, requested, current):
    try:
        return prepare(db, receipt, requested, current), None
    except WindowRequestError as error:
        return prepare(db, receipt, None, current), str(error)


def read_report(db, schedule, state):
    pid = schedule["project_id"]
    runs = db.list("schedule_runs", "schedule_id", schedule["schedule_id"])
    if (len(runs) != 1 or runs[0]["project_id"] != pid or runs[0]["status"] != "SUCCEEDED"
            or runs[0]["scheduled_at"] != schedule["scheduled_at"] or runs[0]["run_id"] != schedule["run_id"]
            or runs[0]["dedupe_key"] != f"{schedule['schedule_id']}:{schedule['scheduled_at']}"):
        raise ValueError("unexpected report occurrence")
    run = runs[0]
    artifact = db.get("artifacts", run["artifact_id"])
    path = Path(os.environ["CEO_AGENT_ARTIFACTS"]).resolve() / (str(UUID(artifact["artifact_id"])) + ".json")
    if artifact["project_id"] != pid or Path(artifact["storage_path"]) != path or path.is_symlink():
        raise ValueError("report lies outside the validation artifact directory")
    content = path.read_bytes()
    report = json.loads(content)
    digest = hashlib.sha256(content).hexdigest()
    if (artifact["sha256"] != digest or report["coverage"]["projects"] != [pid]
            or report["data_cutoff"] != run["scheduled_at"] or report["project_id"] != pid):
        raise ValueError("report integrity or cutoff differs")
    for table, key in (("notifications", "notification_id"), ("outbox", "outbox_id")):
        row = db.get(table, run[key])
        if row["project_id"] != pid or row["status"] != "SUPPRESSED" or row["attempt_count"] != 0:
            raise ValueError("unexpected report delivery state")
    return {**binding(schedule), "run_id": run["run_id"], "report_sha256": digest, "artifact_id": artifact["artifact_id"],
            "state": state, "trigger": schedule["trigger"], "delivery": "suppressed", "finished_at": run["finished_at"],
            "fired_deployment_id": schedule["fired_deployment_id"], "registered_at": schedule["registered_at"]}


def poll(db, window, current, process_started, deployment):
    due = instant(window["scheduled_at"])
    if current < due:
        return None
    with report_transaction(db) as created:
        with db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
        schedule = db.get("schedules", window["schedule_id"])
        if binding(schedule) != window or schedule.get("kind") != KIND:
            raise ValueError("window changed")
        if schedule["window_state"] == "COMPLETED":
            return read_report(db, schedule, "recovered")
        if schedule["window_state"] != "ARMED" or not schedule["enabled"]:
            raise ValueError("window no longer armed")
        run = _execute_schedule(db, schedule["schedule_id"], due.isoformat(), created_paths=created)
        for table, key in (("notifications", "notification_id"), ("outbox", "outbox_id")):
            db.update(table, run[key], {"status": "SUPPRESSED", "delivery_policy": "validation_internal_only"})
        trigger = "catch_up" if process_started > due else "timer"
        schedule = db.update("schedules", window["schedule_id"], {"enabled": False, "window_state": "COMPLETED",
            "run_id": run["run_id"], "trigger": trigger, "fired_deployment_id": str(UUID(deployment))})
        db.update("routines", window["routine_id"], {"enabled": False})
        db.event(window["project_id"], "SCHEDULE_WINDOW_COMPLETED",
                 {**window, "run_id": run["run_id"], "trigger": trigger, "delivery": "suppressed"}, new_id())
        return read_report(db, schedule, "fired")
