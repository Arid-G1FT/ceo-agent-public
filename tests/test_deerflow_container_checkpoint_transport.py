import base64
from dataclasses import asdict
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from adapters.executors.deerflow.container_runtime import CommandResult, ContainerRuntime, ContainerRuntimeError
from packages.contracts.deerflow_context import canonical, digest
from test_deerflow_container_checkpoint import expected
from test_deerflow_container_entry import binding


CONTAINER = "a" * 64
CHUNK_BYTES = 128 * 1024
SNAPSHOT_LIMIT = 4 * 1024 * 1024


class FakeRuntime(ContainerRuntime):
    def __init__(self, attempt, bootstrap=None):
        self.profile = SimpleNamespace(attempt_id=attempt)
        self.container_id = CONTAINER
        self.bootstrap = bootstrap
        self.outputs = {}
        self.calls = []
        self.validated = []
        self.fail_mode = None

    def _known_id(self):
        return self.container_id

    def _installed_bootstrap(self):
        return self.bootstrap

    def _exec(self, mode, payload=None, *, expected_container_id=None, retain_payload=True, validate_output=None):
        assert expected_container_id == CONTAINER
        assert retain_payload is False
        assert callable(validate_output)
        self.calls.append((mode, payload))
        if mode == self.fail_mode:
            raise ContainerRuntimeError("Docker cumulative input limit exceeded")
        output = self.outputs[mode]
        raw = output if type(output) is bytes else json.dumps(output).encode("utf-8")
        validate_output(CommandResult(0, raw, b""))
        self.validated.append(mode)
        return raw


@pytest.fixture
def transport_type():
    from adapters.executors.deerflow.container_checkpoint_transport import CheckpointTransport

    return CheckpointTransport


@pytest.fixture
def source_runtime(expected, binding):
    bootstrap = {**binding, "attempt_id": expected.attempt_id, "mode": "checkpoint-sales-fixture"}
    return FakeRuntime(expected.attempt_id, bootstrap)


def _manifest(expected, data):
    return {"identity": asdict(expected), "sha256": sha256(data).hexdigest(), "bytes": len(data)}


def _proof(runtime, manifest):
    return {
        "bootstrap_sha256": digest(canonical(runtime.bootstrap)),
        "identity": manifest["identity"],
        "snapshot_sha256": manifest["sha256"],
        "snapshot_bytes": manifest["bytes"],
        "native_validated": True,
    }


def test_source_commands_validate_fixed_outputs_and_keep_snapshot_opaque(transport_type, source_runtime, expected):
    data = b"opaque fixture bytes"
    manifest = _manifest(expected, data)
    proof = _proof(source_runtime, manifest)
    source_runtime.outputs.update({
        "checkpoint-quiesce": {"accepted": True},
        "checkpoint-status": {"receipt": None},
        "checkpoint-native-proof": {"proof": None},
        "snapshot-export": data,
    })
    transport = transport_type(source_runtime)

    transport.quiesce(asdict(expected))
    assert transport.status() is None
    assert transport.native_proof(manifest) is None
    source_runtime.outputs["checkpoint-status"] = {"receipt": manifest}
    source_runtime.outputs["checkpoint-native-proof"] = {"proof": proof}
    assert transport.status() == manifest
    assert transport.native_proof(manifest) == proof
    assert transport.export_snapshot(manifest) == data
    assert source_runtime.calls == [
        ("checkpoint-quiesce", asdict(expected)), ("checkpoint-status", None),
        ("checkpoint-native-proof", None), ("checkpoint-status", None),
        ("checkpoint-native-proof", None), ("snapshot-export", None),
    ]
    assert source_runtime.validated == [mode for mode, _ in source_runtime.calls]


