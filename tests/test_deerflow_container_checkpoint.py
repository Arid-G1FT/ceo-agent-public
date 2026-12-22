from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import stat
from types import SimpleNamespace

import pytest

from adapters.executors.deerflow import container_checkpoint as checkpoint
from adapters.executors.deerflow.container_checkpoint import (
    CheckpointError,
    CheckpointIdentity,
    create_snapshot,
    restore_snapshot,
)


ATTEMPT = "12345678-1234-4234-8234-123456789aba"
PARENT = "12345678-1234-4234-8234-123456789abb"
HEAD = "12345678-1234-4234-8234-123456789abc"
FOREIGN = "12345678-1234-4234-8234-123456789abd"
LATER_HEAD = "12345678-1234-4234-8234-123456789abf"
INTERRUPT = "a" * 32
MARKER = json.dumps({"ceo_agent_attempt_id": ATTEMPT})
TERMINAL = json.dumps({"status": "waiting_for_input"})


# Minimal synthetic ORM and LangGraph tables for exercising checkpoint validation.
SCHEMA = """
CREATE TABLE threads_meta (
    thread_id TEXT PRIMARY KEY, status TEXT NOT NULL, metadata_json JSON NOT NULL
);
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, status TEXT NOT NULL,
    operation_kind TEXT NOT NULL DEFAULT 'run', metadata_json JSON NOT NULL
);
CREATE TABLE run_events (
    id INTEGER PRIMARY KEY, thread_id TEXT NOT NULL, run_id TEXT NOT NULL,
    event_type TEXT NOT NULL, category TEXT NOT NULL, content TEXT,
    content_sha256 TEXT, event_metadata JSON, seq INTEGER NOT NULL, UNIQUE(thread_id, seq)
);
CREATE TABLE run_event_thread_seq (thread_id TEXT PRIMARY KEY, seq INTEGER NOT NULL);
CREATE TABLE checkpoints (
    thread_id TEXT NOT NULL, checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL, parent_checkpoint_id TEXT, type TEXT,
    checkpoint BLOB, metadata BLOB, PRIMARY KEY(thread_id, checkpoint_ns, checkpoint_id)
);
CREATE TABLE writes (
    thread_id TEXT NOT NULL, checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL, task_id TEXT NOT NULL, task_path TEXT NOT NULL DEFAULT '',
    idx INTEGER NOT NULL, channel TEXT NOT NULL, type TEXT, value BLOB,
    PRIMARY KEY(thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
);
CREATE TABLE store (
    prefix TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY(prefix, key)
);
"""


def _text(value):
    encoded = value.encode("ascii")
    prefix = bytes((0xa0 + len(encoded),)) if len(encoded) < 32 else bytes((0xd9, len(encoded)))
    return prefix + encoded


def _interrupt_wire(identifier, *, value=None):
    if value is None:
        value = b"\x81" + _text("kind") + _text("synthetic_scope")
    # JsonPlusSerializer wraps the dataclass in MessagePack extension 2.
    fields = (b"\x83" + _text("value") + value + _text("id") + _text(identifier)
              + _text("response_schema") + b"\xc0")
    ext = b"\x93" + _text("langgraph.types") + _text("Interrupt") + fields
    return b"\x91\xc7" + bytes((len(ext), 2)) + ext


@pytest.fixture
def expected():
    return CheckpointIdentity(ATTEMPT, PARENT, HEAD, INTERRUPT, 2)


@pytest.fixture
def schema_baseline(tmp_path, monkeypatch):
    with closing(sqlite3.connect(":memory:")) as clean:
        clean.row_factory = sqlite3.Row
        clean.executescript(SCHEMA)
        objects = [dict(row) for row in clean.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
        )]
    baseline = tmp_path / "checkpoint-schema.json"
    baseline.write_text(json.dumps({
        "schema_version": "deerflow-checkpoint-schema/v1",
        "objects": objects,
        "startup_rows": {row["name"]: [] for row in objects if row["type"] == "table"},
    }), encoding="utf-8")
    monkeypatch.setattr(checkpoint, "SCHEMA_BASELINE_PATH", baseline, raising=False)
    return baseline


