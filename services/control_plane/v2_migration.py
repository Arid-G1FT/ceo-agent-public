"""Additive v2 tables. Rollback restores the sanitized pre-migration backup.

Legacy project-scoped user memory is intentionally NOT made globally visible.
"""
V2_TABLES = {
    "coordinators": "coordinator_id", "coordinator_sessions": "session_id",
    "coordinator_threads": "thread_id", "coordinator_messages": "message_id",
    "coordinator_profiles": "owner_id", "coordinator_memories": "memory_id",
    "coordinator_conflicts": "conflict_id", "coordinator_project_index": "index_id",
    "coordinator_open_items": "item_id", "coordinator_triggers": "trigger_id",
    "coordinator_schedules": "schedule_id", "host_capabilities": "capability_id",
    "host_work_orders": "attempt_id", "host_results": "result_id",
    "host_reviews": "review_id", "coordinator_commands": "command_id",
}

# Existing PostgreSQL installations and their offsite manifests share V2_TABLES.
SQLITE_V2_TABLES = V2_TABLES | {
    "planning_cases": "project_id", "planning_records": "record_id",
    "native_turn_terminals": "terminal_id", "outcome_records": "record_id",
}


def migrate(store):
    with store.connect() as db:
        for table in SQLITE_V2_TABLES:
            db.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS native_request_event ON events "
                   "(project_id, json_extract(data,'$.payload.authorization'), json_extract(data,'$.payload.key'))")
        db.execute("CREATE INDEX IF NOT EXISTS native_original_approval ON events "
                   "(project_id, json_extract(data,'$.payload.authorization')) "
                   "WHERE json_extract(data,'$.event_type')='PLANNING_APPROVED'")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS native_terminal_provider ON native_turn_terminals "
                   "(json_extract(data, '$.provider_ref'))")
        for table in ("coordinator_messages", "coordinator_triggers", "host_results", "host_reviews"):
            db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_dedupe ON {table} "
                       "(json_extract(data,'$.dedupe_key')) WHERE json_extract(data,'$.dedupe_key') IS NOT NULL")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS coordinator_sessions_native ON coordinator_sessions "
                   "(json_extract(data,'$.harness'), json_extract(data,'$.provider_session_id'))")
