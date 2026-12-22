"""PostgreSQL connection and schema used by the Kernel's existing document store."""
from contextlib import contextmanager
import os

import psycopg
from psycopg.rows import dict_row


class PostgresConnection:
    def __init__(self, connection):
        self.connection = connection
        self.in_transaction = False

    def _lock_writer(self):
        if not self.in_transaction:
            # Match the single consistent writer used by Kernel commands and event cursors.
            self.connection.execute("SELECT pg_advisory_xact_lock(641105872, 1)")
            self.in_transaction = True

    def execute(self, statement, params=()):
        if statement == "BEGIN IMMEDIATE":
            self._lock_writer()
            return
        if statement.startswith(("INSERT ", "UPDATE ", "DELETE ")):
            self._lock_writer()
        return self.connection.execute(statement.replace("?", "%s"), params)


@contextmanager
def connect():
    # libpq binds PGHOST, PGPORT, PGDATABASE, PGUSER and PGPASSWORD in the driver.
    with psycopg.connect(connect_timeout=5, row_factory=dict_row,
                         options="-c search_path=pg_catalog,ceo_agent_kernel -c lock_timeout=10000") as connection:
        yield PostgresConnection(connection)


def initialize(tables, dedupe_tables):
    schema = "ceo_agent_kernel"
    with connect() as db:
        def ready():
            return db.execute("SELECT to_regclass('ceo_agent_kernel.schema_v1') IS NOT NULL AS ready").fetchone()["ready"]

        if ready():
            return
        if os.environ.get("CEO_AGENT_DB_EXISTING_ONLY") == "1":
            raise RuntimeError("existing PostgreSQL business schema is required")
        db.execute("SELECT pg_advisory_xact_lock(641105872, 2)")
        if ready():
            return
        db.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        for table in tables:
            db.execute(f"CREATE TABLE IF NOT EXISTS {schema}.{table} (id TEXT PRIMARY KEY, data TEXT NOT NULL, "
                       "row_order BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE)")
        for table in dedupe_tables:
            db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {table}_dedupe ON {schema}.{table} "
                       "((data::jsonb ->> 'dedupe_key'))")
        db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS coordinator_sessions_native ON {schema}.coordinator_sessions "
                   "((data::jsonb ->> 'harness'), (data::jsonb ->> 'provider_session_id'))")
        db.execute(f"CREATE TABLE IF NOT EXISTS {schema}.events (cursor BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, "
                   "event_id TEXT UNIQUE NOT NULL, project_id TEXT NOT NULL, data TEXT NOT NULL)")
        db.execute(f"CREATE INDEX IF NOT EXISTS events_project_cursor ON {schema}.events (project_id, cursor)")
        db.execute(f"CREATE TABLE {schema}.schema_v1 (installed_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        db.execute(f"INSERT INTO {schema}.schema_v1 DEFAULT VALUES")
