import hashlib
import json
import os
import stat
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field

from packages.contracts.schemas import new_id, now
from services.control_plane import host_dispatch
from services.control_plane.store import Store, TABLES
from services.control_plane.v2_migration import SQLITE_V2_TABLES, V2_TABLES
from services.control_plane.host import (DeerFlowLease, DeerFlowRunOwner, active_result, deerflow_owner,
                                        emit, fingerprint, get, locked, registered)


router = APIRouter(prefix="/api/v1")


class JobRegistration(DeerFlowLease):
    job_id: UUID


class JobLive(DeerFlowRunOwner):
    job_id: UUID
    root_pid: int = Field(strict=True, gt=0)
    root_member: Literal[True]
    active: int = Field(strict=True, gt=0)
    total: int = Field(strict=True, gt=0)


class JobCleanup(DeerFlowRunOwner):
    job_id: UUID
    active_after: int = Field(strict=True, ge=0, le=0)
    total: int = Field(strict=True, gt=0)


@router.post("/attempts/{attempt_id}/deerflow-job")
def register_deerflow_job(attempt_id: str, body: JobRegistration):
    db = Store()
    with db.transaction():
        locked(db)
        attempt = active_result(db, body, attempt_id)
        if attempt.get("deerflow_container"):
            raise HTTPException(409, "container ownership already registered")
        if (attempt["status"] != "RUNNING" or attempt.get("deerflow_run_id")
                or datetime.fromisoformat(attempt["lease_expires_at"]) <= now()):
            raise HTTPException(409, "job registration must precede the dedicated Run")
        declared = registered(db, body.identity.model_dump())["declaration"]
        if not attempt.get("deerflow_grant_id") or "deerflow.dedicated_windows_job" not in declared["tools"]:
            raise HTTPException(403, "dedicated Windows worker capability and a dispatch grant are required")
        job = {"attempt_id": attempt_id, "job_id": str(body.job_id), "state": "REGISTERED",
               "scope": "dedicated_windows_gateway_process_tree", "grant_id": attempt["deerflow_grant_id"],
               "assurance": "host_reported", "process_cleanup_status": "PENDING", "non_process_resources": "UNVERIFIED"}
        previous = attempt.get("deerflow_job")
        if previous == job:
            return previous
        if previous or db.list("attempts", "deerflow_job.job_id", job["job_id"]):
            raise HTTPException(409, "job ownership already registered")
        db.update("attempts", attempt_id, {"deerflow_job": job})
        emit(db, get(db, "tasks", attempt["task_id"])["project_id"], "DEERFLOW_JOB_REGISTERED", job)
        return job


def owned_job(db, attempt_id, body):
    attempt = get(db, "attempts", attempt_id)
    deerflow_owner(db, attempt, body)
    job = attempt.get("deerflow_job") or {}
    if (job.get("job_id") != str(body.job_id) or attempt.get("deerflow_run_id") != str(body.run_id)
            or attempt.get("deerflow_current_run_id", str(body.run_id)) != str(body.run_id)):
        raise HTTPException(409, "wrong dedicated job or Run")
    return attempt, job


@router.post("/attempts/{attempt_id}/deerflow-job/live")
def observe_job_live(attempt_id: str, body: JobLive):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, job = owned_job(db, attempt_id, body)
        if (attempt["status"] != "RUNNING" or datetime.fromisoformat(attempt["lease_expires_at"]) <= now()
                or body.active > body.total):
            raise HTTPException(409, "live observation requires an active owned Run")
        live = {"run_id": str(body.run_id), "root_pid": body.root_pid, "total": body.total, "active": body.active,
                "root_member": True}
        if job.get("live") == live:
            return job
        if job["state"] != "REGISTERED":
            raise HTTPException(409, "conflicting live observation")
        job = {**job, "state": "OBSERVED", "live": live}
        db.update("attempts", attempt_id, {"deerflow_job": job})
        emit(db, get(db, "tasks", attempt["task_id"])["project_id"], "DEERFLOW_JOB_OBSERVED", job)
        return job


