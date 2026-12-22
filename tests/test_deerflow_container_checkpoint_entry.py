import base64
from dataclasses import asdict
from hashlib import sha256
from io import BytesIO

import pytest

from scripts import deerflow_container_entry as entry
from test_deerflow_container_checkpoint import expected, live_database, schema_baseline
from test_deerflow_container_checkpoint_io import CHUNK_BYTES, channel, restore_work, sealed, source_work
from test_deerflow_container_entry import binding, stdin


@pytest.fixture
def command():
    invoke = entry.checkpoint_command

    def run(name, work, value=None):
        return invoke(name, BytesIO() if value is None else stdin(value), work=work)

    return run


@pytest.fixture
def prepare():
    return entry.prepare_workspace


@pytest.fixture
def checkpoint_binding(binding, expected):
    return {**binding, "mode": "checkpoint-sales-fixture", "attempt_id": expected.attempt_id}


def _chunk(offset, data):
    return {"offset": offset, "body_base64": base64.b64encode(data).decode("ascii")}


def _manifest(expected, data):
    return {"identity": asdict(expected), "sha256": sha256(data).hexdigest(), "bytes": len(data)}


def _send_snapshot(command, work, receipt, data):
    assert command("restore-begin", work, receipt) == {"accepted": True}
    for offset in range(0, len(data), CHUNK_BYTES):
        assert command("restore-chunk", work, _chunk(offset, data[offset:offset + CHUNK_BYTES])) == {"accepted": True}


def test_checkpoint_entry_transfers_and_prepares_a_verified_restore(
    command, prepare, channel, source_work, restore_work, checkpoint_binding, expected,
):
    entry.install(stdin(checkpoint_binding), source_work)
    identity = asdict(expected)
    assert command("checkpoint-quiesce", source_work, identity) == {"accepted": True}
    assert command("checkpoint-quiesce", source_work, identity) == {"accepted": True}
    assert command("checkpoint-status", source_work) == {"receipt": None}
    with pytest.raises(ValueError):
        command("snapshot-export", source_work)

    receipt = channel.seal_quiescent(source_work, shutdown_complete=True)
    assert command("checkpoint-status", source_work) == {"receipt": receipt}
    data = command("snapshot-export", source_work)
    assert type(data) is bytes and receipt == _manifest(expected, data)
    snapshot = source_work / "checkpoint.db"
    snapshot.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    with pytest.raises(ValueError):
        command("checkpoint-status", source_work)

    _send_snapshot(command, restore_work, receipt, data)
    assert command("restore-begin", restore_work, receipt) == {"accepted": True}
    assert command("restore-chunk", restore_work, _chunk(0, data[:CHUNK_BYTES])) == {"accepted": True}
    assert command("restore-finish", restore_work) == receipt
    assert command("restore-finish", restore_work) == receipt

    entry.install(stdin(checkpoint_binding), restore_work)
    assert prepare(checkpoint_binding, work=restore_work) == receipt
    assert all((restore_work / name).is_dir() for name in ("home", "db", "skills"))
    assert (restore_work / "db" / "deerflow.db").read_bytes() == data


@pytest.mark.parametrize("mismatch", ["attempt", "mode"])
def test_source_checkpoint_rejects_wrong_bootstrap_binding(
    command, source_work, checkpoint_binding, binding, expected, mismatch,
):
    selected = {**checkpoint_binding, "attempt_id": binding["attempt_id"]} if mismatch == "attempt" else {
        **checkpoint_binding, "mode": "text-broker", "files": {},
    }
    entry.install(stdin(selected), source_work)
    before = set(source_work.iterdir())
    with pytest.raises(ValueError):
        command("checkpoint-quiesce", source_work, asdict(expected))
    assert set(source_work.iterdir()) == before


def test_restore_chunk_rejects_unexpected_fields_offsets_and_noncanonical_base64(command, restore_work, expected):
    data = b"f"
    assert command("restore-begin", restore_work, _manifest(expected, data)) == {"accepted": True}
    valid = _chunk(0, data)
    for invalid in (
        {**valid, "path": "ignored.db"},
        {**valid, "offset": False},
        {**valid, "body_base64": "Zh=="},
    ):
        with pytest.raises(ValueError):
            command("restore-chunk", restore_work, invalid)
        assert not (restore_work / "restore-input.db").exists()

    assert command("restore-chunk", restore_work, valid) == {"accepted": True}


