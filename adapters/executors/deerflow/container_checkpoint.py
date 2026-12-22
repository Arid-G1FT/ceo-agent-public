"""Snapshot one quiescent DeerFlow checkpoint in the fixed SQLite database."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from math import isfinite
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import NamedTemporaryFile
from time import monotonic
from uuid import UUID


DATABASE_PATH = Path("/work/db/deerflow.db")
SCHEMA_BASELINE_PATH = Path("/opt/ceo/checkpoint-schema.json")
MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024
_MAX_WAL_BYTES = 16 * 1024 * 1024
_MAX_INTERRUPT_BYTES = 4096
_MAX_SCHEMA_BYTES = 256 * 1024
_MAX_SCHEMA_OBJECTS = 256
_MAX_MIGRATION_ROWS = 32
_OPERATION_SECONDS = 5
_TIME_LIMIT = "SQLite checkpoint operation exceeded its time limit"
_INVALID_BASELINE = "Invalid SQLite checkpoint schema baseline"
_SCHEMA_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_OWNED_TABLES = {"threads_meta", "runs", "run_events", "run_event_thread_seq", "checkpoints", "writes"}
_MIGRATION_ROW_TYPES = {"alembic_version": str, "store_migrations": int}
_READ_ONLY_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


class CheckpointError(ValueError):
    """The SQLite checkpoint boundary could not be verified."""


@dataclass(frozen=True)
class CheckpointIdentity:
    attempt_id: str
    parent_run_id: str
    checkpoint_id: str
    interrupt_id: str
    journal_high_water: int

    def __post_init__(self):
        ids = (self.attempt_id, self.parent_run_id, self.checkpoint_id)
        try:
            valid_ids = all(isinstance(value, str) and str(UUID(value)) == value for value in ids)
        except ValueError:
            valid_ids = False
        if (not valid_ids or not isinstance(self.interrupt_id, str)
                or not re.fullmatch(r"[0-9a-f]{32}", self.interrupt_id)
                or type(self.journal_high_water) is not int or not 0 < self.journal_high_water < 2**63):
            raise CheckpointError("Invalid authoritative checkpoint identity")


def _require(condition, message):
    if not condition:
        raise CheckpointError(message)


def _remaining(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise CheckpointError(_TIME_LIMIT) from None
    return remaining


def _unique_json_fields(pairs):
    fields = dict(pairs)
    _require(len(fields) == len(pairs), _INVALID_BASELINE)
    return fields


def _finite_json_number(raw):
    number = float(raw)
    _require(isfinite(number), _INVALID_BASELINE)
    return number


def _read_schema_baseline():
    try:
        path = SCHEMA_BASELINE_PATH
        initial = _file(path, _MAX_SCHEMA_BYTES)
        with os.fdopen(os.open(path, _READ_ONLY_FLAGS), "rb") as source:
            info = os.fstat(source.fileno())
            _require(stat.S_ISREG(info.st_mode)
                     and (info.st_dev, info.st_ino, info.st_size) == (initial.st_dev, initial.st_ino, initial.st_size),
                     _INVALID_BASELINE)
            data = source.read(_MAX_SCHEMA_BYTES + 1)
            _require(len(data) == info.st_size, _INVALID_BASELINE)
        baseline = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_json_fields,
                              parse_float=_finite_json_number, parse_constant=_finite_json_number)
    except (OSError, ValueError, RecursionError):
        raise CheckpointError(_INVALID_BASELINE) from None

    _require(isinstance(baseline, dict) and baseline.get("schema_version") == "deerflow-checkpoint-schema/v1",
             _INVALID_BASELINE)
    raw_objects = baseline.get("objects")
    _require(isinstance(raw_objects, list) and 0 < len(raw_objects) <= _MAX_SCHEMA_OBJECTS, _INVALID_BASELINE)
    objects = []
    for item in raw_objects:
        _require(isinstance(item, dict) and set(item) == {"type", "name", "tbl_name", "sql"}, _INVALID_BASELINE)
        kind, name, table, sql = (item[key] for key in ("type", "name", "tbl_name", "sql"))
        _require(kind in ("index", "table", "trigger", "view")
                 and all(isinstance(value, str) and _SCHEMA_NAME.fullmatch(value) for value in (name, table))
                 and (kind != "table" or name == table)
                 and ((isinstance(sql, str) and sql.strip())
                      or (sql is None and kind == "index" and name.startswith("sqlite_autoindex_"))),
                 _INVALID_BASELINE)
        objects.append((kind, name, table, sql))
    keys = [(kind, name) for kind, name, _, _ in objects]
    _require(keys == sorted(set(keys)), _INVALID_BASELINE)

    startup_rows = baseline.get("startup_rows")
    tables = {name for kind, name, _, _ in objects if kind == "table"}
    _require(isinstance(startup_rows, dict) and set(startup_rows) == tables and _OWNED_TABLES <= tables,
             _INVALID_BASELINE)
    for table, rows in startup_rows.items():
        _require(isinstance(rows, list), _INVALID_BASELINE)
        if rows:
            value_type = _MIGRATION_ROW_TYPES.get(table)
            _require(value_type is not None and len(rows) <= _MAX_MIGRATION_ROWS
                     and all(isinstance(row, list) and len(row) == 1 and type(row[0]) is value_type for row in rows)
                     and len({row[0] for row in rows}) == len(rows),
                     _INVALID_BASELINE)
    return objects, startup_rows


def _validate_schema(connection, baseline):
    objects, startup_rows = baseline
    actual = connection.execute(
        "SELECT type, name, tbl_name, sql FROM main.sqlite_schema ORDER BY type, name LIMIT ?",
        (_MAX_SCHEMA_OBJECTS + 1,),
    ).fetchall()
    _require(actual == objects, "SQLite checkpoint schema does not match its baseline")
    _quick_check(connection)

    for table, rows in startup_rows.items():
        if table in _OWNED_TABLES or table == "run_change_clock":
            continue
        # Names are checked in the baseline and exactly matched against the catalog above.
        if rows:
            actual = connection.execute(f'SELECT * FROM main."{table}" ORDER BY 1 LIMIT ?', (len(rows) + 1,)).fetchall()
            _require(actual == sorted(tuple(row) for row in rows), "SQLite checkpoint startup rows differ from its baseline")
        else:
            _require(connection.execute(f'SELECT 1 FROM main."{table}" LIMIT 1').fetchone() is None,
                     "SQLite checkpoint startup rows exceed the baseline outside its owned tables")

    if "run_change_clock" in startup_rows:
        clock = connection.execute("SELECT id, value FROM run_change_clock LIMIT 2").fetchall()
        _require(len(clock) == 1 and type(clock[0][0]) is int and clock[0][0] == 1
                 and type(clock[0][1]) is int and clock[0][1] > 0,
                 "SQLite checkpoint Run change clock is invalid")
        invalid = connection.execute(
            "SELECT 1 FROM runs WHERE typeof(change_seq) != 'integer' OR change_seq <= 0 OR change_seq > ? LIMIT 1",
            (clock[0][1],),
        ).fetchone()
        _require(invalid is None, "SQLite checkpoint Run change sequence exceeds its valid clock range")


class _InterruptWire:
    """Read the pinned JsonPlus dataclass wire format without constructing objects."""

    def __init__(self, data):
        self.data = data
        self.position = 0

    def take(self, size):
        end = self.position + size
        if end > len(self.data):
            raise ValueError("truncated interrupt")
        part = self.data[self.position:end]
        self.position = end
        return part

    def expect(self, value):
        if self.take(len(value)) != value:
            raise ValueError("unexpected interrupt format")

    def text(self):
        tag = self.take(1)[0]
        if 0xa0 <= tag <= 0xbf:
            size = tag - 0xa0
        elif tag in (0xd9, 0xda, 0xdb):
            size = int.from_bytes(self.take(1 << (tag - 0xd9)), "big")
        else:
            raise ValueError("expected interrupt text")
        return self.take(size).decode("utf-8")

    def finish(self):
        if self.position != len(self.data):
            raise ValueError("trailing interrupt bytes")


def _interrupt_id(data):
    """Read a singleton LangGraph Interrupt with a plain informational payload."""
    message = "Invalid persisted checkpoint interrupt"
    _require(type(data) is bytes and 0 < len(data) <= _MAX_INTERRUPT_BYTES, message)
    try:
        wire = _InterruptWire(data)
        wire.expect(b"\x91")  # Pregel saves a singleton array of Interrupt objects.
        tag = wire.take(1)[0]
        if tag not in (0xc7, 0xc8, 0xc9):
            raise ValueError("expected interrupt extension")
        size = int.from_bytes(wire.take(1 << (tag - 0xc7)), "big")
        wire.expect(b"\x02")  # JsonPlus EXT_CONSTRUCTOR_KW_ARGS.
        body = _InterruptWire(wire.take(size))
        wire.finish()
        body.expect(b"\x93")
        if (body.text(), body.text()) != ("langgraph.types", "Interrupt"):
            raise ValueError("unexpected interrupt class")
        body.expect(b"\x83")
        fields = {}
        for _ in range(3):
            key = body.text()
            if key in fields:
                raise ValueError("duplicate interrupt field")
            if key == "id":
                fields[key] = body.text()
            elif key == "value":
                count = body.take(1)[0] - 0x80
                if not 0 < count <= 8:
                    raise ValueError("expected a bounded informational interrupt map")
                payload = {body.text(): body.text() for _ in range(count)}
                if len(payload) != count or payload.get("kind") not in ("synthetic_scope", "clarification", "ceo_input"):
                    raise ValueError("unexpected interrupt value")
                fields[key] = payload
            elif key == "response_schema":
                body.expect(b"\xc0")
                fields[key] = None
            else:
                raise ValueError("unexpected interrupt field")
        body.finish()
    except (ValueError, UnicodeError):
        raise CheckpointError(message) from None
    _require(set(fields) == {"id", "value", "response_schema"}, message)
    return fields["id"]


def _decoded_object(raw):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _validate(connection, expected, baseline):
    _validate_schema(connection, baseline)
    attempt = expected.attempt_id
    parent = expected.parent_run_id
    head = expected.checkpoint_id
    marker = "ceo_agent_attempt_id"

    threads = connection.execute("SELECT thread_id, status, metadata_json FROM threads_meta").fetchall()
    _require(len(threads) == 1 and threads[0][:2] == (attempt, "interrupted")
             and (_decoded_object(threads[0][2]) or {}).get(marker) == attempt,
             "SQLite thread is foreign or has not reached a quiescent pause")

    runs = connection.execute("SELECT run_id, thread_id, status, operation_kind, metadata_json FROM runs")
    waiting = []
    for run_id, thread_id, status, kind, metadata in runs:
        _require(thread_id == attempt and kind == "run" and (_decoded_object(metadata) or {}).get(marker) == attempt,
                 "SQLite Run owner does not match the checkpoint Attempt")
        if status == "waiting_for_input":
            waiting.append(run_id)
        else:
            _require(status in {"success", "error", "timeout", "interrupted"},
                     "SQLite contains an active or unknown Run")
    _require(waiting == [parent], "SQLite does not contain the exact waiting parent Run")

    watermark = connection.execute("SELECT thread_id, seq FROM run_event_thread_seq").fetchall()
    high = connection.execute("SELECT MAX(seq) FROM run_events").fetchone()[0]
    _require(watermark == [(attempt, expected.journal_high_water)] and high == expected.journal_high_water,
             "SQLite journal high-water does not match the expected pause")
    unknown = connection.execute(
        "SELECT 1 FROM run_events AS event LEFT JOIN runs AS run ON event.run_id = run.run_id "
        "WHERE event.thread_id IS NOT ? OR run.run_id IS NULL OR typeof(event.seq) != 'integer' OR event.seq <= 0 LIMIT 1",
        (attempt,),
    ).fetchone()
    _require(unknown is None, "SQLite journal contains a foreign event")
    terminal = connection.execute(
        "SELECT category, content, event_metadata FROM run_events WHERE run_id = ? AND event_type = 'run.terminal'",
        (parent,),
    ).fetchall()
    terminal_meta = _decoded_object(terminal[0][2]) if len(terminal) == 1 else None
    _require(len(terminal) == 1 and terminal[0][0] == "trace"
             and _decoded_object(terminal[0][1]) == {"status": "waiting_for_input"}
             and terminal_meta is not None and type(terminal_meta.get("protocol_version")) is int
             and terminal_meta["protocol_version"] == 1 and type(terminal_meta.get("recovered")) is bool,
             "SQLite lacks the waiting Run terminal journal receipt")

    foreign = connection.execute(
        "SELECT 1 FROM checkpoints WHERE thread_id IS NOT ? UNION ALL "
        "SELECT 1 FROM writes WHERE thread_id IS NOT ? LIMIT 1",
        (attempt, attempt),
    ).fetchone()
    _require(foreign is None, "SQLite contains a foreign checkpoint or pending write")
    newest = connection.execute(
        "SELECT checkpoint_id, type, length(checkpoint) FROM checkpoints "
        "WHERE thread_id = ? AND checkpoint_ns = '' ORDER BY checkpoint_id DESC LIMIT 1",
        (attempt,),
    ).fetchone()
    _require(newest is not None and newest[:2] == (head, "msgpack")
             and newest[2] is not None and newest[2] > 0,
             "SQLite checkpoint head does not match the expected pause")
    boundary_writes = connection.execute(
        "SELECT channel, idx, type, value FROM writes WHERE thread_id = ? AND checkpoint_ns = '' "
        "AND checkpoint_id = ? AND channel IN ('__interrupt__', '__resume__', '__error__')",
        (attempt, head),
    ).fetchall()
    _require(len(boundary_writes) == 1 and boundary_writes[0][:3] == ("__interrupt__", -3, "msgpack")
             and _interrupt_id(boundary_writes[0][3]) == expected.interrupt_id,
             "SQLite interrupt or resume writes do not match the expected pause")


def _path(value):
    path = Path(value).absolute()
    _require(path.parent.resolve(strict=True) == path.parent and path.parent.is_dir(),
             "Checkpoint path must have an existing non-symlink parent")
    return path


def _file(path, limit):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit,
             "Checkpoint source must be a bounded regular file")
    return info


def _sidecars(path, *, allow_wal):
    for suffix, limit in (("-wal", _MAX_WAL_BYTES), ("-shm", 1024 * 1024), ("-journal", 0)):
        sidecar = path.with_name(path.name + suffix)
        try:
            info = sidecar.lstat()
        except FileNotFoundError:
            continue
        _require(allow_wal and limit and stat.S_ISREG(info.st_mode) and info.st_size <= limit,
                 "Unexpected or unsafe SQLite checkpoint sidecar")


@contextmanager
def _stage(destination):
    with NamedTemporaryFile(dir=destination.parent, prefix=".checkpoint-", delete=False) as temp:
        path = Path(temp.name)
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def _open_readonly(path, deadline):
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=min(0.25, _remaining(deadline)))
    try:
        connection.set_progress_handler(lambda: monotonic() >= deadline, 1000)
        _remaining(deadline)
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA query_only=ON")
        _remaining(deadline)
        return connection
    except BaseException:
        connection.close()
        raise


def _quick_check(connection):
    _require(connection.execute("PRAGMA quick_check(1)").fetchall() == [("ok",)],
             "SQLite checkpoint quick_check failed")


def _page_size(connection, *, sealed_bytes=None):
    size = connection.execute("PRAGMA page_size").fetchone()[0]
    count = connection.execute("PRAGMA page_count").fetchone()[0]
    _require(0 < size * count <= MAX_SNAPSHOT_BYTES, "SQLite checkpoint exceeds the snapshot byte limit")
    if sealed_bytes is not None:
        _require(sealed_bytes == size * count, "SQLite checkpoint file length does not match its page count")
    return size


def _backup(source, destination, deadline):
    _remaining(deadline)
    size = _page_size(source)

    def progress(_status, _remaining_pages, count):
        _remaining(deadline)
        _require(count * size <= MAX_SNAPSHOT_BYTES, "SQLite checkpoint backup exceeded its size limit")

    with closing(sqlite3.connect(destination, timeout=min(0.25, _remaining(deadline)))) as output:
        output.set_progress_handler(lambda: monotonic() >= deadline, 1000)
        source.backup(output, pages=32, progress=progress, sleep=min(0.025, _remaining(deadline)))
        _remaining(deadline)
        _require(output.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",),
                 "SQLite checkpoint backup retained WAL mode")
        _remaining(deadline)


def _verify_sealed(path, expected, baseline, deadline):
    _remaining(deadline)
    size = _file(path, MAX_SNAPSHOT_BYTES).st_size
    _sidecars(path, allow_wal=False)
    with closing(_open_readonly(path, deadline)) as database:
        _require(database.execute("PRAGMA journal_mode").fetchone() == ("delete",),
                 "SQLite checkpoint is not a standalone rollback-mode database")
        _page_size(database, sealed_bytes=size)
        _remaining(deadline)
        _validate(database, expected, baseline)
    _remaining(deadline)


def _publish(source, destination, deadline):
    _remaining(deadline)
    with source.open("r+b") as file:
        os.fsync(file.fileno())
    _sidecars(destination, allow_wal=False)
    _remaining(deadline)
    try:
        os.link(source, destination)
    except FileExistsError:
        raise CheckpointError("SQLite checkpoint destination already exists") from None
    if monotonic() >= deadline:
        # Publication runs in a trusted directory with a single writer.
        if os.path.samestat(source.lstat(), destination.lstat()):
            destination.unlink(missing_ok=True)
        raise CheckpointError(_TIME_LIMIT)


def create_snapshot(expected: CheckpointIdentity, destination: Path, *, source: Path = DATABASE_PATH) -> Path:
    """Publish a standalone SQLite backup of the exact quiescent pause."""
    deadline = monotonic() + _OPERATION_SECONDS
    _require(isinstance(expected, CheckpointIdentity), "An authoritative checkpoint identity is required")
    try:
        source, destination = _path(source), _path(destination)
        _require(not os.path.lexists(destination), "SQLite checkpoint destination already exists")
        _sidecars(destination, allow_wal=False)
        initial = _file(source, MAX_SNAPSHOT_BYTES)
        _sidecars(source, allow_wal=True)
        _remaining(deadline)
        baseline = _read_schema_baseline()
        with closing(_open_readonly(source, deadline)) as database, _stage(destination) as staged:
            _remaining(deadline)
            version = database.execute("PRAGMA data_version").fetchone()
            database.execute("BEGIN")
            _page_size(database)
            _remaining(deadline)
            _validate(database, expected, baseline)
            _backup(database, staged, deadline)
            database.rollback()
            _verify_sealed(staged, expected, baseline, deadline)
            _remaining(deadline)
            current = _file(source, MAX_SNAPSHOT_BYTES)
            _sidecars(source, allow_wal=True)
            _require((current.st_dev, current.st_ino) == (initial.st_dev, initial.st_ino)
                     and database.execute("PRAGMA data_version").fetchone() == version,
                     "SQLite source changed during checkpoint backup")
            _publish(staged, destination, deadline)
        return destination
    except (OSError, sqlite3.Error):
        _remaining(deadline)
        raise CheckpointError("Could not create a verified SQLite checkpoint") from None


def restore_snapshot(expected: CheckpointIdentity, snapshot: Path, *, destination: Path = DATABASE_PATH) -> Path:
    """Validate the standalone snapshot and atomically populate an empty database directory."""
    deadline = monotonic() + _OPERATION_SECONDS
    _require(isinstance(expected, CheckpointIdentity), "An authoritative checkpoint identity is required")
    try:
        snapshot, destination = _path(snapshot), _path(destination)
        _require(not any(destination.parent.iterdir()), "SQLite restore destination must be empty")
        initial = _file(snapshot, MAX_SNAPSHOT_BYTES)
        _sidecars(snapshot, allow_wal=False)
        _remaining(deadline)
        baseline = _read_schema_baseline()
        _remaining(deadline)
        with _stage(destination) as staged, os.fdopen(os.open(snapshot, _READ_ONLY_FLAGS), "rb") as source:
            info = os.fstat(source.fileno())
            _require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_SNAPSHOT_BYTES,
                     "SQLite checkpoint is not a bounded regular file")
            _require((info.st_dev, info.st_ino, info.st_size) == (initial.st_dev, initial.st_ino, initial.st_size),
                     "SQLite checkpoint changed during restore")
            _remaining(deadline)
            data = source.read(MAX_SNAPSHOT_BYTES + 1)
            _require(len(data) == info.st_size, "SQLite checkpoint changed during restore")
            _remaining(deadline)
            staged.write_bytes(data)
            _verify_sealed(staged, expected, baseline, deadline)
            _remaining(deadline)
            _require(list(destination.parent.iterdir()) == [staged], "SQLite restore destination is no longer empty")
            _publish(staged, destination, deadline)
        return destination
    except (OSError, sqlite3.Error):
        _remaining(deadline)
        raise CheckpointError("Could not restore the verified SQLite checkpoint") from None