@pytest.fixture
def live_database(tmp_path, schema_baseline):
    source = tmp_path / "deerflow.db"
    with closing(sqlite3.connect(source)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executescript(SCHEMA)
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("INSERT INTO threads_meta VALUES (?, 'interrupted', ?)", (ATTEMPT, MARKER))
        writer.execute(
            "INSERT INTO runs VALUES (?, ?, 'waiting_for_input', 'run', ?)", (PARENT, ATTEMPT, MARKER),
        )
        writer.executemany(
            "INSERT INTO run_events(thread_id, run_id, event_type, category, content, event_metadata, seq)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (ATTEMPT, PARENT, "run.start", "inputs", "{}", "{}", 1),
                (ATTEMPT, PARENT, "run.terminal", "trace", TERMINAL,
                 '{"protocol_version":1,"recovered":false}', 2),
            ],
        )
        writer.execute("INSERT INTO run_event_thread_seq VALUES (?, 2)", (ATTEMPT,))
        writer.execute("INSERT INTO checkpoints VALUES (?, '', ?, NULL, 'msgpack', ?, ?)",
                       (ATTEMPT, HEAD, b"\x80", b"{}"))
        writer.execute("INSERT INTO writes VALUES (?, '', ?, 'fixture-task', '', -3, '__interrupt__', 'msgpack', ?)",
                       (ATTEMPT, HEAD, _interrupt_wire(INTERRUPT)))
        writer.commit()
        yield source, writer


def test_snapshots_committed_wal_and_restores_single_database(live_database, expected, tmp_path):
    source, _ = live_database
    assert Path(str(source) + "-wal").stat().st_size > 0
    without_wal = tmp_path / "base-only.db"
    shutil.copyfile(source, without_wal)
    with closing(sqlite3.connect(without_wal)) as base:
        assert base.execute("SELECT count(*) FROM runs").fetchone() == (0,)

    snapshot = tmp_path / "snapshot.db"
    assert create_snapshot(expected, snapshot, source=source) == snapshot
    assert 0 < snapshot.stat().st_size <= 4 * 1024 * 1024
    assert not list(tmp_path.glob("snapshot.db-*"))
    restored = tmp_path / "fresh"
    restored.mkdir()
    restored_db = restored / "deerflow.db"
    assert restore_snapshot(expected, snapshot, destination=restored_db) == restored_db
    assert list(restored.iterdir()) == [restored_db]
    with closing(sqlite3.connect(restored_db)) as result:
        assert result.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert result.execute("SELECT status FROM runs WHERE run_id=?", (PARENT,)).fetchone() == ("waiting_for_input",)
        assert result.execute("SELECT seq FROM run_event_thread_seq").fetchone() == (2,)
        assert result.execute("SELECT value FROM writes").fetchone() == (_interrupt_wire(INTERRUPT),)


@pytest.mark.parametrize("operation", ["create", "restore"])
def test_checkpoint_operation_enforces_cumulative_deadline(live_database, expected, tmp_path, monkeypatch, operation):
    source, _ = live_database
    snapshot = tmp_path / "snapshot.db"
    destination = snapshot
    if operation == "restore":
        create_snapshot(expected, snapshot, source=source)
        directory = tmp_path / "fresh"
        directory.mkdir()
        destination = directory / "deerflow.db"

    elapsed = 0
    read_baseline = checkpoint._read_schema_baseline
    verify_sealed = checkpoint._verify_sealed

    def timed_read_baseline(*args, **kwargs):
        nonlocal elapsed
        baseline = read_baseline(*args, **kwargs)
        elapsed += 3
        return baseline

    def timed_verify_sealed(*args, **kwargs):
        nonlocal elapsed
        verify_sealed(*args, **kwargs)
        elapsed += 3

    monkeypatch.setattr(checkpoint, "monotonic", lambda: elapsed)
    monkeypatch.setattr(checkpoint, "_read_schema_baseline", timed_read_baseline)
    monkeypatch.setattr(checkpoint, "_verify_sealed", timed_verify_sealed)

    with pytest.raises(CheckpointError, match="time limit"):
        if operation == "create":
            create_snapshot(expected, destination, source=source)
        else:
            restore_snapshot(expected, snapshot, destination=destination)

    assert elapsed == 6
    assert not destination.exists()
    assert not list(destination.parent.glob(".checkpoint-*"))


