import hashlib
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from adapters.notifications import ntfy
from packages.contracts.schemas import new_id, now
from services.control_plane.store import Store


router = APIRouter(prefix="/api/v1")


def parse_time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def get_zone(name):
    # The managed Windows Python has no system tzdata; the default timezone is fixed UTC+8.
    if name == "Asia/Shanghai":
        return timezone(timedelta(hours=8), name)
    if name == "UTC":
        return timezone.utc
    return ZoneInfo(name)


def cron_values(field, minimum, maximum):
    values = set()
    for part in field.split(","):
        step = 1
        stepped = "/" in part
        if stepped:
            part, raw_step = part.split("/", 1)
            step = int(raw_step)
            if step < 1:
                raise ValueError("cron step must be positive")
        if part == "*":
            start, end = minimum, maximum
        elif "-" in part:
            start, end = (int(value) for value in part.split("-", 1))
        else:
            start = int(part)
            end = maximum if stepped else start
        if start < minimum or end > maximum or start > end:
            raise ValueError("cron value out of range")
        values.update(range(start, end + 1, step))
    return values


def cron_occurrences(cron, after, timezone_name, until=None):
    fields = cron.split()
    if len(fields) != 5:
        raise ValueError("cron must have five fields")
    minute, hour, day, month, weekday = (
        cron_values(fields[0], 0, 59), cron_values(fields[1], 0, 23),
        cron_values(fields[2], 1, 31), cron_values(fields[3], 1, 12),
        {value % 7 for value in cron_values(fields[4], 0, 7)},
    )
    zone = get_zone(timezone_name)
    after = after.astimezone(timezone.utc)
    date = after.astimezone(zone).date()
    # Eight years cover the leap-day gap across non-leap century years.
    days = (until.astimezone(zone).date() - date).days + 1 if until else 8 * 366
    for _ in range(days):
        dom, dow = date.day in day, (date.weekday() + 1) % 7 in weekday
        date_matches = dom and dow if fields[2].startswith('*') or fields[4].startswith('*') else dom or dow
        if date.month in month and date_matches:
            matches = set()
            for h in sorted(hour):
                for m in sorted(minute):
                    wall = datetime(date.year, date.month, date.day, h, m)
                    for fold in (0, 1):
                        candidate = wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc)
                        # Reject DST gaps; keep both physical instants in a repeated hour.
                        if candidate > after and (until is None or candidate <= until) and candidate.astimezone(zone).replace(tzinfo=None) == wall:
                            matches.add(candidate)
            yield from sorted(matches)
        date += timedelta(days=1)


def next_cron(cron, after, timezone_name):
    try:
        return next(cron_occurrences(cron, after, timezone_name))
    except StopIteration:
        raise ValueError("cron has no occurrence within eight years")


class RoutineInput(BaseModel):
    project_id: str
    owner_node_id: str
    name: str = Field(min_length=1, max_length=120)


class ScheduleInput(BaseModel):
    cron: str = "17 8 * * *"
    timezone: str = "Asia/Shanghai"
    enabled: bool = False
    catch_up_policy: str = "run_once"
    max_catch_up_runs: int = Field(default=1, ge=1, le=10)
    quiet_hours: dict = {"enabled": False}


@router.post("/routines", status_code=201)
def create_routine(body: RoutineInput):
    db = Store()
    try:
        node = db.get("responsibility_nodes", body.owner_node_id)
        if node["project_id"] != body.project_id:
            raise ValueError
        db.get("projects", body.project_id)
    except (KeyError, ValueError):
        raise HTTPException(422, "owner node must belong to the project")
    routine = db.insert("routines", {**body.model_dump(), "enabled": False, "status": "ACTIVE"})
    db.event(body.project_id, "ROUTINE_CREATED", {"routine_id": routine["routine_id"]}, new_id())
    return routine