def test_prepare_rejects_an_incomplete_restore_before_creating_directories(
    command, prepare, restore_work, checkpoint_binding, expected,
):
    assert command("restore-begin", restore_work, _manifest(expected, b"pending")) == {"accepted": True}
    before = set(restore_work.iterdir())
    with pytest.raises(ValueError):
        prepare(checkpoint_binding, work=restore_work)
    assert set(restore_work.iterdir()) == before


@pytest.mark.parametrize("mismatch", ["attempt", "mode"])
def test_prepare_rejects_a_verified_restore_under_the_wrong_binding(
    command, prepare, restore_work, checkpoint_binding, binding, sealed, mismatch,
):
    receipt, data = sealed
    _send_snapshot(command, restore_work, receipt, data)
    assert command("restore-finish", restore_work) == receipt
    selected = {**checkpoint_binding, "attempt_id": binding["attempt_id"]} if mismatch == "attempt" else {
        **checkpoint_binding, "mode": "text-broker", "files": {},
    }
    before = set(restore_work.iterdir())
    with pytest.raises(ValueError):
        prepare(selected, work=restore_work)
    assert set(restore_work.iterdir()) == before
    assert (restore_work / "db" / "deerflow.db").read_bytes() == data


def test_prepare_rejects_an_unverified_existing_database(prepare, restore_work, checkpoint_binding):
    directory = restore_work / "db"
    directory.mkdir()
    database = directory / "deerflow.db"
    database.write_bytes(b"keep")

    with pytest.raises(ValueError):
        prepare(checkpoint_binding, work=restore_work)
    assert set(restore_work.iterdir()) == {directory}
    assert database.read_bytes() == b"keep"


def test_report_restore_requires_bound_artifacts_and_global_prefix(command, prepare, restore_work, checkpoint_binding, sealed):
    from adapters.executors.deerflow.container_broker import _report_start
    from adapters.executors.deerflow.output_writer import thread_outputs

    receipt, data = sealed
    boot = {**checkpoint_binding, "mode": "report-broker"}
    prefix = {"parent_run_id": receipt["identity"]["parent_run_id"], "prompt_sha256": boot["prompt_sha256"],
              "slots": 1, "previous_delivery_sha256": "d"*64, "summary": False, "source_seal_sha256": "e"*64}
    content = "# Synthetic report"
    stage = {"instance_id": boot["instance_id"], "snapshot_sha256": receipt["sha256"], "prefix": prefix,
             "outputs": {"brief.md": {"sha256": sha256(content.encode()).hexdigest(), "content": content}}}
    _send_snapshot(command, restore_work, receipt, data)
    assert command("restore-finish", restore_work) == receipt
    with pytest.raises(ValueError):
        prepare(boot, work=restore_work)
    for bad in ({**stage, "snapshot_sha256": "3"*64},
                {**stage, "outputs": {"unapproved.md": next(iter(stage["outputs"].values()))}},
                {**stage, "outputs": {"brief.md": {**stage["outputs"]["brief.md"], "content": "changed"}}}):
        with pytest.raises(ValueError):
            command("restore-report", restore_work, bad)
    assert command("restore-report", restore_work, stage) == {"accepted": True}
    assert command("restore-report", restore_work, stage) == {"accepted": True}
    with pytest.raises(ValueError):
        prepare(checkpoint_binding, work=restore_work)
    entry.install(stdin(boot), restore_work)
    assert prepare(boot, work=restore_work) == receipt
    output = thread_outputs(restore_work / "home", boot["attempt_id"]) / "brief.md"
    assert output.read_bytes() == content.encode()
    assert _report_start(restore_work, boot["attempt_id"], boot["prompt_sha256"]) == (2, "d"*64, False)
    with pytest.raises(ValueError):
        command("restore-report", restore_work, stage)
