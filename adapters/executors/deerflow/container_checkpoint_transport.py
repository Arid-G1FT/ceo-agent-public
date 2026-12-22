"""Carry opaque checkpoint bytes through the owned container's bounded stdio bridge."""

from base64 import b64encode
from dataclasses import asdict
from hashlib import sha256
import json

from packages.contracts.deerflow_context import canonical, digest

from . import container_checkpoint_io as checkpoint
from .container_checkpoint import CheckpointError
from .container_runtime import ContainerRuntime, ContainerRuntimeError, _FULL_ID


_CHECKPOINT_MODE = "checkpoint-sales-fixture"
_NOT_VALIDATED = object()


def _record(raw, fields):
    message = "Invalid checkpoint command response"
    if type(raw) is not bytes or len(raw) > checkpoint._MAX_RECORD_BYTES:
        raise ContainerRuntimeError(message)
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=checkpoint._unique_fields,
                           parse_constant=checkpoint._reject_constant)
    except (ValueError, RecursionError):
        raise ContainerRuntimeError(message) from None
    if type(value) is not dict or set(value) != fields:
        raise ContainerRuntimeError(message)
    return value


def _accepted(raw):
    if _record(raw, {"accepted"})["accepted"] is not True:
        raise ContainerRuntimeError("Checkpoint command was not accepted")


def _for_attempt(identity, attempt):
    if identity.attempt_id != attempt:
        raise ContainerRuntimeError("Checkpoint identity differs from the owned Attempt")


def _manifest_for(value, attempt):
    try:
        identity = checkpoint._manifest_identity(value)
    except CheckpointError:
        raise ContainerRuntimeError("Invalid checkpoint manifest or receipt") from None
    _for_attempt(identity, attempt)
    return {"identity": asdict(identity), "sha256": value["sha256"], "bytes": value["bytes"]}


def _checked_snapshot(data, manifest):
    if type(data) is not bytes or len(data) != manifest["bytes"] or sha256(data).hexdigest() != manifest["sha256"]:
        raise ContainerRuntimeError("Checkpoint bytes differ from the manifest")
    return data