@router.post("/routines/{routine_id}/schedules", status_code=201)
def create_schedule(routine_id, body: ScheduleInput):
    db = Store()
    try:
        routine = db.get("routines", routine_id)
        get_zone(body.timezone)
        next_run = next_cron(body.cron, now(), body.timezone)
        if not body.enabled:
            next_run = None
    except (KeyError, ZoneInfoNotFoundError, ValueError) as error:
        raise HTTPException(422, str(error))
    if body.catch_up_policy not in ("skip", "run_once", "replay_all"):
        raise HTTPException(422, "unsupported catch_up_policy")
    schedule = db.insert("schedules", {
        **body.model_dump(), "routine_id": routine_id, "project_id": routine["project_id"],
        "next_run_at": next_run.isoformat() if next_run else None,
    })
    db.update("routines", routine_id, {"enabled": body.enabled})
    db.event(routine["project_id"], "SCHEDULE_CREATED", {"schedule_id": schedule["schedule_id"]}, new_id())
    return schedule


@router.get("/projects/{project_id}/routines")
def list_routines(project_id):
    return Store().list("routines", "project_id", project_id)


@router.get("/projects/{project_id}/schedules")
def list_schedules(project_id):
    return Store().list("schedules", "project_id", project_id)


@router.patch("/routines/{routine_id}")
def set_routine_enabled(routine_id, body: dict):
    db = Store()
    try:
        routine = db.get("routines", routine_id)
    except KeyError:
        raise HTTPException(404, "routine not found")
    enabled = bool(body.get("enabled", False))
    with db.transaction():
        db.update("routines", routine_id, {"enabled": enabled}, int(body.get("expected_version", routine["version"])))
        for schedule in db.list("schedules", "routine_id", routine_id):
            db.update("schedules", schedule["schedule_id"], {
                "enabled": enabled,
                "next_run_at": next_cron(schedule["cron"], now(), schedule["timezone"]).isoformat() if enabled else None,
            })
    db.event(routine["project_id"], "ROUTINE_TOGGLED", {"routine_id": routine_id, "enabled": enabled}, new_id())
    return db.get("routines", routine_id)


def quiet_delivery_time(schedule, scheduled_at):
    policy = schedule.get("quiet_hours", {})
    if not policy.get("enabled"):
        return scheduled_at
    zone = get_zone(schedule["timezone"])
    local = scheduled_at.astimezone(zone)
    start = datetime.strptime(policy.get("start", "22:00"), "%H:%M").time()
    end = datetime.strptime(policy.get("end", "07:00"), "%H:%M").time()
    current = local.time()
    in_quiet = current >= start or current < end if start > end else start <= current < end
    if not in_quiet:
        return scheduled_at
    target = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if target <= local:
        target += timedelta(days=1)
    return target.astimezone(timezone.utc)


@contextmanager
def report_transaction(db):
    created_paths = []
    try:
        with db.transaction():
            yield created_paths
    except Exception:
        # Track only this transaction's new files, including earlier replay instances.
        for path in created_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def execute_schedule(schedule_id, scheduled_at=None, manual_run_id=None):
    db = Store()
    with report_transaction(db) as created_paths:
        with db.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
        return _execute_schedule(db, schedule_id, scheduled_at, manual_run_id, created_paths=created_paths)