@pytest.mark.parametrize("binding_error", ["short-id", "uninstalled", "mode", "foreign-id"])
def test_source_rejects_unbound_runtime_before_exec(transport_type, source_runtime, binding_error):
    if binding_error == "short-id":
        source_runtime.container_id = CONTAINER[:12]
    elif binding_error == "uninstalled":
        source_runtime.bootstrap = None
    elif binding_error == "mode":
        source_runtime.bootstrap["mode"] = "text-broker"
    else:
        source_runtime.bootstrap["container_id"] = "b" * 64

    with pytest.raises(ContainerRuntimeError):
        transport_type(source_runtime).status()
    assert not source_runtime.calls


def test_status_rejects_duplicate_fields_and_foreign_attempt(transport_type, source_runtime, expected, binding):
    transport = transport_type(source_runtime)
    source_runtime.outputs["checkpoint-status"] = b'{"receipt":null,"receipt":null}'
    with pytest.raises(ContainerRuntimeError):
        transport.status()

    manifest = _manifest(expected, b"fixture")
    manifest["identity"]["attempt_id"] = binding["attempt_id"]
    source_runtime.outputs["checkpoint-status"] = {"receipt": manifest}
    with pytest.raises(ContainerRuntimeError):
        transport.status()
    assert not source_runtime.validated


def test_native_proof_rejects_a_different_bootstrap_snapshot_or_flag(transport_type, source_runtime, expected):
    manifest = _manifest(expected, b"fixture")
    proof = _proof(source_runtime, manifest)
    transport = transport_type(source_runtime)
    for changed in ({"bootstrap_sha256": "0" * 64}, {"snapshot_bytes": manifest["bytes"] + 1},
                    {"snapshot_sha256": "0" * 64}, {"native_validated": 1}):
        source_runtime.outputs["checkpoint-native-proof"] = {"proof": {**proof, **changed}}
        with pytest.raises(ContainerRuntimeError):
            transport.native_proof(manifest)
    assert not source_runtime.validated


def test_export_rejects_digest_or_length_mismatch_in_output_validator(transport_type, source_runtime, expected):
    manifest = _manifest(expected, b"fixture")
    transport = transport_type(source_runtime)
    for changed in (b"Fixture", b"fixture!"):
        source_runtime.outputs["snapshot-export"] = changed
        with pytest.raises(ContainerRuntimeError):
            transport.export_snapshot(manifest)
    assert not source_runtime.validated


def test_restore_uses_ordered_bounded_chunks_and_validates_finish_receipt(transport_type, expected):
    data = b"x" * CHUNK_BYTES + b"tail"
    manifest = _manifest(expected, data)
    target = FakeRuntime(expected.attempt_id)
    target.outputs.update({
        "restore-begin": {"accepted": True}, "restore-chunk": {"accepted": True}, "restore-finish": manifest,
    })

    assert transport_type(target).restore(manifest, data) == manifest
    assert target.calls == [
        ("restore-begin", manifest),
        ("restore-chunk", {"offset": 0, "body_base64": base64.b64encode(data[:CHUNK_BYTES]).decode("ascii")}),
        ("restore-chunk", {"offset": CHUNK_BYTES, "body_base64": base64.b64encode(b"tail").decode("ascii")}),
        ("restore-finish", None),
    ]
    assert target.validated == [mode for mode, _ in target.calls]


@pytest.mark.parametrize("invalid", ["installed", "hash", "too-large", "foreign-attempt"])
def test_restore_validates_target_and_payload_before_first_chunk(transport_type, source_runtime, expected, binding, invalid):
    data = b"fixture"
    manifest = _manifest(expected, data)
    target = source_runtime if invalid == "installed" else FakeRuntime(expected.attempt_id)
    if invalid == "hash":
        manifest["sha256"] = "0" * 64
    elif invalid == "too-large":
        manifest["bytes"] = SNAPSHOT_LIMIT + 1
    elif invalid == "foreign-attempt":
        manifest["identity"]["attempt_id"] = binding["attempt_id"]

    with pytest.raises(ContainerRuntimeError):
        transport_type(target).restore(manifest, data)
    assert not target.calls