@pytest.mark.parametrize(("suffix", "contents"), [("-wal", b""), ("-shm", b"keep"), ("-journal", b"keep")])
def test_create_rejects_destination_sidecar_without_replacing_it(live_database, expected, tmp_path, suffix, contents):
    source, _ = live_database
    snapshot = tmp_path / "snapshot.db"
    sidecar = snapshot.with_name(snapshot.name + suffix)
    sidecar.write_bytes(contents)

    with pytest.raises(CheckpointError, match="sidecar"):
        create_snapshot(expected, snapshot, source=source)

    assert not snapshot.exists()
    assert sidecar.read_bytes() == contents


@pytest.mark.parametrize("statement", [
    pytest.param("CREATE TABLE extra (id INTEGER)", id="extra-table"),
    pytest.param("CREATE VIEW extra AS SELECT 1", id="extra-view"),
    pytest.param("CREATE TRIGGER extra AFTER INSERT ON store BEGIN SELECT 1; END", id="extra-trigger"),
    pytest.param("DROP TABLE store", id="missing-table"),
    pytest.param("ALTER TABLE store ADD COLUMN extra TEXT", id="rewritten-table"),
    pytest.param("INSERT INTO store VALUES ('test', 'key', 'value')", id="unexpected-row"),
])
def test_create_rejects_checkpoint_schema_drift(live_database, expected, tmp_path, statement):
    source, writer = live_database
    writer.execute(statement)
    writer.commit()
    snapshot = tmp_path / "snapshot.db"

    with pytest.raises(CheckpointError, match="schema|baseline|startup"):
        create_snapshot(expected, snapshot, source=source)

    assert not snapshot.exists()


@pytest.mark.parametrize("schema_version", [
    pytest.param(None, id="malformed-json"),
    pytest.param("deerflow-checkpoint-schema/v999", id="unknown-version"),
])
def test_create_rejects_invalid_checkpoint_schema_baseline(live_database, schema_baseline, expected, tmp_path, schema_version):
    source, _ = live_database
    contents = "{"
    if schema_version is not None:
        baseline = json.loads(schema_baseline.read_text(encoding="utf-8"))
        baseline["schema_version"] = schema_version
        contents = json.dumps(baseline)
    schema_baseline.write_text(contents, encoding="utf-8")
    snapshot = tmp_path / "snapshot.db"

    with pytest.raises(CheckpointError, match="baseline"):
        create_snapshot(expected, snapshot, source=source)

    assert not snapshot.exists()


@pytest.mark.parametrize("status", ["pending", "running", "success"])
def test_parent_must_be_waiting(live_database, expected, tmp_path, status):
    source, writer = live_database
    writer.execute("UPDATE runs SET status = ?", (status,))
    writer.commit()
    with pytest.raises(CheckpointError):
        create_snapshot(expected, tmp_path / "snapshot.db", source=source)


