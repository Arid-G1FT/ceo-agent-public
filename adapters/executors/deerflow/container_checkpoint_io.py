"""Fixed checkpoint files in a trusted, single-writer container workspace."""

from contextlib import contextmanager
from dataclasses import asdict, fields
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from time import monotonic, sleep

from .container_checkpoint import (
    CheckpointError,
    CheckpointIdentity,
    MAX_SNAPSHOT_BYTES,
    create_snapshot,
    restore_snapshot,
)


CHUNK_BYTES = 128 * 1024
QUIESCE_REQUEST_NAME = "quiesce-request.json"
CHECKPOINT_RECEIPT_NAME = "checkpoint-receipt.json"
RESTORE_MANIFEST_NAME = "restore-manifest.json"
RESTORE_RECEIPT_NAME = "restore-receipt.json"
_SNAPSHOT_NAME = "checkpoint.db"
_INPUT_NAME = "restore-input.db"
_DATABASE = Path("db/deerflow.db")
_MAX_RECORD_BYTES = 4096
_IDENTITY_FIELDS = {field.name for field in fields(CheckpointIdentity)}
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)


def _require(condition, message):
    if not condition:
        raise CheckpointError(message)


def _directory(path):
    path = Path(path).absolute()
    try:
        _require(stat.S_ISDIR(path.lstat().st_mode) and path.resolve(strict=True) == path,
                 "Checkpoint workspace must be an existing non-symlink directory")
    except OSError:
        raise CheckpointError("Could not access checkpoint workspace directory") from None
    return path


def _exists(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        raise CheckpointError("Could not inspect checkpoint channel state") from None
    return True


@contextmanager
def _open_regular(path, limit):
    message = "Checkpoint channel file must be a bounded regular file with one link"
    try:
        deadline = monotonic() + 0.05
        while True:
            initial = path.lstat()
            _require(stat.S_ISREG(initial.st_mode) and 0 < initial.st_size <= limit, message)
            if initial.st_nlink == 1:
                break
            # A reader can briefly observe both names during exclusive publication.
            remaining = deadline - monotonic()
            _require(initial.st_nlink == 2 and remaining > 0, message)
            sleep(min(0.005, remaining))
        with os.fdopen(os.open(path, _READ_FLAGS), "rb") as source:
            opened = os.fstat(source.fileno())
            _require(stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1 and opened.st_size == initial.st_size
                     and os.path.samestat(initial, opened), message)
            yield source, opened.st_size
    except OSError:
        raise CheckpointError("Could not read checkpoint channel file") from None


def _read_bytes(path, limit):
    with _open_regular(path, limit) as (source, size):
        data = source.read(size + 1)
        _require(len(data) == size, "Checkpoint channel file length changed during read")
        return data


def _write_atomic(path, data, *, replace=False):
    staged = None
    try:
        try:
            with NamedTemporaryFile(dir=path.parent, prefix=".checkpoint-io-", delete=False) as output:
                staged = Path(output.name)
                _require(output.write(data) == len(data), "Incomplete checkpoint channel write")
                output.flush()
                os.fsync(output.fileno())
            if replace:
                os.replace(staged, path)
            else:
                os.link(staged, path)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
    except OSError:
        raise CheckpointError("Could not publish checkpoint channel file") from None


def _unique_fields(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs), "Invalid checkpoint channel record")
    return result


def _reject_constant(_):
    raise CheckpointError("Invalid checkpoint channel record")


def _read_record(path):
    raw = _read_bytes(path, _MAX_RECORD_BYTES)
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise CheckpointError("Invalid checkpoint channel record") from None


