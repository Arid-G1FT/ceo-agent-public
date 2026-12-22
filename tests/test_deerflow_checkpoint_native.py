"""Check native-decoder receipts without loading an untrusted blob on the host."""
import asyncio
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from tests.test_deerflow_container_checkpoint import expected


@pytest.fixture
def native():
    from adapters.executors.deerflow import container_checkpoint_native
    return container_checkpoint_native


@pytest.fixture
def saver(expected):
    config = {"configurable": {"thread_id": expected.attempt_id, "checkpoint_ns": "",
                                "checkpoint_id": expected.checkpoint_id}}
    record = SimpleNamespace(config=config, checkpoint={"id": expected.checkpoint_id},
                             pending_writes=[("task", "__interrupt__", (SimpleNamespace(id=expected.interrupt_id),))])
    calls = []

    async def get_tuple(config):
        calls.append(config)
        return record

    return SimpleNamespace(aget_tuple=get_tuple, record=record, calls=calls)


def test_native_latest_root_blob_and_interrupt_are_both_verified(native, saver, expected):
    proof = asyncio.run(native.verify_native_checkpoint(saver, asdict(expected)))
    assert proof == {"identity": asdict(expected), "native_validated": True}
    assert saver.calls == [{"configurable": {"thread_id": expected.attempt_id, "checkpoint_ns": ""}}]


@pytest.mark.parametrize("wrong", ["blob_id", "row_head", "namespace", "interrupt", "consumed", "duplicate"])
def test_native_verification_rejects_self_inconsistent_pauses(native, saver, expected, wrong):
    row = saver.record
    if wrong == "blob_id":
        row.checkpoint["id"] = expected.parent_run_id
    elif wrong == "row_head":
        row.config["configurable"]["checkpoint_id"] = expected.parent_run_id
    elif wrong == "namespace":
        row.config["configurable"]["checkpoint_ns"] = "foreign"
    elif wrong == "interrupt":
        row.pending_writes[0][2][0].id = "b" * 32
    elif wrong == "consumed":
        row.pending_writes.append(("task", "__resume__", "continue"))
    else:
        row.pending_writes.append(row.pending_writes[0])
    with pytest.raises(native.CheckpointError):
        asyncio.run(native.verify_native_checkpoint(saver, asdict(expected)))
