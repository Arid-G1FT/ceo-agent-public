"""Bind one locally forwarded continuation to the host-installed restore permit."""

from hashlib import sha256
import json
import re
from uuid import UUID

from . import container_checkpoint_io as checkpoint
from .container_checkpoint import CheckpointError


_MODEL = "offline-checkpoint-sales"
_REPORT_MODEL = "deepseek-v4-pro"
_REPORT_SEAL = "report_source_seal_sha256"
_NATIVE_PROOF = "native-restore-proof.json"
_PERMIT = "continuation-permit.json"
_SEND_STARTED = "continuation-send-started.json"
_BOUNDARY = {"attempt_id", "parent_run_id", "checkpoint_id", "interrupt_id"}
_DIGEST = re.compile(r"[a-f0-9]{64}")


def _digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _uuid(value):
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def bootstrap_digest(bootstrap):
    raw = json.dumps(bootstrap, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode("utf-8")
    return sha256(raw).hexdigest()


def native_restore_proof(work, bootstrap):
    """Read the completed native proof and verify its receipt metadata without opening the live DB."""
    if bootstrap.get("mode") not in ("checkpoint-sales-fixture", "report-broker"):
        raise CheckpointError("Continuation proof requires the dedicated checkpoint mode")
    work = checkpoint._directory(work)
    path = work / _NATIVE_PROOF
    if not checkpoint._exists(path):
        return None
    native = checkpoint._read_record(path)
    manifest = checkpoint._read_manifest(work / checkpoint.RESTORE_MANIFEST_NAME)
    receipt = checkpoint._read_manifest(work / checkpoint.RESTORE_RECEIPT_NAME)
    if (native != {"identity": manifest["identity"], "native_validated": True}
            or native["native_validated"] is not True or receipt != manifest
            or manifest["identity"]["attempt_id"] != bootstrap["attempt_id"]):
        raise CheckpointError("Native continuation proof differs from the owned restore")
    proof = {"bootstrap_sha256": bootstrap_digest(bootstrap), "identity": manifest["identity"],
             "snapshot_sha256": manifest["sha256"], "snapshot_bytes": manifest["bytes"], "native_validated": True}
    if bootstrap["mode"] == "report-broker":
        from .container_broker import _REPORT_RESUME, _read, _report_resume

        prefix = _report_resume(_read(work / _REPORT_RESUME))
        if (prefix["parent_run_id"] != manifest["identity"]["parent_run_id"]
                or prefix["prompt_sha256"] != bootstrap["prompt_sha256"]):
            raise CheckpointError("Native report prefix does not match the restored Run")
        proof[_REPORT_SEAL] = prefix["source_seal_sha256"]
    return proof


def _permit_record(proof, candidate):
    fields = {"bootstrap_sha256", "identity", "snapshot_sha256", "snapshot_bytes", "native_validated"}
    if (not isinstance(proof, dict) or set(proof) not in (fields, fields | {_REPORT_SEAL})
            or (_REPORT_SEAL in proof and not _digest(proof[_REPORT_SEAL]))
            or proof["native_validated"] is not True or not _digest(proof["bootstrap_sha256"])):
        raise CheckpointError("A matching native restore proof is required")
    checkpoint._manifest_identity({"identity": proof["identity"], "sha256": proof["snapshot_sha256"],
                                   "bytes": proof["snapshot_bytes"]})
    if (not isinstance(candidate, dict) or set(candidate) != {*_BOUNDARY, "key", "reply_sha256", "model_name"}
            or candidate["model_name"] != (_REPORT_MODEL if _REPORT_SEAL in proof else _MODEL) or not _digest(candidate["reply_sha256"])
            or not _uuid(candidate["key"]) or candidate["key"] == candidate["attempt_id"]
            or any(candidate[field] != proof["identity"][field] for field in _BOUNDARY)):
        raise CheckpointError("Continuation candidate differs from the native restore")
    return {"bootstrap_sha256": proof["bootstrap_sha256"], "native_proof_sha256": bootstrap_digest(proof),
            "candidate": candidate}


def _stopping(work):
    return checkpoint._exists(work / "stop") or checkpoint._exists(work / checkpoint.QUIESCE_REQUEST_NAME)


def install_permit(work, proof, envelope):
    """Install an immutable local permit after the host has obtained Kernel approval."""
    work = checkpoint._directory(work)
    if (_stopping(work) or not isinstance(envelope, dict) or set(envelope) != {"bootstrap_sha256", "candidate"}
            or not isinstance(proof, dict) or envelope["bootstrap_sha256"] != proof.get("bootstrap_sha256")):
        raise CheckpointError("Continuation permit differs from the owned bootstrap")
    record = _permit_record(proof, envelope["candidate"])
    path = work / _PERMIT
    if not checkpoint._exists(path):
        try:
            checkpoint._write_record(path, record)
            return
        except CheckpointError:
            if not checkpoint._exists(path):
                raise
    if checkpoint._read_record(path) != record:
        raise CheckpointError("A different continuation permit is already installed")


def begin_continuation(work, proof, candidate):
    """Open the forward gate once. Replaying an installation never reopens it."""
    try:
        work = checkpoint._directory(work)
        permit, send = work / _PERMIT, work / _SEND_STARTED
        if _stopping(work) or checkpoint._exists(send) or not checkpoint._exists(permit):
            return False
        expected = _permit_record(proof, candidate)
        if checkpoint._read_record(permit) != expected:
            return False
        checkpoint._write_record(send, {"state": "SEND_STARTED", "permit_sha256": bootstrap_digest(expected)})
        return not _stopping(work)
    except CheckpointError:
        return False