@router.post("/attempts/{attempt_id}/deerflow-job/cleanup")
def observe_job_cleanup(attempt_id: str, body: JobCleanup):
    db = Store()
    with db.transaction():
        locked(db)
        attempt, job = owned_job(db, attempt_id, body)
        stopped = attempt.get("deerflow_cancellation", {})
        if (attempt["status"] != "CANCELLED" or stopped.get("run_id") != str(body.run_id)
                or stopped.get("gateway_status") not in ("interrupted", "success", "error", "timeout")
                or not job.get("live") or body.total < job["live"]["total"]):
            raise HTTPException(409, "prior live job and terminal cancellation observations are required")
        proof = {"attempt_id": attempt_id, "run_id": str(body.run_id), "job_id": str(body.job_id),
                 "active_after": body.active_after, "total": body.total, "method": "TerminateJobObject"}
        if job.get("cleanup_digest") == fingerprint(proof):
            return job
        if job["state"] != "OBSERVED":
            raise HTTPException(409, "conflicting process cleanup receipt")
        job = {**job, "state": "CLOSED", "process_cleanup_status": "CLEANED",
               "cleanup": proof, "cleanup_digest": fingerprint(proof)}
        db.update("attempts", attempt_id, {"deerflow_job": job})
        emit(db, get(db, "tasks", attempt["task_id"])["project_id"], "DEERFLOW_JOB_CLOSED", job)
        return job


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def revoke_snapshot_devices(connection):
    """Invalidate device access only on the detached backup or restore copy."""
    connection.execute("PRAGMA secure_delete=ON")
    connection.execute("UPDATE devices SET data=json_set(data, '$.token_hash', '', '$.status', 'REVOKED')")
    connection.execute("DELETE FROM settings WHERE id GLOB 'mobile-invite/*'")
    connection.execute("DELETE FROM settings WHERE id GLOB 'secretary-connection:*' "
                       "OR id GLOB 'verified-host:*' OR id GLOB 'dsh-routes:*'")
    connection.execute("UPDATE settings SET data=json_set(data, '$.kind', 'paused', '$.connection_id', NULL) "
                       "WHERE id GLOB 'secretary-primary:*'")
    connection.execute("UPDATE settings SET data=json_remove(json_set(data, '$.revoked', json('true')), '$.secret_hash') "
                       "WHERE id GLOB 'mobile-device/*'")


def snapshot_records(connection, legacy=False):
    """Validate before Store can create missing tables or run migrations."""
    expected = set(TABLES) | set(SQLITE_V2_TABLES) | {"events"}
    schema = connection.execute("SELECT name, type FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'").fetchall()
    actual = {name for name, kind in schema if kind == "table"}
    from .outcome_observations import check_snapshot
    check_snapshot(connection, actual)
    # An unused follow-up archive can be absent in older snapshots; do not relax
    # any previous checks for partial planning schemas or missing native receipts.
    schema_tables = actual - {"outcome_records"}
    old_expected = expected - {"outcome_records"}
    previous = set(TABLES) | set(V2_TABLES) | {"events"}
    before_terminals = old_expected - {"native_turn_terminals"}
    if "native_turn_terminals" not in actual and "events" in actual and connection.execute(
            "SELECT 1 FROM events WHERE json_extract(data,'$.event_type')='NATIVE_TURN_RECORDED' LIMIT 1").fetchone():
        raise HTTPException(409, "native turn archive missing")
    # An eagerly created but unused optional receipt table does not change the
    # predecessor format. Keep the exact table allow-list and reject all partial
    # planning schemas, orphan receipts and proof of previously used archives.
    predecessor = schema_tables == previous or schema_tables == previous | {"native_turn_terminals"}
    if (schema_tables not in (old_expected, before_terminals) and not predecessor and not (legacy and schema_tables == set(TABLES) | {"events"})) or any(kind in ("view", "trigger") for _, kind in schema):
        raise HTTPException(422, "unsupported database schema")
    if predecessor and (connection.execute(
            "SELECT 1 FROM events WHERE json_extract(data,'$.event_type') GLOB 'PLANNING_*' "
            "OR json_extract(data,'$.event_type')='NATIVE_TURN_RECORDED' LIMIT 1").fetchone()
            or ("native_turn_terminals" in actual and connection.execute(
                "SELECT 1 FROM native_turn_terminals LIMIT 1").fetchone())):
        raise HTTPException(409, "planning archive missing")
    if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise HTTPException(409, "database integrity check failed")
    records = {}
    for table in sorted(expected - {"events"}):
        if table not in actual:
            records[table] = {}
            continue
        columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
        if columns != {"id", "data"}:
            raise HTTPException(422, "unsupported table schema")
        records[table] = {}
        for key, raw in connection.execute(f"SELECT id, data FROM {table}"):
            item = json.loads(raw)
            if not isinstance(item, dict) or item.get(Store._key(table)) != key:
                raise HTTPException(409, f"record identity mismatch: {table}/{key}")
            records[table][key] = item
    return records


