import hashlib
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from packages.contracts.schemas import new_id, now
from services.control_plane.domain import DomainError
from services.control_plane.v2_migration import SQLITE_V2_TABLES, V2_TABLES, migrate


TABLES = (
    "projects", "goals", "responsibility_nodes", "responsibility_contracts",
    "tasks", "attempts", "artifacts", "evidence", "reviews", "decisions",
    "grants", "suspensions", "devices", "policy_grants", "provider_events",
    "collaborations", "collaboration_messages", "memories", "memory_conflicts",
    "context_manifests", "handoffs", "learning_candidates", "evaluation_suites",
    "evaluation_runs", "playbooks", "routines", "schedules", "schedule_runs",
    "notifications", "outbox", "backups", "settings",
)


class Store:
    def __init__(self, path=None):
        self.backend = "sqlite" if path is not None else os.environ.get("CEO_AGENT_DB_BACKEND", "sqlite")
        if os.environ.get("CEO_AGENT_DB_EXISTING_ONLY") == "1" and self.backend != "postgres":
            raise RuntimeError("existing-only mode requires postgres")
        self._local = threading.local()
        if self.backend == "postgres":
            from services.control_plane import postgres_store
            self.path = None
            postgres_store.initialize((*TABLES, *V2_TABLES), (
                "schedule_runs", "collaboration_messages", "outbox", "provider_events",
                "coordinator_messages", "coordinator_triggers", "host_results", "host_reviews"))
            return
        if self.backend != "sqlite":
            raise ValueError("unknown database backend")
        self.path = path or os.environ.get("CEO_AGENT_DB", "data/ceo-agent.sqlite3")
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            for table in TABLES:
                db.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
                if table in ("schedule_runs", "collaboration_messages", "outbox", "provider_events"):
                    db.execute(f"""CREATE UNIQUE INDEX IF NOT EXISTS {table}_dedupe
                        ON {table} (json_extract(data, '$.dedupe_key'))
                        WHERE json_extract(data, '$.dedupe_key') IS NOT NULL""")
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                cursor INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT UNIQUE NOT NULL,
                project_id TEXT NOT NULL,
                data TEXT NOT NULL
            )""")
        migrate(self)

    @contextmanager
    def connect(self):
        existing = getattr(self._local, "db", None)
        if existing is not None:
            yield existing
            return
        if self.backend == "postgres":
            from services.control_plane import postgres_store
            with postgres_store.connect() as db:
                yield db
            return
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            # A normal installation without an owner-confirmed migration does nothing here.
            from .dsh_cold_handoff import bind_connection
            bind_connection(db, self.path)
            yield db
            try:
                db.commit()
            except sqlite3.OperationalError as exc:
                # A busy COMMIT leaves the transaction active. Retry the commit once,
                # never the statements (or any model call) inside the context.
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY or not db.in_transaction:
                    raise
                db.commit()
        finally:
            db.close()

    @contextmanager
    def transaction(self, *, read_snapshot=False):
        if getattr(self._local, "db", None) is not None:
            yield self
            return
        with self.connect() as db:
            if read_snapshot:
                # Keep related reads consistent without taking the command writer lock.
                if self.backend == "postgres":
                    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                elif not db.in_transaction:
                    db.execute("BEGIN")
            elif self.backend == "postgres":
                # Acquire the command lock before reads that determine later writes.
                db.execute("BEGIN IMMEDIATE")
            self._local.db = db
            try:
                yield self
            finally:
                self._local.db = None

    @staticmethod
    def _key(table):
        if table in SQLITE_V2_TABLES:
            return SQLITE_V2_TABLES[table]
        return {
            "projects": "project_id", "goals": "goal_id", "tasks": "task_id",
            "responsibility_nodes": "node_id", "responsibility_contracts": "contract_id",
            "attempts": "attempt_id", "artifacts": "artifact_id", "evidence": "evidence_id",
            "reviews": "review_id", "decisions": "decision_id", "grants": "grant_id",
            "suspensions": "suspension_id", "devices": "device_id", "policy_grants": "grant_id",
            "provider_events": "provider_event_id", "collaborations": "collaboration_id",
            "collaboration_messages": "message_id", "memories": "memory_id",
            "memory_conflicts": "conflict_id", "context_manifests": "manifest_id",
            "handoffs": "handoff_id", "learning_candidates": "candidate_id",
            "evaluation_suites": "suite_id", "evaluation_runs": "run_id",
            "playbooks": "playbook_id", "routines": "routine_id", "schedules": "schedule_id",
            "schedule_runs": "run_id", "notifications": "notification_id", "outbox": "outbox_id",
            "backups": "backup_id", "settings": "setting_id",
        }[table]

    def insert(self, table, item):
        data = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        key = self._key(table)
        data.setdefault(key, new_id())
        data.setdefault("version", 1)
        data.setdefault("created_at", now().isoformat())
        with self.connect() as db:
            insert = f"INSERT INTO {table} (id, data) VALUES (?, ?)"
            params = (data[key], json.dumps(data, ensure_ascii=False))
            cursor = db.execute(insert + (" ON CONFLICT DO NOTHING" if "dedupe_key" in data else ""), params)
            if cursor.rowcount == 0:
                field = "data::jsonb ->> 'dedupe_key'" if self.backend == "postgres" else "json_extract(data, '$.dedupe_key')"
                row = db.execute(f"SELECT data FROM {table} WHERE {field}=?", (data["dedupe_key"],)).fetchone()
                if row is None:
                    # The collision wasn't a replay of this dedupe key. Preserve the native constraint error.
                    db.execute(insert, params)
                    return data
                old = json.loads(row["data"])
                fingerprint = lambda value: hashlib.sha256(json.dumps({k: v for k, v in value.items() if k not in (key, "created_at", "updated_at")}, sort_keys=True).encode()).hexdigest()
                if fingerprint(old) != fingerprint(data):
                    raise DomainError("idempotency key has different content")
                return old
        return data

    def put(self, table, item, expected_version=None):
        data = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        key = self._key(table)
        immutable = table in ("artifacts", "playbooks", "evaluation_suites", "evaluation_runs", "planning_records", "native_turn_terminals")
        current = self.get(table, data[key]) if immutable or expected_version is not None else None
        if immutable:
            if current != data or (expected_version is not None and current.get("version", 1) != int(expected_version)):
                raise DomainError(f"{table} record is immutable")
            return current
        if expected_version is not None:
            if current.get("version", 1) != int(expected_version):
                raise DomainError("entity version conflict")
            data["version"] = int(expected_version) + 1
            data["updated_at"] = now().isoformat()
        with self.connect() as db:
            version = "(data::jsonb ->> 'version')::integer" if self.backend == "postgres" else "json_extract(data, '$.version')"
            cursor = db.execute(
                f"UPDATE {table} SET data=? WHERE id=?" + (f" AND {version}=?" if expected_version is not None else ""),
                (json.dumps(data, ensure_ascii=False), data[key], *( [expected_version] if expected_version is not None else [])),
            )
            if expected_version is not None and cursor.rowcount != 1:
                raise DomainError("entity version conflict")
        return data

    def update(self, table, object_id, changes, expected_version=None):
        data = self.get(table, object_id)
        data.update(changes)
        return self.put(table, data, expected_version)

    def get(self, table, object_id):
        self._key(table)
        with self.connect() as db:
            row = db.execute(f"SELECT data FROM {table} WHERE id=?", (object_id,)).fetchone()
        if row is None:
            raise KeyError(object_id)
        return json.loads(row["data"])

    def list(self, table, field=None, value=None):
        self._key(table)
        query = f"SELECT data FROM {table}"
        params = ()
        if field:
            if self.backend == "postgres":
                query += " WHERE data::jsonb #> ?::text[] = ?::jsonb"
                params = (field.split("."), json.dumps(value))
            else:
                query += " WHERE json_extract(data, ?)=?"
                params = (f"$.{field}", value)
        query += " ORDER BY row_order" if self.backend == "postgres" else " ORDER BY rowid"
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [json.loads(row["data"]) for row in rows]

    def event(self, project_id, event_type, payload, event_id, input_event_ids=None,
              coalescing_key=None, coalescing_reason=None, max_causal_depth=32):
        from packages.contracts.schemas import Decision, Event
        input_event_ids = input_event_ids or []
        if coalescing_key:
            raise DomainError("coalescing requires trusted compatible unleased inputs")
        causal_root = None
        depth = 0
        if input_event_ids:
            with self.connect() as db:
                rows = db.execute(
                    f"SELECT data FROM events WHERE event_id IN ({','.join('?' * len(input_event_ids))})",
                    input_event_ids,
                ).fetchall()
            if len(rows) != len(input_event_ids):
                raise DomainError("unknown causal input event")
            parents = [json.loads(row["data"]) for row in rows]
            if any(item["project_id"] != project_id for item in parents):
                raise DomainError("causal input belongs to another project")
            depth = max(item["causal_depth"] for item in parents) + 1
            causal_root = next((item["causal_root_event_id"] for item in parents if item["causal_root_event_id"]), parents[0]["event_id"])
            if depth > max_causal_depth:
                self.insert("decisions", Decision(
                    decision_id=event_id, project_id=project_id, decision_type="APPROVAL",
                    requested_action={"type": "CAUSAL_DEPTH_LIMIT", "event_type": event_type,
                                      "causal_depth": depth, "input_event_ids": input_event_ids},
                ))
                raise DomainError("causal depth limit reached; decision recorded")
        event = Event(
            event_id=event_id, project_id=project_id, event_type=event_type, payload=payload,
            causal_root_event_id=causal_root, causal_depth=depth,
            input_event_ids=input_event_ids, coalescing_key=coalescing_key,
            coalescing_reason=coalescing_reason,
        )
        data = event.model_dump(mode="json")
        with self.connect() as db:
            if not db.in_transaction:
                db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT cursor, data FROM events WHERE event_id=?", (event_id,)).fetchone()
            if existing is None:
                inserted = db.execute("INSERT INTO events (event_id, project_id, data) VALUES (?, ?, ?) RETURNING cursor",
                                      (event.event_id, project_id, json.dumps(data))).fetchone()
                return {"cursor": inserted["cursor"], **data}
            old = json.loads(existing["data"])
            comparable_old = {key: value for key, value in old.items() if key != "created_at"}
            comparable_new = {key: value for key, value in data.items() if key != "created_at"}
            if comparable_old != comparable_new:
                raise DomainError("duplicate event id has different content")
            return {"cursor": existing["cursor"], **old}

    def check_fencing(self, attempt_id, fencing_token):
        attempt = self.get("attempts", attempt_id)
        if attempt["fencing_token"] != fencing_token:
            raise DomainError("stale fencing token")
        if attempt["status"] in ("CANCELLED", "COMPLETED", "FAILED") or (
            attempt.get("provider") == "host" and attempt["status"] in ("SUBMITTED", "BLOCKED")
        ):
            raise DomainError("attempt is not active")
        return attempt

    def rotate_lease(self, attempt_id):
        return self.update("attempts", attempt_id, {
            "fencing_token": new_id(), "lease_expires_at": None, "updated_at": now().isoformat(),
        })

    def recover_hanging_attempts(self):
        recovered = []
        for attempt in self.list("attempts"):
            if attempt["status"] == "RUNNING":
                if attempt.get("provider") == "host":
                    # Native sessions are external; restart cannot invent their outcome.
                    recovered.append(self.update("attempts", attempt["attempt_id"], {
                        "reconciliation_status": "PENDING", "recovery_note": "host status requires reconciliation",
                    }))
                    continue
                recovered.append(self.update("attempts", attempt["attempt_id"], {
                    "status": "FAILED", "lease_expires_at": None, "updated_at": now().isoformat(),
                }))
        return recovered

    def events(self, project_id, after=0, limit=100):
        with self.connect() as db:
            rows = db.execute(
                "SELECT cursor, data FROM events WHERE project_id=? AND cursor>? ORDER BY cursor LIMIT ?",
                (project_id, after, limit),
            ).fetchall()
            latest = db.execute("SELECT COALESCE(MAX(cursor), 0) AS n FROM events WHERE project_id=?", (project_id,)).fetchone()["n"]
        items = [{"cursor": row["cursor"], **json.loads(row["data"])} for row in rows]
        return {"items": items, "next_cursor": items[-1]["cursor"] if items else after, "latest_cursor": latest}

    def snapshot(self, project_id):
        return {
            "project": self.get("projects", project_id),
            "goals": self.list("goals", "project_id", project_id),
            "responsibility_nodes": self.list("responsibility_nodes", "project_id", project_id),
            "tasks": self.list("tasks", "project_id", project_id),
            "latest_cursor": self.events(project_id)["latest_cursor"],
        }

    def audit(self, project_id):
        from adapters.executors.kimi_code.provider import load_ledger

        attempts = []
        artifacts = []
        evidence = []
        reviews = []
        for task in self.list("tasks", "project_id", project_id):
            for attempt_id in task["attempt_ids"]:
                attempt = self.get("attempts", attempt_id)
                attempts.append(attempt)
                for artifact_id in attempt["artifact_ids"]:
                    artifact = self.get("artifacts", artifact_id)
                    artifact["evidence_ids"] = [
                        item["evidence_id"] for item in evidence + [
                            self.get("evidence", item) for item in attempt["evidence_ids"]
                        ] if item["artifact_id"] == artifact_id
                    ]
                    review = self.get("reviews", attempt["review_id"]) if attempt["review_id"] else None
                    artifact["review_status"] = review["status"] if review else "PENDING"
                    # AI_REVIEWED records that a review ran, including returned work.
                    if (review and review.get("reviewer_type") == "HOST_INDEPENDENT"
                            and review.get("attempt_id") == attempt_id == artifact.get("attempt_id")
                            and review.get("conclusion") in ("PASSED", "UNVERIFIED")):
                        artifact["review_conclusion"] = review["conclusion"]
                    artifacts.append(artifact)
                evidence.extend(self.get("evidence", item) for item in attempt["evidence_ids"])
                if attempt["review_id"]:
                    reviews.append(self.get("reviews", attempt["review_id"]))
        known_artifacts = {item["artifact_id"] for item in artifacts}
        for artifact in self.list("artifacts", "project_id", project_id):
            if artifact["artifact_id"] not in known_artifacts:
                artifacts.append(artifact)
        attempt_ids = {item["attempt_id"] for item in attempts}
        ledger = load_ledger()
        usage_records = [item for item in ledger["records"] if item.get("attempt_id") in attempt_ids]
        nodes = self.list("responsibility_nodes", "project_id", project_id)
        node_ids = {item["node_id"] for item in nodes}
        decisions = self.list("decisions", "project_id", project_id)
        decision_ids = {item["decision_id"] for item in decisions}
        providers = {item['provider'] for item in attempts}
        return {
            "exported_at": now().isoformat(),
            "provider_mode": ('NATIVE_HOST' if providers == {'host'} else 'MIXED_HOST_AND_LEGACY' if 'host' in providers
                              else 'REAL_KIMI' if 'kimi' in providers else 'FAKE_SIMULATED_ONLY'),
            "host_work_orders": [item for item in self.list('host_work_orders') if item['attempt_id'] in attempt_ids],
            "host_results": [item for item in self.list('host_results') if item['result']['attempt_id'] in attempt_ids],
            "host_reviews": [item for item in self.list('host_reviews') if item['response']['attempt_id'] in attempt_ids],
            "native_usage": [{'attempt_id': item['attempt_id'], **item.get('usage', {'status': 'UNAVAILABLE'})}
                             for item in attempts if item['provider'] == 'host'],
            "identity_assurance": 'LOCAL_MAPPING_NOT_AUTHENTICATED; verify native host receipts',
            "real_provider_requests": len(usage_records),
            "real_provider_tokens": (None if any(item.get('tokens') is None for item in usage_records)
                                     else sum(item['tokens'] for item in usage_records)),
            "real_provider_usage_status": ('UNAVAILABLE' if any(item.get('tokens') is None for item in usage_records) else 'OBSERVED'),
            "real_provider_observed_tokens": sum(item['tokens'] for item in usage_records if type(item.get('tokens')) is int),
            "usage_ledger": {**ledger, "records": usage_records},
            "project": self.get("projects", project_id),
            "goals": self.list("goals", "project_id", project_id),
            "responsibility_nodes": nodes,
            "responsibility_contracts": [
                item for item in self.list("responsibility_contracts") if item["node_id"] in node_ids
            ],
            "tasks": self.list("tasks", "project_id", project_id),
            "attempts": attempts,
            "artifacts": artifacts,
            "evidence": evidence,
            "reviews": reviews,
            "decisions": decisions,
            "grants": [item for item in self.list("grants") if item["decision_id"] in decision_ids],
            "suspensions": [item for item in self.list("suspensions") if item["attempt_id"] in attempt_ids],
            "events": self.events(project_id, limit=10000)["items"],
        }