@pytest.mark.parametrize("statement, arguments", [
    ("INSERT INTO threads_meta VALUES (?, 'idle', '{}')", (FOREIGN,)),
    ("INSERT INTO runs VALUES (?, ?, 'pending', 'run', ?)", (FOREIGN, ATTEMPT, MARKER)),
    ("INSERT INTO runs VALUES (?, ?, 'waiting_for_input', 'run', ?)", (FOREIGN, ATTEMPT, MARKER)),
    ("INSERT INTO writes VALUES (?, '', ?, 'foreign', '', -3, '__interrupt__', 'msgpack', x'c0')", (FOREIGN, HEAD)),
    ("INSERT INTO run_event_thread_seq VALUES (?, 2)", (FOREIGN,)),
    ("UPDATE threads_meta SET metadata_json = '{}'", ()),
    ("UPDATE runs SET metadata_json = '{}'", ()),
    ("UPDATE run_event_thread_seq SET seq = 3", ()),
    ("UPDATE run_events SET run_id = ? WHERE seq = 2", (FOREIGN,)),
    ("UPDATE run_events SET content = '{\"status\":\"success\"}' WHERE seq = 2", ()),
    ("INSERT INTO checkpoints VALUES (?, '', ?, ?, 'msgpack', x'80', x'7b7d')", (ATTEMPT, LATER_HEAD, HEAD)),
    ("INSERT INTO writes VALUES (?, '', ?, 'fixture-task', '', -4, '__resume__', 'msgpack', x'90')", (ATTEMPT, HEAD)),
])
def test_rejects_foreign_active_or_inconsistent_boundary(live_database, expected, tmp_path, statement, arguments):
    source, writer = live_database
    writer.execute(statement, arguments)
    writer.commit()
    snapshot = tmp_path / "snapshot.db"
    with pytest.raises(CheckpointError):
        create_snapshot(expected, snapshot, source=source)
    assert not snapshot.exists()


def test_rejects_interrupt_id_in_value_when_actual_id_differs(live_database, expected, tmp_path):
    source, writer = live_database
    misleading_value = b"\x82" + _text("kind") + _text("synthetic_scope") + _text("id") + _text(INTERRUPT)
    writer.execute("UPDATE writes SET value = ?", (_interrupt_wire("b" * 32, value=misleading_value),))
    writer.commit()
    with pytest.raises(CheckpointError, match="interrupt"):
        create_snapshot(expected, tmp_path / "snapshot.db", source=source)


def test_rejects_multiple_interrupt_writes(live_database, expected, tmp_path):
    source, writer = live_database
    writer.execute("INSERT INTO writes VALUES (?, '', ?, 'second-task', '', -3, '__interrupt__', 'msgpack', ?)",
                   (ATTEMPT, HEAD, _interrupt_wire(INTERRUPT)))
    writer.commit()
    with pytest.raises(CheckpointError, match="interrupt"):
        create_snapshot(expected, tmp_path / "snapshot.db", source=source)


def test_rejects_committed_journal_change_during_backup(live_database, expected, tmp_path, monkeypatch):
    source, writer = live_database
    backup = checkpoint._backup

    def concurrent_backup(*args, **kwargs):
        backup(*args, **kwargs)
        writer.execute("UPDATE run_event_thread_seq SET seq = 3")
        writer.commit()

    monkeypatch.setattr(checkpoint, "_backup", concurrent_backup)
    destination = tmp_path / "snapshot.db"
    with pytest.raises(CheckpointError, match="changed"):
        create_snapshot(expected, destination, source=source)
    assert not destination.exists()


def test_restore_rechecks_authoritative_identity(live_database, expected, tmp_path):
    source, _ = live_database
    snapshot = create_snapshot(expected, tmp_path / "snapshot.db", source=source)
    directory = tmp_path / "fresh"
    directory.mkdir()
    different = CheckpointIdentity(ATTEMPT, PARENT, HEAD, "b" * 32, 2)
    with pytest.raises(CheckpointError, match="interrupt"):
        restore_snapshot(different, snapshot, destination=directory / "deerflow.db")
    assert list(directory.iterdir()) == []


