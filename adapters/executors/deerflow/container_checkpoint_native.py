"""Verify the official decoded checkpoint only inside the restricted Gateway."""
import asyncio
from dataclasses import asdict

from .container_checkpoint import CheckpointError, CheckpointIdentity


async def verify_native_checkpoint(checkpointer, identity):
    try:
        expected = CheckpointIdentity(**identity)
        row = await asyncio.wait_for(checkpointer.aget_tuple({"configurable": {
            "thread_id": expected.attempt_id, "checkpoint_ns": "",
        }}), timeout=5)
        config = row.config["configurable"]
        if (config.get("thread_id") != expected.attempt_id or config.get("checkpoint_ns") != ""
                or config.get("checkpoint_id") != expected.checkpoint_id
                or not isinstance(row.checkpoint, dict) or row.checkpoint.get("id") != expected.checkpoint_id):
            raise ValueError
        boundary = []
        for write in row.pending_writes:
            if not isinstance(write, (list, tuple)) or len(write) != 3:
                raise ValueError
            if write[1] in ("__interrupt__", "__resume__", "__error__"):
                boundary.append(write)
        if len(boundary) != 1 or boundary[0][1] != "__interrupt__":
            raise ValueError
        interrupts = boundary[0][2]
        if (not isinstance(interrupts, (tuple, list)) or len(interrupts) != 1
                or getattr(interrupts[0], "id", None) != expected.interrupt_id):
            raise ValueError
        return {"identity": asdict(expected), "native_validated": True}
    except Exception:
        raise CheckpointError("Native checkpoint body or pending interrupt could not be verified") from None
