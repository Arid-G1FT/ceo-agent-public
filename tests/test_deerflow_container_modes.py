"""Baked Gateway modes and a positive ASGI shutdown proof."""
import asyncio
import io
import json
from pathlib import Path

import pytest
from uuid import uuid4

from scripts import deerflow_container_entry as entry
from tests.test_deerflow_container_entry import binding


@pytest.mark.parametrize("mode,model", [("text-broker", "deepseek-v4-pro"),
                                        ("checkpoint-sales-fixture", "offline-checkpoint-sales")])
def test_each_mode_has_an_explicit_baked_config(mode, model, tmp_path):
    config = entry.gateway_config(tmp_path, mode=mode)
    assert config["models"][0]["name"] == model and config["models"][0]["model"] == model
    tools = [] if mode == "text-broker" else ["write_approved_file", "read_scope_marker"]
    assert [tool["name"] for tool in config["tools"]] == tools
    allowed = [] if mode == "text-broker" else ["write_approved_file", "present_files", "read_scope_marker"]
    for role in config["authorization"]["provider"]["config"]["roles"].values():
        assert role["tools"]["allow"] == allowed
        assert role["sandbox"]["allow"] is False
    assert config["title"]["enabled"] is False and config["memory"]["enabled"] is False
    assert entry.config_path(mode) == Path("/opt/ceo/deerflow-config-" + mode + ".json")


@pytest.mark.parametrize("mode", ["text-broker", "checkpoint-sales-fixture"])
def test_bootstrap_can_only_select_the_baked_mode(tmp_path, binding, mode):
    selected = {**binding, "mode": mode}
    if mode == "text-broker":
        selected["files"] = {}
    entry.install(io.BytesIO(json.dumps(selected).encode()), tmp_path)
    assert entry._read_bootstrap(tmp_path) == selected


def test_text_broker_never_inherits_file_tools(tmp_path, binding):
    selected = {**binding, "mode": "text-broker"}
    with pytest.raises(ValueError):
        entry.install(io.BytesIO(json.dumps(selected).encode()), tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["other", "../override", "/work/config.json"])
def test_unbaked_config_selection_is_rejected(mode):
    with pytest.raises(ValueError):
        entry.gateway_config(mode=mode)


@pytest.mark.parametrize("reply,complete", [("lifespan.shutdown.complete", True),
                                           ("lifespan.shutdown.failed", False)])
def test_only_confirmed_shutdown_is_a_sealing_proof(reply, complete):
    sent = []

    async def upstream(scope, receive, send):
        assert await receive() == {"type": "lifespan.shutdown"}
        await send({"type": reply})

    async def receive():
        return {"type": "lifespan.shutdown"}

    async def send(message):
        sent.append(message)

    proof = entry.ShutdownProof(upstream)
    assert proof.shutdown_complete is False
    asyncio.run(proof({"type": "lifespan"}, receive, send))
    assert proof.shutdown_complete is complete and sent == [{"type": reply}]


def test_unsolicited_shutdown_completion_is_not_proof():
    async def upstream(scope, receive, send):
        await send({"type": "lifespan.shutdown.complete"})

    async def receive():
        raise AssertionError("not requested")

    async def send(message):
        pass

    proof = entry.ShutdownProof(upstream)
    asyncio.run(proof({"type": "lifespan"}, receive, send))
    assert proof.shutdown_complete is False


def test_entry_mailbox_requires_explicit_text_mode_and_exact_request(tmp_path, binding):
    from adapters.executors.deerflow import container_broker as mailbox

    selected = {**binding, "mode": "text-broker", "files": {}}
    entry.install(io.BytesIO(json.dumps(selected).encode()), tmp_path)
    assert entry.provider_mailbox("provider-pull", io.BytesIO(), tmp_path) == {"request": None}
    request = mailbox.make_request(str(uuid4()), selected["prompt_sha256"])
    mailbox.publish_request(tmp_path, request, prompt_sha256=selected["prompt_sha256"])
    assert entry.provider_mailbox("provider-pull", io.BytesIO(), tmp_path) == {"request": request}
    response = mailbox.make_response(request, b"{}")
    for _ in range(2):
        assert entry.provider_mailbox("provider-push", io.BytesIO(json.dumps(response).encode()), tmp_path) == {
            "accepted": request["request_id"]}
    assert mailbox.read_response(tmp_path, request, prompt_sha256=selected["prompt_sha256"]) == b"{}"


def test_entry_mailbox_is_unavailable_to_fixture_mode(tmp_path, binding):
    entry.install(io.BytesIO(json.dumps(binding).encode()), tmp_path)
    with pytest.raises(ValueError):
        entry.provider_mailbox("provider-pull", io.BytesIO(), tmp_path)


def test_native_validation_precedes_ready_and_shutdown():
    events = []

    async def upstream(scope, receive, send):
        await send({"type": "lifespan.startup.complete"})
        assert await receive() == {"type": "lifespan.shutdown"}
        await send({"type": "lifespan.shutdown.complete"})

    async def startup():
        events.append("native-restored")

    async def shutdown():
        events.append("native-pause")

    async def receive():
        return {"type": "lifespan.shutdown"}

    async def send(message):
        events.append(message["type"])

    proof = entry.ShutdownProof(upstream, on_startup=startup, on_shutdown=shutdown)
    asyncio.run(proof({"type": "lifespan"}, receive, send))
    assert events == ["native-restored", "lifespan.startup.complete", "native-pause", "lifespan.shutdown.complete"]
    assert proof.shutdown_complete is True


def test_native_restore_failure_prevents_gateway_ready():
    async def upstream(scope, receive, send):
        await send({"type": "lifespan.startup.complete"})

    async def fail():
        raise ValueError("Invalid restored native blob")

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(message):
        pytest.fail("an invalid restored Gateway must not become ready")

    proof = entry.ShutdownProof(upstream, on_startup=fail)
    with pytest.raises(ValueError):
        asyncio.run(proof({"type": "lifespan"}, receive, send))
    assert proof.shutdown_complete is False