def test_restore_rejects_checkpoint_schema_drift(live_database, expected, tmp_path):
    source, _ = live_database
    snapshot = create_snapshot(expected, tmp_path / "snapshot.db", source=source)
    with closing(sqlite3.connect(snapshot)) as database:
        database.execute("CREATE TABLE extra (id INTEGER)")
        database.commit()
    directory = tmp_path / "fresh"
    directory.mkdir()

    with pytest.raises(CheckpointError, match="schema|baseline"):
        restore_snapshot(expected, snapshot, destination=directory / "deerflow.db")

    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("existing_name", ["deerflow.db", "deerflow.db-wal", "unrelated"])
def test_restore_rejects_nonempty_destination_without_replacing_files(
    live_database, expected, tmp_path, existing_name,
):
    source, _ = live_database
    snapshot = create_snapshot(expected, tmp_path / "snapshot.db", source=source)
    directory = tmp_path / "fresh"
    directory.mkdir()
    existing = directory / existing_name
    existing.write_bytes(b"keep")
    with pytest.raises(CheckpointError, match="destination"):
        restore_snapshot(expected, snapshot, destination=directory / "deerflow.db")
    assert list(directory.iterdir()) == [existing]
    assert existing.read_bytes() == b"keep"


def test_restore_rejects_snapshot_with_sidecar(live_database, expected, tmp_path):
    source, _ = live_database
    snapshot = create_snapshot(expected, tmp_path / "snapshot.db", source=source)
    Path(str(snapshot) + "-wal").write_bytes(b"unexpected")
    directory = tmp_path / "fresh"
    directory.mkdir()
    with pytest.raises(CheckpointError, match="sidecar"):
        restore_snapshot(expected, snapshot, destination=directory / "deerflow.db")


def test_restore_rejects_file_identity_change_between_stat_and_open(live_database, expected, tmp_path, monkeypatch):
    source, _ = live_database
    snapshot = create_snapshot(expected, tmp_path / "snapshot.db", source=source)
    listed_file = tmp_path / "listed.db"
    shutil.copy2(snapshot, listed_file)
    listed_info = listed_file.lstat()
    assert listed_info.st_ino != snapshot.lstat().st_ino
    directory = tmp_path / "fresh"
    directory.mkdir()
    lstat = Path.lstat

    def lstat_before_open(path):
        return listed_info if path == snapshot else lstat(path)

    monkeypatch.setattr(Path, "lstat", lstat_before_open)

    with pytest.raises(CheckpointError, match="changed"):
        restore_snapshot(expected, snapshot, destination=directory / "deerflow.db")

    assert list(directory.iterdir()) == []


@pytest.mark.parametrize("kind", ["symlink", "directory", "oversized"])
def test_source_must_be_bounded_and_regular(live_database, expected, tmp_path, monkeypatch, kind):
    source, _ = live_database
    if kind == "symlink":
        original = Path.lstat

        def lstat(path):
            return SimpleNamespace(st_mode=stat.S_IFLNK, st_size=1) if path == source else original(path)

        monkeypatch.setattr(Path, "lstat", lstat)
    elif kind == "directory":
        source = tmp_path
    else:
        source = tmp_path / "too-large.db"
        with source.open("xb") as output:
            output.truncate(4 * 1024 * 1024 + 1)
    with pytest.raises(CheckpointError):
        create_snapshot(expected, tmp_path / "snapshot.db", source=source)


def test_restore_rejects_corrupt_sqlite(live_database, expected, tmp_path):
    source, _ = live_database
    snapshot = create_snapshot(expected, tmp_path / "snapshot.db", source=source)
    with snapshot.open("r+b") as output:
        output.truncate(snapshot.stat().st_size - 1024)
    directory = tmp_path / "fresh"
    directory.mkdir()
    with pytest.raises(CheckpointError):
        restore_snapshot(expected, snapshot, destination=directory / "deerflow.db")
    assert not list(directory.iterdir())