def _write_record(path, value):
    _write_atomic(path, json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def _identity(value):
    _require(type(value) is dict and set(value) == _IDENTITY_FIELDS, "Invalid checkpoint quiesce identity")
    return CheckpointIdentity(**value)


def _manifest_identity(value):
    _require(type(value) is dict and set(value) == {"identity", "sha256", "bytes"}
             and isinstance(value["sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", value["sha256"])
             and type(value["bytes"]) is int and 0 < value["bytes"] <= MAX_SNAPSHOT_BYTES,
             "Invalid checkpoint manifest or receipt")
    return _identity(value["identity"])


def _read_manifest(path):
    value = _read_record(path)
    _manifest_identity(value)
    return value


def _verified_bytes(path, manifest):
    _require(not any(_exists(path.with_name(path.name + suffix)) for suffix in ("-wal", "-shm", "-journal")),
             "Unexpected checkpoint channel SQLite sidecar")
    data = _read_bytes(path, manifest["bytes"])
    _require(len(data) == manifest["bytes"] and sha256(data).hexdigest() == manifest["sha256"],
             "Checkpoint channel file length or digest does not match its manifest")
    return data


def _require_unstarted(work):
    _require(not any(_exists(work / name) for name in ("bootstrap.json", "gateway.log", "stop")),
             "Checkpoint restore requires a workspace before Gateway bootstrap")


def _discard_unreceipted(database, receipt):
    if not _exists(receipt):
        try:
            database.unlink(missing_ok=True)
        except OSError:
            raise CheckpointError("Could not discard unreceipted checkpoint database") from None


def request_quiesce(work: Path, identity: dict) -> None:
    """Record exactly one Attempt pause identity, with identical retries allowed."""
    work = _directory(work)
    expected = _identity(identity)
    request = work / QUIESCE_REQUEST_NAME
    if _exists(request):
        _require(_identity(_read_record(request)) == expected, "Conflicting checkpoint quiesce request")
        return
    _write_record(request, asdict(expected))


def quiesce_requested(work: Path) -> bool:
    """Check that the fixed request is present and carries a valid pause identity."""
    request = _directory(work) / QUIESCE_REQUEST_NAME
    if not _exists(request):
        return False
    _identity(_read_record(request))
    return True


def requested_identity(work: Path) -> dict:
    return asdict(_identity(_read_record(_directory(work) / QUIESCE_REQUEST_NAME)))


def checkpoint_receipt(work: Path) -> dict | None:
    work = _directory(work)
    path = work / CHECKPOINT_RECEIPT_NAME
    if not _exists(path):
        return None
    receipt = _read_manifest(path)
    _require(receipt["identity"] == requested_identity(work), "Checkpoint receipt differs from its quiesce request")
    _verified_bytes(work / _SNAPSHOT_NAME, receipt)
    return receipt


def seal_quiescent(work: Path, *, shutdown_complete: bool) -> dict:
    """Seal the stopped Gateway's validated SQLite pause and record its digest."""
    _require(shutdown_complete is True, "Checkpoint sealing requires completed Gateway shutdown")
    work = _directory(work)
    expected = _identity(_read_record(work / QUIESCE_REQUEST_NAME))
    snapshot = work / _SNAPSHOT_NAME
    receipt_file = work / CHECKPOINT_RECEIPT_NAME
    if _exists(receipt_file):
        receipt = _read_manifest(receipt_file)
        _require(receipt["identity"] == asdict(expected), "Checkpoint receipt differs from its quiesce request")
        _verified_bytes(snapshot, receipt)
        return receipt

    database = work / _DATABASE
    _directory(database.parent)
    with _open_regular(database, MAX_SNAPSHOT_BYTES):
        create_snapshot(expected, snapshot, source=database)
    try:
        data = _read_bytes(snapshot, MAX_SNAPSHOT_BYTES)
        receipt = {"identity": asdict(expected), "sha256": sha256(data).hexdigest(), "bytes": len(data)}
        _write_record(receipt_file, receipt)
        return receipt
    except CheckpointError:
        _discard_unreceipted(snapshot, receipt_file)
        raise


def export_snapshot(work: Path) -> bytes:
    """Return the digest-checked bytes of the sealed standalone snapshot."""
    work = _directory(work)
    expected = _identity(_read_record(work / QUIESCE_REQUEST_NAME))
    receipt = _read_manifest(work / CHECKPOINT_RECEIPT_NAME)
    _require(receipt["identity"] == asdict(expected), "Checkpoint receipt differs from its quiesce request")
    return _verified_bytes(work / _SNAPSHOT_NAME, receipt)


def begin_restore(work: Path, manifest: dict) -> None:
    """Reserve a fixed restoration manifest before accepting bytes."""
    work = _directory(work)
    _require_unstarted(work)
    _manifest_identity(manifest)
    path = work / RESTORE_MANIFEST_NAME
    if _exists(path):
        _require(_read_manifest(path) == manifest, "Conflicting checkpoint restore manifest")
        return
    _require(not _exists(work / _INPUT_NAME) and not _exists(work / RESTORE_RECEIPT_NAME),
             "Checkpoint restore workspace has unbound state")
    _write_record(path, manifest)


def write_restore_chunk(work: Path, offset: int, data: bytes) -> None:
    """Append a complete chunk or verify an identical, already received chunk."""
    work = _directory(work)
    _require_unstarted(work)
    size = _read_manifest(work / RESTORE_MANIFEST_NAME)["bytes"]
    _require(type(offset) is int and 0 <= offset < size and offset % CHUNK_BYTES == 0
             and type(data) is bytes and len(data) == min(CHUNK_BYTES, size - offset),
             "Invalid checkpoint restore chunk offset or size")
    path = work / _INPUT_NAME
    prefix = _read_bytes(path, size) if _exists(path) else b""
    received = len(prefix)
    _require(received == size or received % CHUNK_BYTES == 0, "Invalid checkpoint restore prefix length")
    if offset < received:
        _require(prefix[offset:offset + len(data)] == data, "Conflicting checkpoint restore chunk replay")
        return
    _require(offset == received and not _exists(work / RESTORE_RECEIPT_NAME),
             "Checkpoint restore chunk is out of order or restore is complete")
    # The input is capped at 4 MiB. Atomic replacement preserves the last full prefix on failure.
    _write_atomic(path, prefix + data, replace=bool(prefix))


def restore_receipt(work: Path) -> dict | None:
    """Verify a completed restore before Gateway startup, or report its absence."""
    work = _directory(work)
    path = work / RESTORE_RECEIPT_NAME
    if not _exists(path):
        return None
    _require(not _exists(work / "gateway.log"), "Checkpoint receipt must be verified before Gateway starts")
    receipt = _read_manifest(path)
    _require(receipt == _read_manifest(work / RESTORE_MANIFEST_NAME), "Checkpoint restore receipt differs from its manifest")
    database = work / _DATABASE
    _directory(database.parent)
    _verified_bytes(database, receipt)
    return receipt


def finish_restore(work: Path) -> dict:
    """Validate payload bytes, restore natively, and then commit the receipt."""
    work = _directory(work)
    _require_unstarted(work)
    receipt = restore_receipt(work)
    if receipt is not None:
        return receipt

    manifest = _read_manifest(work / RESTORE_MANIFEST_NAME)
    incoming = work / _INPUT_NAME
    _verified_bytes(incoming, manifest)
    database = work / _DATABASE
    try:
        database.parent.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        raise CheckpointError("Could not prepare checkpoint restore database directory") from None
    _directory(database.parent)
    restore_snapshot(_identity(manifest["identity"]), incoming, destination=database)
    receipt_file = work / RESTORE_RECEIPT_NAME
    try:
        _verified_bytes(database, manifest)
        _write_record(receipt_file, manifest)
        return manifest
    except CheckpointError:
        _discard_unreceipted(database, receipt_file)
        raise