def _execute_schedule(db, schedule_id, scheduled_at=None, manual_run_id=None, *, created_paths):
    execution = db.list("settings", "setting_id", "execution")
    if execution and not execution[-1]["enabled"]:
        raise HTTPException(409, "new execution is paused by the system safety gate")
    try:
        schedule = db.get("schedules", schedule_id)
        routine = db.get("routines", schedule["routine_id"])
    except KeyError:
        raise HTTPException(404, "schedule or routine not found")
    if not schedule["enabled"] and not manual_run_id:
        raise HTTPException(409, "schedule is disabled")
    timestamp = (parse_time(scheduled_at) if scheduled_at else now()).astimezone(timezone.utc)
    if manual_run_id:
        # Bound the indexed key independently of the caller's original ID.
        marker = hashlib.sha256(str(manual_run_id).encode("utf-8")).hexdigest()
        dedupe = f"manual-run:{schedule_id}:{marker}"
    else:
        dedupe = f"{schedule_id}:{timestamp.isoformat()}"
    existing = db.list("schedule_runs", "dedupe_key", dedupe)
    if not existing and manual_run_id:
        # Old manual keys were global. Reuse the original receipt only for
        # its own schedule, without rewriting any previously issued IDs.
        existing = [
            row for row in db.list("schedule_runs", "dedupe_key", f"manual:{manual_run_id}")
            if row["schedule_id"] == schedule_id and row["routine_id"] == routine["routine_id"]
            and row["project_id"] == routine["project_id"]
        ]
    if not existing and not manual_run_id:
        # Older persisted keys used their input offset; retain those IDs on replay.
        existing = [row for row in db.list('schedule_runs', 'schedule_id', schedule_id)
                    if not row.get('manual_run_id') and parse_time(row['scheduled_at']) == timestamp]
    if existing:
        return existing[0]
    run_id = new_id()
    project_id = routine["project_id"]
    if db.get("projects", project_id)["status"] == "PAUSED":
        raise HTTPException(409, "project is paused")
    tasks = db.list("tasks", "project_id", project_id)
    decisions = db.list("decisions", "project_id", project_id)
    report = {
        "schema_version": "ceo-report/v1", "project_id": project_id,
        "data_cutoff": timestamp.isoformat(), "coverage": {"projects": [project_id], "tasks": len(tasks)},
        "trusted_deliveries": sum(task["status"] == "DONE" for task in tasks),
        "in_progress": sum(task["status"] in ("READY", "IN_PROGRESS") for task in tasks),
        "blocked": sum(task["status"] in ("BLOCKED", "UNVERIFIED") for task in tasks),
        "pending_decisions": sum(item["status"] == "PENDING" for item in decisions),
        "cost": {"status": "see_attempt_usage_ledger"},
        "unverified": ["Automatic report; 未经人工抽验"],
    }
    content = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    artifact_id = new_id()
    root = Path(os.environ.get("CEO_AGENT_ARTIFACTS", "data/artifacts"))
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{artifact_id}.json"
    created_paths.append(path)
    path.write_bytes(content)
    next_attempt = quiet_delivery_time(schedule, timestamp)
    try:
        with db.transaction():
            run = db.insert("schedule_runs", {
                "run_id": run_id, "schedule_id": schedule_id, "routine_id": routine["routine_id"],
                "project_id": project_id, "scheduled_at": timestamp.isoformat(), "dedupe_key": dedupe,
                "status": "RUNNING", "manual_run_id": manual_run_id,
            })
            if run["run_id"] != run_id:
                path.unlink(missing_ok=True)
                return run
            db.insert("artifacts", {
                "artifact_id": artifact_id, "attempt_id": f"routine:{run_id}", "project_id": project_id,
                "name": f"report-{timestamp.date().isoformat()}.json", "version": "1",
                "sha256": hashlib.sha256(content).hexdigest(), "content_type": "application/json",
                "access_scope": "PROJECT", "data_classification": "internal", "storage_path": str(path.resolve()),
                "review_status": "UNVERIFIED", "review_note": "未经人工抽验",
            })
            notification = db.insert("notifications", {
                "type": "report", "project_id": project_id, "source_ref": run_id,
                "recipient_id": "owner", "channel": "ntfy", "priority": "normal",
                "dedupe_key": f"report-notification:{run_id}", "status": "PENDING", "attempt_count": 0,
            })
            outbox = db.insert("outbox", {
                "project_id": project_id, "notification_id": notification["notification_id"],
                "dedupe_key": f"report-outbox:{run_id}", "status": "PENDING", "attempt_count": 0,
                "next_attempt_at": next_attempt.isoformat(),
                "title": "CEO Agent scheduled report",
                "message": f"定时报告 {run_id[:8]} 已生成；项目 {project_id[:8]}；请登录查看来源与未验证项。",
            })
            run = db.update("schedule_runs", run_id, {
                "status": "SUCCEEDED", "artifact_id": artifact_id,
                "notification_id": notification["notification_id"], "outbox_id": outbox["outbox_id"],
                "finished_at": now().isoformat(),
            })
            db.event(project_id, "REPORT_GENERATED", {
                "run_id": run_id, "artifact_id": artifact_id, "outbox_id": outbox["outbox_id"],
            }, new_id())
        return run
    except Exception:
        # The outer Store transaction rolls back every row; preserve the original error.
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@router.post("/schedules/{schedule_id}/trigger", status_code=201)
def trigger_schedule(schedule_id, body: dict):
    return execute_schedule(schedule_id, body.get("scheduled_at"), body.get("manual_run_id"))


