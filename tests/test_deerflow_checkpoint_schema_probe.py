"""Contract for collecting the pinned clean Gateway's SQLite bootstrap baseline."""

from contextlib import redirect_stdout
from hashlib import sha256
from io import BytesIO, TextIOWrapper
import json
import sqlite3
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from adapters.executors.deerflow.container_runtime import CommandResult
from scripts import master_deerflow_container_kernel_probe as probe


CONTAINER_ID = "ac" * 32
BASELINE = "checkpoint-schema-baseline.json"


def runtime_for(result):
    runtime = SimpleNamespace(
        start=Mock(return_value=CONTAINER_ID), profile=SimpleNamespace(image_id=probe.IMAGE_ID),
        deadline=monotonic() + 9, cli=Mock(),
    )

    def run(args, *, input_data, deadline, retain_payload, validate_output=None):
        runtime.start.assert_called_once_with()
        assert tuple(args) == ("exec", "-i", CONTAINER_ID, "/opt/backend/.venv/bin/python", "-I", "-B", "-")
        assert isinstance(input_data, bytes) and 0 < len(input_data) <= 256 * 1024
        assert monotonic() < deadline <= runtime.deadline and retain_payload is False
        response = result(input_data) if callable(result) else result
        if validate_output is not None:
            validate_output(response)
        return response

    runtime.cli.run.side_effect = run
    return runtime


def test_fixed_payload_reads_only_the_clean_database_and_binds_evidence(tmp_path):
    db_path = tmp_path / "synthetic.db"
    connect = sqlite3.connect
    with connect(db_path) as db:
        db.execute("CREATE TABLE alembic_version (version_num TEXT PRIMARY KEY)")
        db.execute("INSERT INTO alembic_version VALUES ('test_revision')")
        db.execute("CREATE TABLE sample_blob (value BLOB)")
        db.execute("INSERT INTO sample_blob VALUES (x'00FF')")
        db.execute("CREATE TABLE threads_meta (thread_id TEXT)")
        expected_objects = [dict(zip(("type", "name", "tbl_name", "sql"), row)) for row in db.execute(
            "SELECT type, name, tbl_name, sql FROM main.sqlite_schema ORDER BY type, name, tbl_name"
        )]
    db.close()
    statements = []
    progress_intervals = []

    class TracedConnection(sqlite3.Connection):
        def set_progress_handler(self, callback, interval):
            if callback is not None:
                progress_intervals.append(interval)
            return super().set_progress_handler(callback, interval)

        def enable_load_extension(self, enabled):
            assert enabled is False
            return super().enable_load_extension(enabled)

    def connect_fixture(database, *args, **kwargs):
        uri = urlsplit(str(database))
        assert uri.scheme == "file" and not uri.netloc and uri.path == "/work/db/deerflow.db"
        assert parse_qs(uri.query)["mode"] == ["ro"] and kwargs.get("uri") is True
        conn = connect(db_path.as_uri() + "?mode=ro", uri=True, factory=TracedConnection)
        conn.set_trace_callback(lambda sql: statements.append("".join(sql.upper().split())))
        return conn

    def execute_fixed_payload(payload):
        with patch.object(sqlite3, "connect", connect_fixture):
            with TextIOWrapper(BytesIO(), encoding="utf8", write_through=True) as output, redirect_stdout(output):
                exec(compile(payload, "<synthetic schema probe>", "exec"), {"__name__": "__main__"})
                raw = output.buffer.getvalue()
        return CommandResult(0, raw, b"")

    runtime = runtime_for(execute_fixed_payload)
    probe.collect_checkpoint_schema(runtime, tmp_path)
    report = json.loads((tmp_path / BASELINE).read_bytes())
    assert report["status"] == "VERIFIED" and report["review_note"] == "未经人工抽验"
    assert report["container_id"] == CONTAINER_ID and report["image_id"] == probe.IMAGE_ID
    assert report["payload_sha256"] == sha256(runtime.cli.run.call_args.kwargs["input_data"]).hexdigest()
    assert report["sqlite_version"] == sqlite3.sqlite_version and report["objects"] == expected_objects
    assert any(row["type"] == "index" and row["sql"] is None for row in report["objects"])
    assert report["startup_rows"] == {
        "alembic_version": [["test_revision"]], "sample_blob": [[{"base64": "AP8="}]], "threads_meta": [],
    }
    first_schema_read = next(i for i, sql in enumerate(statements) if "SQLITE_SCHEMA" in sql)
    setup = statements[:first_schema_read]
    assert {"PRAGMAQUERY_ONLY=ON", "PRAGMAQUERY_ONLY=1"}.intersection(setup)
    assert {"PRAGMATRUSTED_SCHEMA=OFF", "PRAGMATRUSTED_SCHEMA=0"}.intersection(setup)
    assert progress_intervals and all(value > 0 for value in progress_intervals)
    blob_reads = [sql for sql in statements if sql.startswith("SELECT") and "SAMPLE_BLOB" in sql]
    assert blob_reads and all("LIMIT" in sql for sql in blob_reads)

    original = (tmp_path / BASELINE).read_bytes()
    with pytest.raises(FileExistsError):
        probe.collect_checkpoint_schema(runtime_for(execute_fixed_payload), tmp_path)
    assert (tmp_path / BASELINE).read_bytes() == original


TABLE = {"type": "table", "name": "t", "tbl_name": "t", "sql": "CREATE TABLE t(x)"}
VALID = json.dumps({"sqlite_version": "3.45.0", "objects": [TABLE], "startup_rows": {"t": []}}).encode()


@pytest.mark.parametrize("result", [
    CommandResult(1, VALID, b"fixture failure"),
    CommandResult(None, VALID, b"", "timeout"),
    CommandResult(0, b" " * (256 * 1024) + VALID, b""),
    CommandResult(0, b'{"sqlite_version":"3.45.0","objects":[{"type":"table"}],"startup_rows":{}}', b""),
    CommandResult(0, json.dumps({"sqlite_version": "3.45.0", "objects": [TABLE, TABLE],
                                 "startup_rows": {"t": []}}).encode(), b""),
    CommandResult(0, json.dumps({"sqlite_version": "3.45.0", "objects": [TABLE],
                                 "startup_rows": {"other": []}}).encode(), b""),
])
def test_failed_or_malformed_collection_publishes_no_baseline(tmp_path, result):
    with pytest.raises((RuntimeError, ValueError)):
        probe.collect_checkpoint_schema(runtime_for(result), tmp_path)
    assert not (tmp_path / BASELINE).exists()