class CheckpointTransport:
    def __init__(self, runtime: ContainerRuntime):
        if not isinstance(runtime, ContainerRuntime):
            raise ContainerRuntimeError("Expected a dedicated container runtime")
        self.runtime = runtime

    def _binding(self, *, restore=False):
        container_id = self.runtime._known_id()
        if not isinstance(container_id, str) or _FULL_ID.fullmatch(container_id) is None:
            raise ContainerRuntimeError("Checkpoint transport requires its full owned container ID")
        bootstrap = self.runtime._installed_bootstrap()
        attempt = self.runtime.profile.attempt_id
        if restore:
            if bootstrap is not None:
                raise ContainerRuntimeError("Checkpoint restore requires a container before bootstrap")
        elif (bootstrap is None or bootstrap["mode"] not in (_CHECKPOINT_MODE, "report-broker")
              or bootstrap["container_id"] != container_id
              or bootstrap["attempt_id"] != attempt):
            raise ContainerRuntimeError("Checkpoint transport requires its owned checkpoint bootstrap")
        return container_id, attempt, bootstrap

    def _execute(self, container_id, mode, validate, payload=None):
        value = _NOT_VALIDATED

        def validate_output(result):
            nonlocal value
            if result.error is not None or result.returncode != 0:
                raise ContainerRuntimeError("Checkpoint command failed")
            value = validate(result.stdout)

        self.runtime._exec(mode, payload, expected_container_id=container_id,
                           validate_output=validate_output, retain_payload=False)
        if value is _NOT_VALIDATED:
            raise ContainerRuntimeError("Missing checkpoint output validation")
        return value

    def quiesce(self, identity: dict) -> None:
        container_id, attempt, _ = self._binding()
        try:
            expected = checkpoint._identity(identity)
        except CheckpointError:
            raise ContainerRuntimeError("Invalid checkpoint quiesce identity") from None
        _for_attempt(expected, attempt)
        self._execute(container_id, "checkpoint-quiesce", _accepted, asdict(expected))

    def status(self) -> dict | None:
        container_id, attempt, _ = self._binding()

        def validate(raw):
            receipt = _record(raw, {"receipt"})["receipt"]
            return None if receipt is None else _manifest_for(receipt, attempt)

        return self._execute(container_id, "checkpoint-status", validate)

    def native_proof(self, manifest: dict | None = None) -> dict | None:
        container_id, attempt, bootstrap = self._binding()
        expected = None if manifest is None else _manifest_for(manifest, attempt)
        bootstrap_sha256 = digest(canonical(bootstrap))

        def validate(raw):
            proof = _record(raw, {"proof"})["proof"]
            if proof is None:
                return None
            fields = {"bootstrap_sha256", "identity", "snapshot_sha256", "snapshot_bytes", "native_validated"}
            if bootstrap["mode"] == "report-broker":
                fields.add("report_source_seal_sha256")
            if (type(proof) is not dict or set(proof) != fields
                    or ("report_source_seal_sha256" in fields
                        and (not isinstance(proof["report_source_seal_sha256"], str)
                             or _FULL_ID.fullmatch(proof["report_source_seal_sha256"]) is None))
                    or proof["native_validated"] is not True or proof["bootstrap_sha256"] != bootstrap_sha256):
                raise ContainerRuntimeError("Native checkpoint proof differs from the owned bootstrap")
            received = _manifest_for({"identity": proof["identity"], "sha256": proof["snapshot_sha256"],
                                      "bytes": proof["snapshot_bytes"]}, attempt)
            if expected is not None and received != expected:
                raise ContainerRuntimeError("Native checkpoint proof differs from the manifest")
            return proof

        return self._execute(container_id, "checkpoint-native-proof", validate)

    def export_snapshot(self, manifest: dict) -> bytes:
        container_id, attempt, _ = self._binding()
        expected = _manifest_for(manifest, attempt)
        return self._execute(container_id, "snapshot-export", lambda raw: _checked_snapshot(raw, expected))

    def stage_report(self, manifest, checkpoint, boot, read_source_file, *, deadline_at):
        """Pass only bytes that match the sealed original file proof; never retain the payload in Docker logs."""
        from packages.contracts.deerflow_report import report_source_seal
        from scripts.deerflow_container_entry import report_restore_stage

        container_id, attempt, _ = self._binding(restore=True)
        expected = _manifest_for(manifest, attempt)
        source = checkpoint["report_source"]
        if (boot["mode"] != "report-broker" or boot["attempt_id"] != attempt or boot["container_id"] != container_id
                or boot["instance_id"] != self.runtime.profile.instance_id
                or checkpoint["target_instance_id"] != boot["instance_id"]
                or checkpoint["snapshot_sha256"] != expected["sha256"]
                or checkpoint["snapshot_bytes"] != expected["bytes"]
                or any(checkpoint[key] != expected["identity"][key] for key in (
                    "checkpoint_id", "parent_run_id", "interrupt_id", "journal_high_water"))):
            raise ContainerRuntimeError("Report stage is outside the sealed replacement")
        seal = report_source_seal(attempt, boot["grant_id"], deadline_at, checkpoint)
        if seal != checkpoint["report_source_seal_sha256"]:
            raise ContainerRuntimeError("Report source seal differs from its authoritative checkpoint")
        slots = source["slots"]
        prefix = {"parent_run_id": checkpoint["parent_run_id"], "prompt_sha256": boot["prompt_sha256"],
                  "slots": len(slots), "previous_delivery_sha256": slots[-1]["delivery_sha256"],
                  "summary": any(item["tool_observation_sha256"] is None for item in slots),
                  "source_seal_sha256": seal}
        outputs = {name: {"sha256": checksum,
                    "content": read_source_file(name, boot["files"][name]["max_bytes"]).decode("utf-8")}
                   for name, checksum in source["files"].items()}
        value = {"instance_id": boot["instance_id"], "snapshot_sha256": expected["sha256"],
                 "prefix": prefix, "outputs": outputs}
        self._execute(container_id, "restore-report", _accepted, report_restore_stage(value, expected, boot))

    def restore(self, manifest: dict, snapshot: bytes) -> dict:
        container_id, attempt, _ = self._binding(restore=True)
        expected = _manifest_for(manifest, attempt)
        _checked_snapshot(snapshot, expected)
        self._execute(container_id, "restore-begin", _accepted, expected)
        for offset in range(0, len(snapshot), checkpoint.CHUNK_BYTES):
            chunk = snapshot[offset:offset + checkpoint.CHUNK_BYTES]
            payload = {"offset": offset, "body_base64": b64encode(chunk).decode("ascii")}
            self._execute(container_id, "restore-chunk", _accepted, payload)

        def validate(raw):
            receipt = _record(raw, {"identity", "sha256", "bytes"})
            if _manifest_for(receipt, attempt) != expected:
                raise ContainerRuntimeError("Checkpoint restore receipt differs from the manifest")
            return receipt

        return self._execute(container_id, "restore-finish", validate)
