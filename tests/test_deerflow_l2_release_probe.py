"""Pure checks for the fixed release evidence. No Docker or Provider use."""

from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json

import pytest

from packages.contracts.deerflow_inference import inference_policy_sha256
from packages.contracts.v2 import DeerFlowExecutionManifest
from scripts import master_deerflow_l2_release_probe as probe
from test_deerflow_container_profile import profile


BUILD_SHA = "a" * 64
CONTAINER_ID = "b" * 64
COMMIT = "ec3f3d4d22cf87b39ef180c7b2ab782359bca0d4"
CONFIGS = {
    "regional-sales-fixture": ("offline-regional-sales", "scripts.deerflow_writer_fixture:RegionalSalesModel"),
    "checkpoint-sales-fixture": ("offline-checkpoint-sales", "scripts.deerflow_writer_fixture:CheckpointSalesModel"),
    "text-broker": ("deepseek-v4-pro", "adapters.executors.deerflow.broker_model:BrokerChatModel"),
}
IMPORTS = [
    "adapters.executors.deerflow.container_checkpoint",
    "adapters.executors.deerflow.container_checkpoint_io",
    "adapters.executors.deerflow.container_checkpoint_native",
    "adapters.executors.deerflow.container_continuation",
    "adapters.executors.deerflow.broker_model",
]


@pytest.fixture
def build_context(tmp_path, monkeypatch):
    archive = b"synthetic upstream archive"
    archive_sha = sha256(archive).hexdigest()
    monkeypatch.setattr(probe, "PINNED_ARCHIVE_SHA256", archive_sha)
    (tmp_path / "backend.tar").write_bytes(archive)
    items = {"Dockerfile": b"synthetic Dockerfile\n", "payload/scripts/deerflow_container_entry.py": b"synthetic entry\n"}
    files = []
    for name, data in items.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        files.append({"path": name, "bytes": len(data), "sha256": sha256(data).hexdigest()})
    manifest = {"review_note": "未经人工抽验", "source": {"commit": COMMIT, "sha256": archive_sha,
                    "files": 1, "source_bytes": len(archive)}, "files": files}
    (tmp_path / "context-manifest.json").write_bytes(json.dumps(manifest).encode("utf-8"))
    return tmp_path, manifest


def test_build_context_verifies_raw_manifest_archive_and_every_payload(build_context):
    root, _ = build_context
    assert probe.verify_build_context(root) == sha256((root / "context-manifest.json").read_bytes()).hexdigest()


@pytest.mark.parametrize("mismatch", ["payload_size", "payload_hash", "archive", "outside_path"])
def test_build_context_rejects_changed_bytes_or_paths(build_context, mismatch):
    root, manifest = build_context
    entry = manifest["files"][1]
    if mismatch == "payload_size":
        (root / entry["path"]).write_bytes(b"short")
    elif mismatch == "payload_hash":
        (root / entry["path"]).write_bytes(b"?" * entry["bytes"])
    elif mismatch == "archive":
        (root / "backend.tar").write_bytes(b"unapproved archive")
    else:
        entry["path"] = "payload/../Dockerfile"
        (root / "context-manifest.json").write_bytes(json.dumps(manifest).encode("utf-8"))
    with pytest.raises(ValueError):
        probe.verify_build_context(root)


@pytest.fixture
def release_input(profile):
    fixed_profile = replace(profile, image_id=probe.IMAGE_ID)
    metadata = {"context_manifest_sha256": BUILD_SHA, "configs": {
        mode: {"model": model, "implementation": implementation, "instance_type": implementation, "sha256": "c" * 64}
        for mode, (model, implementation) in CONFIGS.items()
    }, "tool_versions": {"python": "3.12.15", "deerflow_harness": "2.3.0-dev",
                         "deerflow_extension_api": "0.2.13", "uvicorn": "0.46.0"},
        "imports": list(IMPORTS), "egress_policy_sha256": inference_policy_sha256()}
    cleanup = {"attempt_id": fixed_profile.attempt_id, "instance_id": fixed_profile.instance_id,
               "container_id": CONTAINER_ID, "status": "VERIFIED", "reason": "success", "container_absent": True,
               "process_cleanup_status": "CLEANED", "absent_by_deadline": True, "monitor_error_type": None,
               "cleanup_started_utc": 1, "cleanup_elapsed_seconds": 0.1, "arm_id": "d" * 64,
               "review_note": "未经人工抽验"}
    return fixed_profile, metadata, cleanup


def verdict(release_input, *, independent_absence=True, watchdog_exit_code=0):
    profile, metadata, cleanup = release_input
    return probe.release_evidence(profile, CONTAINER_ID, BUILD_SHA, metadata, cleanup,
                                  independent_absence=independent_absence, watchdog_exit_code=watchdog_exit_code)


def test_release_evidence_contains_real_contract_shape_after_all_checks(release_input):
    profile, metadata, _ = release_input
    evidence = verdict(release_input)
    assert evidence["status"] == "VERIFIED" and evidence["external_provider_requests"] == 0
    assert evidence["review_note"] == "未经人工抽验"
    assert DeerFlowExecutionManifest.model_validate(evidence["execution_manifest"]).model_dump(mode="json") == {
        "schema_version": "deerflow-execution-manifest/v1", "image_id": probe.IMAGE_ID, "deerflow_commit": COMMIT,
        "profile_version": "deerflow-container-v1", "profile_template_sha256": profile.template_sha256(),
        "build_manifest_sha256": BUILD_SHA, "tool_versions": metadata["tool_versions"],
        "egress_policy_sha256": inference_policy_sha256(),
    }


@pytest.mark.parametrize("mismatch", ["image", "hash", "mode", "implementation", "imports", "policy"])
def test_release_evidence_rejects_wrong_native_metadata(release_input, mismatch):
    profile, metadata, cleanup = deepcopy(release_input)
    if mismatch == "image":
        profile = replace(profile, image_id="sha256:" + "9" * 64)
    elif mismatch == "hash":
        metadata["context_manifest_sha256"] = "e" * 64
    elif mismatch == "mode":
        del metadata["configs"]["text-broker"]
    elif mismatch == "implementation":
        metadata["configs"]["text-broker"]["instance_type"] = "another_module:AnotherClass"
    elif mismatch == "imports":
        metadata["imports"].remove("adapters.executors.deerflow.container_continuation")
    else:
        metadata["egress_policy_sha256"] = "f" * 64
    with pytest.raises(ValueError):
        verdict((profile, metadata, cleanup))


@pytest.mark.parametrize("missing", ["cleanup", "wrong_identity", "independent_absence", "watchdog_exit"])
def test_release_cannot_be_verified_without_exact_cleanup_proof(release_input, missing):
    profile, metadata, cleanup = deepcopy(release_input)
    if missing == "cleanup":
        cleanup["status"] = "FAILED"
    elif missing == "wrong_identity":
        cleanup["container_id"] = "0" * 64
    with pytest.raises(ValueError):
        verdict((profile, metadata, cleanup), independent_absence=missing != "independent_absence",
                watchdog_exit_code=1 if missing == "watchdog_exit" else 0)