def verify_references(rows):
    def ref(table, key):
        if key not in rows[table]:
            raise HTTPException(409, f"dangling reference: {table}/{key}")
        return rows[table][key]

    task_ids = {}
    for pid, current in rows["planning_cases"].items():
        from .planning.iteration import archived
        ref("projects", pid)
        task_ids[pid] = set()
        for case in [current, *archived(current)]:
            if task_ids[pid].intersection(case["bindings"]):
                raise HTTPException(409, "repeated task across engineering rounds")
            task_ids[pid].update(case["bindings"])
            for call in case["calls"]:
                if call.get("receipt", {}).get("accepted"):
                    record = ref("planning_records", call["ticket"])
                    if (record["project_id"] != pid or record["actor"] != call["actor"]
                            or record["kind"] != call["kind"] or fingerprint(record["answer"]) != record["stamp"]):
                        raise HTTPException(409, "planning original mismatch")
            for tid, binding in case["bindings"].items():
                task = ref("tasks", tid)
                if task["project_id"] != pid or task["planning"]["decision"] != binding["handoff"]["decision"]:
                    raise HTTPException(409, "planning binding mismatch")
    for node in rows["responsibility_nodes"].values():
        ref("projects", node["project_id"])
        if node.get("parent_node_id"):
            if ref("responsibility_nodes", node["parent_node_id"])["project_id"] != node["project_id"]:
                raise HTTPException(409, "cross-project responsibility parent")
    for contract in rows["responsibility_contracts"].values():
        ref("responsibility_nodes", contract["node_id"])
    for task in rows["tasks"].values():
        ref("projects", task["project_id"])
        if task.get("planning") and task["task_id"] not in task_ids.get(task["project_id"], set()):
            raise HTTPException(409, "missing task decision")
        if ref("responsibility_nodes", task["node_id"])["project_id"] != task["project_id"]:
            raise HTTPException(409, "cross-project task node")
        for key in task.get("dependencies", []):
            if ref("tasks", key)["project_id"] != task["project_id"]:
                raise HTTPException(409, "cross-project task dependency")
        for key in task.get("attempt_ids", []):
            if ref("attempts", key)["task_id"] != task["task_id"]:
                raise HTTPException(409, "task attempt mismatch")
    for attempt in rows["attempts"].values():
        ref("tasks", attempt["task_id"])
        for table, field in (("artifacts", "artifact_ids"), ("evidence", "evidence_ids")):
            for key in attempt.get(field, []):
                if ref(table, key)["attempt_id"] != attempt["attempt_id"]:
                    raise HTTPException(409, "attempt output mismatch")
        if attempt.get("review_id"):
            if ref("reviews", attempt["review_id"])["attempt_id"] != attempt["attempt_id"]:
                raise HTTPException(409, "attempt review mismatch")
    for artifact in rows["artifacts"].values():
        key = artifact["attempt_id"]
        if key.startswith("routine:"):
            run = ref("schedule_runs", key.removeprefix("routine:"))
            if run.get("artifact_id") != artifact["artifact_id"]:
                raise HTTPException(409, "routine artifact mismatch")
        else:
            ref("attempts", key)
    for item in rows["evidence"].values():
        attempt = ref("attempts", item["attempt_id"])
        artifact = ref("artifacts", item["artifact_id"])
        if attempt["task_id"] != item["task_id"] or artifact["attempt_id"] != item["attempt_id"]:
            raise HTTPException(409, "evidence lineage mismatch")
    for review in rows["reviews"].values():
        ref("attempts", review["attempt_id"])
        for key in review.get("evidence_refs", []):
            if ref("evidence", key)["attempt_id"] != review["attempt_id"]:
                raise HTTPException(409, "review evidence mismatch")
    for routine in rows["routines"].values():
        ref("projects", routine["project_id"])
        ref("responsibility_nodes", routine["owner_node_id"])
    for schedule in rows["schedules"].values():
        ref("routines", schedule["routine_id"])
    for run in rows["schedule_runs"].values():
        ref("schedules", run["schedule_id"])
        if run.get("artifact_id"):
            ref("artifacts", run["artifact_id"])


