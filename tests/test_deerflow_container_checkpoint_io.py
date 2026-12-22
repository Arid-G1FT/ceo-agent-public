from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
import sqlite3

import pytest

from adapters.executors.deerflow.container_checkpoint import CheckpointError, MAX_SNAPSHOT_BYTES
from test_deerflow_container_checkpoint import expected, live_database, schema_baseline


CHUNK_BYTES = 128 * 1024


@pytest.fixture
def channel():
    from adapters.executors.deerflow import container_checkpoint_io

    return container_checkpoint_io


@pytest.fixture
def source_work(tmp_path, live_database):
    _, writer = live_database
    work = tmp_path / "source"
    (work / "db").mkdir(parents=True)
    with closing(sqlite3.connect(work / "db" / "deerflow.db")) as database:
        writer.backup(database)
        database.execute("PRAGMA journal_mode=DELETE")
    return work


@pytest.fixture
def restore_work(tmp_path):
    work = tmp_path / "target"
    work.mkdir()
    return work


def _manifest(identity, data):
    return {"identity": asdict(identity), "sha256": sha256(data).hexdigest(), "bytes": len(data)}


def _transfer(channel, work, manifest, data):
    channel.begin_restore(work, manifest)
    for offset in range(0, len(data), CHUNK_BYTES):
        channel.write_restore_chunk(work, offset, data[offset:offset + CHUNK_BYTES])


@pytest.fixture
def sealed(channel, source_work, expected):
    channel.request_quiesce(source_work, asdict(expected))
    receipt = channel.seal_quiescent(source_work, shutdown_complete=True)
    return receipt, channel.export_snapshot(source_work)


def test_quiesce_requires_exact_identity_and_preserves_first_request(channel, source_work, expected):
    identity = asdict(expected)
    with pytest.raises(CheckpointError):
        channel.request_quiesce(source_work, {**identity, "path": "ignored.db"})

    channel.request_quiesce(source_work, identity)
    channel.request_quiesce(source_work, dict(reversed(list(identity.items()))))
    with pytest.raises(CheckpointError):
        channel.request_quiesce(source_work, {**identity, "journal_high_water": expected.journal_high_water + 1})

    receipt = channel.seal_quiescent(source_work, shutdown_complete=True)
    assert receipt["identity"] == identity


@pytest.mark.parametrize("shutdown_complete", [pytest.param(False, id="incomplete"), pytest.param(1, id="non-boolean")])
def test_cannot_seal_or_export_before_shutdown_complete(channel, source_work, expected, shutdown_complete):
    channel.request_quiesce(source_work, asdict(expected))
    with pytest.raises(CheckpointError):
        channel.seal_quiescent(source_work, shutdown_complete=shutdown_complete)
    assert not (source_work / "checkpoint.db").exists()
    with pytest.raises(CheckpointError):
        channel.export_snapshot(source_work)


def test_seal_rechecks_identity_against_changed_source(channel, source_work, expected):
    channel.request_quiesce(source_work, asdict(expected))
    with closing(sqlite3.connect(source_work / "db" / "deerflow.db")) as database:
        database.execute("UPDATE run_event_thread_seq SET seq = seq + 1")
        database.commit()

    with pytest.raises(CheckpointError):
        channel.seal_quiescent(source_work, shutdown_complete=True)
    assert not (source_work / "checkpoint.db").exists()


@pytest.mark.parametrize("change", ["digest", "size"])
def test_export_rechecks_sealed_snapshot(channel, source_work, sealed, change):
    _, data = sealed
    snapshot = source_work / "checkpoint.db"
    if change == "digest":
        snapshot.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    else:
        with snapshot.open("r+b") as file:
            file.truncate(MAX_SNAPSHOT_BYTES + 1)

    with pytest.raises(CheckpointError):
        channel.export_snapshot(source_work)


def test_restore_chunks_require_order_and_allow_only_exact_replay(channel, restore_work, expected):
    first = b"a" * CHUNK_BYTES
    last = b"end"
    manifest = _manifest(expected, first + last)
    channel.begin_restore(restore_work, manifest)
    with pytest.raises(CheckpointError):
        channel.write_restore_chunk(restore_work, CHUNK_BYTES, last)

    channel.write_restore_chunk(restore_work, 0, first)
    channel.begin_restore(restore_work, manifest)
    with pytest.raises(CheckpointError):
        channel.begin_restore(restore_work, {**manifest, "bytes": manifest["bytes"] + 1})
    channel.write_restore_chunk(restore_work, 0, first)
    with pytest.raises(CheckpointError):
        channel.write_restore_chunk(restore_work, 0, b"b" * CHUNK_BYTES)
    with pytest.raises(CheckpointError):
        channel.write_restore_chunk(restore_work, CHUNK_BYTES, last + b"!")

    staged = restore_work / "restore-input.db"
    assert staged.read_bytes() == first
    channel.write_restore_chunk(restore_work, CHUNK_BYTES, last)
    assert staged.read_bytes() == first + last


def test_partial_restore_cannot_finish_and_keeps_received_prefix(channel, restore_work, expected):
    first = b"a" * CHUNK_BYTES
    last = b"end"
    staged = restore_work / "restore-input.db"
    channel.begin_restore(restore_work, _manifest(expected, first + last))
    channel.write_restore_chunk(restore_work, 0, first)

    with pytest.raises(CheckpointError):
        channel.finish_restore(restore_work)
    assert not (restore_work / "db" / "deerflow.db").exists()
    assert staged.read_bytes() == first
    channel.write_restore_chunk(restore_work, CHUNK_BYTES, last)
    assert staged.read_bytes() == first + last


def test_finish_rejects_wrong_hash_without_creating_database(channel, restore_work, sealed):
    receipt, data = sealed
    wrong_digest = ("1" if receipt["sha256"][0] == "0" else "0") + receipt["sha256"][1:]
    _transfer(channel, restore_work, {**receipt, "sha256": wrong_digest}, data)

    with pytest.raises(CheckpointError):
        channel.finish_restore(restore_work)
    assert not (restore_work / "db" / "deerflow.db").exists()


def test_channel_restores_sealed_checkpoint(channel, restore_work, expected, sealed):
    receipt, data = sealed
    assert receipt == _manifest(expected, data)
    _transfer(channel, restore_work, receipt, data)

    assert channel.finish_restore(restore_work) == receipt
    assert channel.finish_restore(restore_work) == receipt
    database = restore_work / "db" / "deerflow.db"
    assert list(database.parent.iterdir()) == [database]
    assert database.read_bytes() == data
    with closing(sqlite3.connect(database)) as restored:
        assert restored.execute("SELECT run_id, status FROM runs").fetchall() == [
            (expected.parent_run_id, "waiting_for_input")
        ]


@pytest.mark.parametrize("state", ["bootstrap.json", "gateway.log"])
def test_cannot_begin_restore_into_started_workspace(channel, restore_work, expected, state):
    existing = restore_work / state
    existing.write_bytes(b"keep")

    with pytest.raises(CheckpointError):
        channel.begin_restore(restore_work, _manifest(expected, b"fixture"))
    assert list(restore_work.iterdir()) == [existing]
    assert existing.read_bytes() == b"keep"
