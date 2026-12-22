from dataclasses import asdict

import pytest

from test_deerflow_container_checkpoint import expected


SOURCE_ID = "a" * 64
TARGET_ID = "b" * 64
TARGET_BOOTSTRAP = "c" * 64
SOURCE_INSTANCE = "982d584c-dce1-4b7b-aae5-6c5e5dbbc5c5"


@pytest.fixture
def probe():
    from scripts import master_deerflow_container_restore_probe

    return master_deerflow_container_restore_probe


@pytest.fixture
def manifest(expected):
    return {"identity": asdict(expected), "sha256": "d" * 64, "bytes": 4096}


@pytest.fixture
def retirement(expected):
    return {"attempt_id": expected.attempt_id, "instance_id": SOURCE_INSTANCE, "container_id": SOURCE_ID,
            "reason": "checkpoint_replaced", "status": "VERIFIED", "container_absent": True,
            "process_cleanup_status": "CLEANED", "absent_by_deadline": True, "arm_id": "e" * 64,
            "monitor_error_type": None, "cleanup_started_utc": 1, "cleanup_elapsed_seconds": 1,
            "review_note": "未经人工抽验"}


def test_retirement_requires_verified_watchdog_and_exact_source(probe, retirement, expected):
    owned = {"attempt_id": expected.attempt_id, "instance_id": SOURCE_INSTANCE, "container_id": SOURCE_ID}
    probe.require_retirement(retirement, **owned)
    for changed in ({"reason": "success"}, {"container_id": TARGET_ID}, {"container_id": SOURCE_ID[:12]},
                    {"absent_by_deadline": False}, {"status": "FAILED"}):
        with pytest.raises(ValueError):
            probe.require_retirement({**retirement, **changed}, **owned)


def test_sealed_manifest_must_bind_the_entire_paused_checkpoint(probe, manifest, expected):
    identity = asdict(expected)
    assert probe.sealed_manifest(manifest, identity) == manifest
    for receipt in (
        {**manifest, "identity": {**identity, "checkpoint_id": expected.parent_run_id}},
        {**manifest, "identity": {**identity, "journal_high_water": expected.journal_high_water + 1}},
        {**manifest, "bytes": 4 * 1024 * 1024 + 1},
        {**manifest, "path": "ignored.db"},
    ):
        with pytest.raises(ValueError):
            probe.sealed_manifest(receipt, identity)


def test_replace_cannot_be_reported_without_independent_absence_and_native_restore(probe, manifest):
    owner = {"instance_id": SOURCE_INSTANCE, "container_id": SOURCE_ID,
             "identity": {"harness": "workflow_worker", "agent_id": "fixture", "provider_session_id": SOURCE_INSTANCE},
             "lease_id": "fixture-lease", "fencing_token": "fixture-fence"}
    native = {"bootstrap_sha256": TARGET_BOOTSTRAP, "identity": manifest["identity"],
              "snapshot_sha256": manifest["sha256"], "snapshot_bytes": manifest["bytes"], "native_validated": True}
    assert probe.replacement_payload(owner, TARGET_ID, manifest, source_absent=True,
                                     native_proof=native, bootstrap_sha256=TARGET_BOOTSTRAP) == {
        **owner, "target_container_id": TARGET_ID, "snapshot_sha256": manifest["sha256"],
        "source_absent": True, "restore_verified": True,
    }
    for absent, proof in ((False, native), (True, None), (True, {**native, "native_validated": 1}),
                          (True, {**native, "snapshot_sha256": "f" * 64}),
                          (True, {**native, "bootstrap_sha256": "0" * 64})):
        with pytest.raises(ValueError):
            probe.replacement_payload(owner, TARGET_ID, manifest, source_absent=absent,
                                      native_proof=proof, bootstrap_sha256=TARGET_BOOTSTRAP)