@router.post("/routines/{routine_id}/run", status_code=201)
def manual_routine(routine_id, body: dict):
    schedules = Store().list("schedules", "routine_id", routine_id)
    if not schedules:
        raise HTTPException(409, "create a schedule before running")
    return execute_schedule(schedules[-1]["schedule_id"], None, body.get("manual_run_id") or new_id())


def process_notifications(at=None):
    db = Store()
    current = parse_time(at) if at else now()
    processed = []
    for item in db.list("outbox"):
        with db.transaction():
            with db.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
            execution = db.list('settings', 'setting_id', 'execution')
            if execution and not execution[0]['enabled']:
                break
            item = db.get('outbox', item['outbox_id'])
            if item['status'] == 'SENDING':
                since = parse_time(item.get('sending_at') or item['created_at'])
                if since + timedelta(seconds=30) <= current:
                    db.update('outbox', item['outbox_id'], {'status': 'UNKNOWN', 'last_error': 'delivery_outcome_unknown'})
                    db.update('notifications', item['notification_id'], {'status': 'UNKNOWN', 'last_error': 'delivery_outcome_unknown'})
                    db.event(item['project_id'], 'NOTIFICATION_UNKNOWN', {'outbox_id': item['outbox_id'], 'requires_reconciliation': True}, new_id())
                    processed.append({'outbox_id': item['outbox_id'], 'status': 'UNKNOWN'})
                continue
            if item["status"] != "PENDING" or parse_time(item["next_attempt_at"]) > current:
                continue
            if db.get("projects", item["project_id"])["status"] == "PAUSED":
                continue
            attempt_count = item["attempt_count"] + 1
            send_id = new_id()
            db.update("outbox", item["outbox_id"], {"status": "SENDING", "attempt_count": attempt_count,
                'sending_at': current.isoformat(), 'send_id': send_id})
        try:
            result = ntfy.publish(item["title"], item["message"])
        except Exception:
            result = {'status': 'unknown', 'error': 'delivery_interrupted'}
        if result["status"] == "sent":
            changes = {
                "status": "SENT", "external_message_id": result.get("id"),
                "delivery_note": "channel accepted; handset delivery and read status unverified",
            }
            notification_changes = {"status": "SENDING", "channel_status": "ACCEPTED", "attempt_count": attempt_count}
        elif result["status"] == "disabled":
            changes = {"status": "SUPPRESSED", "last_error": "channel_not_configured"}
            notification_changes = {"status": "SUPPRESSED", "attempt_count": attempt_count}
        elif result['status'] == 'unknown' or (result['status'] == 'failed' and result.get('retry_safe') is not True):
            changes = {'status': 'UNKNOWN', 'last_error': result.get('error', 'delivery_outcome_unknown')}
            notification_changes = {'status': 'UNKNOWN', 'attempt_count': attempt_count}
        else:
            failed = attempt_count >= 3
            changes = {
                "status": "FAILED" if failed else "PENDING", "last_error": result.get("error", "channel_failed"),
                "next_attempt_at": (current + timedelta(seconds=60 * 2 ** (attempt_count - 1))).isoformat(),
            }
            notification_changes = {
                "status": "FAILED" if failed else "PENDING", "attempt_count": attempt_count,
                "last_error": result.get("error", "channel_failed"),
            }
        with db.transaction():
            with db.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
            latest = db.get('outbox', item['outbox_id'])
            if latest.get('send_id') != send_id or latest['status'] != 'SENDING':
                db.event(item['project_id'], 'NOTIFICATION_LATE_RECEIPT', {
                    'outbox_id': item['outbox_id'], 'send_id': send_id, 'result': result,
                    'requires_reconciliation': True}, new_id())
                continue
            db.update("outbox", item["outbox_id"], changes)
            db.update("notifications", item["notification_id"], notification_changes)
            db.event(item["project_id"], f"NOTIFICATION_{changes['status']}", {
                "notification_id": item["notification_id"], "outbox_id": item["outbox_id"],
                "attempt_count": attempt_count, "channel_status": result["status"],
            }, new_id())
        processed.append({"outbox_id": item["outbox_id"], **changes})
    return {"processed": len(processed), "items": processed}