def test_restore_does_not_retry_or_finish_after_runtime_quota_rejection(transport_type, expected):
    data = b"fixture"
    target = FakeRuntime(expected.attempt_id)
    target.outputs["restore-begin"] = {"accepted": True}
    target.fail_mode = "restore-chunk"

    with pytest.raises(ContainerRuntimeError, match="cumulative input limit"):
        transport_type(target).restore(_manifest(expected, data), data)
    assert [mode for mode, _ in target.calls] == ["restore-begin", "restore-chunk"]
    assert target.validated == ["restore-begin"]


def test_restore_rejects_finish_receipt_for_other_bytes(transport_type, expected):
    data = b"fixture"
    manifest = _manifest(expected, data)
    target = FakeRuntime(expected.attempt_id)
    target.outputs.update({
        "restore-begin": {"accepted": True}, "restore-chunk": {"accepted": True},
        "restore-finish": {**manifest, "sha256": "0" * 64},
    })

    with pytest.raises(ContainerRuntimeError):
        transport_type(target).restore(manifest, data)
    assert target.validated == ["restore-begin", "restore-chunk"]


def test_report_file_stage_requires_original_source_seal_before_using_stdio(transport_type, expected, binding):
    from packages.contracts.deerflow_report import report_source_seal

    manifest = _manifest(expected, b"fixture")
    target = FakeRuntime(expected.attempt_id)
    boot = {**binding, "attempt_id": expected.attempt_id, "container_id": CONTAINER, "mode": "report-broker"}
    target.profile.instance_id = boot["instance_id"]
    target.outputs["restore-report"] = {"accepted": True}
    content = b"# retained synthetic file"
    copy_hash = sha256(content).hexdigest()
    deadline_at = "2026-11-25T13:00:00+00:00"
    checkpoint = {**{name: value for name, value in manifest["identity"].items() if name != "attempt_id"},
                  "target_instance_id": boot["instance_id"], "target_profile_sha256": "d"*64,
                  "source": {"instance_id": expected.checkpoint_id, "container_id": "b"*64, "profile_sha256": "c"*64},
                  "snapshot_sha256": manifest["sha256"], "snapshot_bytes": manifest["bytes"],
                  "report_source": {"files": {"brief.md": copy_hash},
                      "slots": [{"request_id": expected.parent_run_id, "delivery_sha256": "2"*64,
                                 "host_receipt_sha256": "3"*64, "tool_observation_sha256": "4"*64}]}}
    checkpoint["report_source_seal_sha256"] = report_source_seal(expected.attempt_id, boot["grant_id"], deadline_at, checkpoint)
    transport = transport_type(target)
    with pytest.raises(ValueError):
        transport.stage_report(manifest, checkpoint, boot, lambda *_: b"different", deadline_at=deadline_at)
    with pytest.raises(ContainerRuntimeError):
        transport.stage_report(manifest, checkpoint, boot, lambda *_: pytest.fail("No read for bad seal"),
                               deadline_at="wrong deadline")
    assert target.calls == []
    transport.stage_report(manifest, checkpoint, boot, lambda *_: content, deadline_at=deadline_at)
    mode, payload = target.calls[0]
    assert mode == "restore-report" and payload["outputs"]["brief.md"] == {"sha256": copy_hash, "content": content.decode()}
    assert payload["prefix"]["slots"] == 1 and payload["prefix"]["summary"] is False
    target.bootstrap = boot
    target.outputs["checkpoint-native-proof"] = {"proof": _proof(target, manifest)}
    with pytest.raises(ContainerRuntimeError):
        transport.native_proof(manifest)
    proof = {**_proof(target, manifest), "report_source_seal_sha256": checkpoint["report_source_seal_sha256"]}
    target.outputs["checkpoint-native-proof"]["proof"] = proof
    assert transport.native_proof(manifest) == proof