@router.post("/system/backups", status_code=201)
def create_backup():
    db = Store()
    if db.backend != "sqlite":
        raise HTTPException(501, "Portable SQLite backups are unavailable for this database backend.")
    backup_id = new_id()
    root = Path(os.environ.get("CEO_AGENT_BACKUPS", "data/backups"))
    root.mkdir(parents=True, exist_ok=True)
    destination = root / f"{backup_id}.zip"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        database_copy = Path(temporary) / "database.sqlite3"
        source = sqlite3.connect(db.path)
        target = sqlite3.connect(database_copy)
        with target:
            source.backup(target)
            revoke_snapshot_devices(target)
        source.close()
        target.execute("VACUUM")
        records = snapshot_records(target)
        target.close()
        verify_references(records)
        contents = {"database.sqlite3": database_copy.read_bytes()}
        artifacts = []
        for artifact in records["artifacts"].values():
            path = Path(artifact["storage_path"])
            if not path.is_file():
                raise HTTPException(409, f"artifact missing: {artifact['artifact_id']}")
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != artifact["sha256"]:
                raise HTTPException(409, f"artifact hash mismatch: {artifact['artifact_id']}")
            contents[f"artifacts/{artifact['artifact_id']}"] = content
            artifacts.append({"artifact_id": artifact["artifact_id"], "name": artifact["name"], "sha256": artifact["sha256"]})
        from adapters.executors.kimi_code.provider import ledger_path
        ledger_source = ledger_path()
        if ledger_source.is_file():
            contents["budget-ledger.json"] = ledger_source.read_bytes()
        files = {name: hashlib.sha256(content).hexdigest() for name, content in contents.items()}
        manifest = {
            "schema_version": "ceo-backup/v2", "backup_id": backup_id, "created_at": now().isoformat(),
            "database_schema_version": "ceo-store/v2",
            "files": files, "artifacts": artifacts, "secrets_included": False,
            "device_sessions": "revoked_and_token_hashes_removed",
            "encryption": "none; local restore drill only; encrypted cloud backup unverified",
            "budget": {"status": "SNAPSHOT" if "budget-ledger.json" in contents else "MISSING",
                       "source": str(ledger_source.resolve()), "atomic_with_database": False,
                       "reconciliation_required": True},
        }
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            for name, content in contents.items():
                package.writestr(name, content)
    backup = db.insert("backups", {
        "backup_id": backup_id, "status": "CREATED", "storage_path": str(destination.resolve()),
        "sha256": sha256(destination), "size_bytes": destination.stat().st_size,
        "duration_ms": round((time.monotonic() - started) * 1000, 3),
        "reliability": "UNVERIFIED_UNTIL_RESTORE_DRILL",
    })
    return backup


@router.post("/system/backups/{backup_id}/restore-drill")
def restore_drill(backup_id):
    try:
        return _restore_drill(backup_id)
    except (KeyError, TypeError, ValueError, sqlite3.Error, zipfile.BadZipFile):
        raise HTTPException(422, "malformed backup data")
    except OSError:
        raise HTTPException(409, "backup file is unavailable")