@router.post("/notifications/process")
def process_outbox(body: dict):
    return process_notifications(body.get("now"))


@router.get("/projects/{project_id}/notifications")
def list_notifications(project_id):
    return Store().list("notifications", "project_id", project_id)


@router.get("/projects/{project_id}/outbox")
def list_outbox(project_id):
    return Store().list("outbox", "project_id", project_id)


def run_due_schedules():
    current = now()
    results = []
    db = Store()
    for record in db.list("schedules"):
        if not record['enabled'] or not record.get('next_run_at'):
            continue
        scheduled_at = parse_time(record['next_run_at']).astimezone(timezone.utc)
        if scheduled_at > current:
            continue
        policy = record['catch_up_policy']
        selected, due_count = [], 0
        first_due = scheduled_at
        # Compute outside the writer lock so a pause can preempt long catch-up scans.
        for scheduled_at in cron_occurrences(record['cron'], first_due-timedelta(microseconds=1), record['timezone'], current):
            due_count += 1
            if policy == 'run_once':
                selected = [scheduled_at]
            elif policy == 'replay_all' and len(selected) < record['max_catch_up_runs']:
                selected.append(scheduled_at)
            elif policy == 'skip' and scheduled_at >= current.replace(second=0, microsecond=0):
                selected.append(scheduled_at)
        scheduled_at = next_cron(record['cron'], current, record['timezone'])
        with report_transaction(db) as created_paths:
            with db.connect() as connection:
                connection.execute('BEGIN IMMEDIATE')
            execution = db.list("settings", "setting_id", "execution")
            if execution and not execution[-1]['enabled']:
                break
            schedule = db.get('schedules', record['schedule_id'])
            if schedule != record:
                continue
            if db.get("projects", schedule["project_id"])["status"] == "PAUSED":
                continue
            for occurrence in selected:
                results.append(_execute_schedule(db, schedule['schedule_id'], occurrence.isoformat(), created_paths=created_paths))
            db.update('schedules', schedule['schedule_id'], {'next_run_at': scheduled_at.isoformat()}, schedule['version'])
            db.event(schedule['project_id'], 'SCHEDULE_CATCH_UP', {
                'schedule_id': schedule['schedule_id'], 'policy': policy, 'due_count': due_count,
                'executed': len(selected), 'discarded': due_count-len(selected),
                'first_due': first_due.isoformat(), 'data_cutoff': current.isoformat(),
                'next_run_at': scheduled_at.isoformat()}, new_id())
    process_notifications()
    return results