def _restore_drill(backup_id):
    db = Store()
    if db.backend != "sqlite":
        raise HTTPException(501, "Portable SQLite restore drills are unavailable for this database backend.")
    try:
        backup = db.get("backups", backup_id)
    except KeyError:
        raise HTTPException(404, "backup not found")
    started = time.monotonic()
    if sha256(backup["storage_path"]) != backup["sha256"]:
        raise HTTPException(409, "backup package hash mismatch")
    root = Path(os.environ.get("CEO_AGENT_BACKUPS", "data/backups")) / "restore-drills" / new_id()
    root.mkdir(parents=True, exist_ok=False)
    with zipfile.ZipFile(backup["storage_path"]) as package:
        names = package.namelist()
        if len(names) != len(set(names)):
            raise HTTPException(422, "duplicate backup entry")
        if any(stat.S_ISLNK(info.external_attr >> 16) for info in package.infolist()):
            raise HTTPException(422, "backup symlinks are unsupported")
        if sum(info.file_size for info in package.infolist()) > 1024 * 1024 * 1024:
            raise HTTPException(422, "local restore exceeds 1 GiB limit")
        for name in names:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name or str(path) != name:
                raise HTTPException(422, "unsafe backup entry")
        manifest = json.loads(package.read("manifest.json"))
        if not isinstance(manifest, dict) or manifest.get("schema_version") not in ("ceo-backup/v1", "ceo-backup/v2") or manifest.get("backup_id") != backup_id:
            raise HTTPException(422, "unsupported backup schema or identity")
        legacy = manifest["schema_version"] == "ceo-backup/v1"
        if not legacy and manifest.get("database_schema_version") != "ceo-store/v2":
            raise HTTPException(422, "unsupported database version")
        if legacy:
            manifest["budget"] = {"status": "MISSING"}
        if not isinstance(manifest["artifacts"], list) or not isinstance(manifest["files"], dict):
            raise HTTPException(422, "malformed backup manifest")
        if len({item["artifact_id"] for item in manifest["artifacts"]}) != len(manifest["artifacts"]):
            raise HTTPException(422, "duplicate artifact in manifest")
        if manifest["budget"]["status"] not in ("SNAPSHOT", "MISSING"):
            raise HTTPException(422, "unknown budget snapshot state")
        expected = {"database.sqlite3"} | {f"artifacts/{item['artifact_id']}" for item in manifest["artifacts"]}
        if manifest["budget"]["status"] == "SNAPSHOT":
            expected.add("budget-ledger.json")
        if set(manifest["files"]) != expected or set(names) != expected | {"manifest.json"}:
            raise HTTPException(422, "backup entries do not match manifest")
        for name, digest in manifest["files"].items():
            if hashlib.sha256(package.read(name)).hexdigest() != digest:
                raise HTTPException(409, f"backup hash mismatch: {name}")
        database_path = (root / "database.sqlite3").resolve()
        database_path.write_bytes(package.read("database.sqlite3"))
        with sqlite3.connect(database_path) as restored:
            records = snapshot_records(restored, legacy=legacy)
            verify_references(records)
            revoke_snapshot_devices(restored)
            registered = records["artifacts"]
            if {item["artifact_id"] for item in manifest["artifacts"]} != set(registered):
                raise HTTPException(409, "artifact manifest differs from database snapshot")
            for artifact in manifest["artifacts"]:
                key = artifact["artifact_id"]
                content = package.read(f"artifacts/{key}")
                if hashlib.sha256(content).hexdigest() != artifact["sha256"] or artifact["sha256"] != registered[key]["sha256"]:
                    raise HTTPException(409, "artifact hash mismatch during restore")
                path = (root / "artifacts" / key).resolve()
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                registered[key]["storage_path"] = str(path)
                restored.execute("UPDATE artifacts SET data=? WHERE id=?", (json.dumps(registered[key]), key))
            restored.execute("INSERT OR REPLACE INTO settings (id,data) VALUES ('execution',?)",
                             (json.dumps({"setting_id": "execution", "enabled": False, "reason": "isolated restore; budget reconciliation required"}),))
        ledger_copy = None
        if "budget-ledger.json" in expected:
            ledger_copy = (root / "budget-ledger.json").resolve()
            ledger_copy.write_bytes(package.read("budget-ledger.json"))
    result = {
        "status": "PASSED", "backup_id": backup_id, "project_count": len(records["projects"]),
        "database_path": str(database_path), "ledger_path": str(ledger_copy) if ledger_copy else None,
        "reference_integrity_verified": True, "execution_enabled": False,
        "legacy_format": legacy,
        "budget_restore": "RECONCILIATION_REQUIRED" if ledger_copy else "BLOCKED_MISSING_LEDGER",
        "hash_verified": True, "rto_seconds_observed": round(time.monotonic() - started, 3),
        "scope": "local isolated restore; cloud RPO/RTO unverified", "review_note": "未经人工抽验",
    }
    db.update("backups", backup_id, {"status": "RESTORE_VERIFIED", "last_restore_drill": result})
    return result


@router.get("/system/backups")
def list_backups():
    return Store().list("backups")


@router.get("/projects/{project_id}/system/export")
def export_project(project_id):
    db = Store()
    try:
        audit = db.audit(project_id)
    except KeyError:
        raise HTTPException(404, "project not found")
    audit["memories"] = db.list("memories", "project_id", project_id)
    audit["collaborations"] = db.list("collaborations", "project_id", project_id)
    audit["routines"] = db.list("routines", "project_id", project_id)
    audit["schedules"] = db.list("schedules", "project_id", project_id)
    audit["learning_candidates"] = db.list("learning_candidates", "project_id", project_id)
    audit["evaluation_runs"] = db.list("evaluation_runs", "project_id", project_id)
    return {"schema_version": "ceo-project-export/v1", "manifest": {"secrets_included": False, "project_id": project_id}, "data": audit}


@router.post("/system/pause")
def pause_system(body: dict):
    enabled = bool(body.get("enabled", True))
    db = Store()
    with db.transaction():
        locked(db)
        if not enabled:
            host_dispatch.require_idle_sends(db)
        current = db.list("settings", "setting_id", "execution")
        if current:
            setting = db.update("settings", "execution", {"enabled": enabled})
        else:
            setting = db.insert("settings", {"setting_id": "execution", "enabled": enabled})
    return {"pause_new_execution": not enabled, **setting}


@router.get("/system/status")
def system_status():
    db = Store()
    execution = db.list("settings", "setting_id", "execution")
    return {
        "execution_enabled": execution[-1]["enabled"] if execution else True,
        "database": db.backend, "environment": "local",
        "cloud_business_api": "unverified", "deerflow_l2": "unverified",
        "notification_delivery": "channel_acceptance_only; handset_delivery_separate",
        "review_note": "未经人工抽验",
    }
