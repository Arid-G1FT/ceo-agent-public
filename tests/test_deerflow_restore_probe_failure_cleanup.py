"""The restore probe must revoke owned authority even before container registration."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from scripts import master_deerflow_container_restore_probe as probe
from services.control_plane.main import create_app
from services.control_plane.store import Store


@pytest.fixture
def kernel(tmp_path, monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB", str(tmp_path / "probe.sqlite3"))
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(tmp_path / "provider.json"))
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")
    monkeypatch.setenv("CEO_AGENT_AUTH_REQUIRED", "0")
    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def release():
    return {"image_id": probe.IMAGE_ID, "deerflow_commit": "ec3f3d4d22cf87b39ef180c7b2ab782359bca0d4",
            "profile_version": "deerflow-container-v1", "profile_template_sha256": "a" * 64,
            "build_manifest_sha256": "b" * 64,
            "tool_versions": {"python": "3.12.15", "deerflow_harness": "2.3.0-dev",
                              "deerflow_extension_api": "0.2.13", "uvicorn": "0.46.0"}}


def test_claim_records_ownership_before_later_approval_failure(kernel, release, monkeypatch):
    owned = {}
    def failed(*_):
        raise RuntimeError("synthetic approval failure")
    monkeypatch.setattr(probe, "_grant", failed)
    with pytest.raises(RuntimeError, match="synthetic approval failure"):
        probe._claim(kernel, release, owned)
    order = owned["order"]
    probe._revoke_probe_authority(kernel, order)
    attempt = Store().get("attempts", order.attempt_id)
    assert attempt["status"] == "CANCELLED" and attempt["lease_expires_at"] is None
    assert attempt.get("execution_lease_closed") is not True


def test_unbound_resume_grant_and_pre_container_lease_are_revoked(kernel, release):
    order, _, _, run_grant = probe._claim(kernel, release)
    resume_grant = probe._grant(kernel, order, "resume", {
        "parent_run_id": str(uuid4()), "checkpoint_id": str(uuid4()), "interrupt_id": uuid4().hex,
        "reply_sha256": "d" * 64, "model_name": probe.MODEL,
    })
    db = Store()
    assert not db.get("attempts", order.attempt_id).get("deerflow_container")
    result = probe._revoke_probe_authority(kernel, order)
    assert result["grant_status"] == {run_grant: "REVOKED", resume_grant: "REVOKED"}
    assert db.get("attempts", order.attempt_id)["lease_expires_at"] is None
    assert db.get("tasks", order.task_id)["status"] == "CANCELLED"


def test_prepared_and_renewed_work_order_still_revokes_its_original_authority(kernel, release):
    order, _, _, grant = probe._claim(kernel, release)
    fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
    prepared = probe.kernel_json(kernel, "POST", f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch",
                                {**fence, "model_name": probe.MODEL, "phase": "prepare"})
    assert prepared["grant_id"] == grant
    probe.kernel_json(kernel, "POST", f"/api/v2/host/attempts/{order.attempt_id}/heartbeat",
                      {**fence, "source_ref": "synthetic-probe-test", "lease_seconds": 60})
    stored = Store().get("host_work_orders", order.attempt_id)["order"]
    assert stored["grant_refs"] != order.grant_refs
    assert stored["lease_expires_at"] != order.model_dump(mode="json")["lease_expires_at"]
    result = probe._revoke_probe_authority(kernel, order)
    assert result["grant_status"] == {grant: "REVOKED"}
    assert result["attempt_status"] == "CANCELLED" and result["lease_expires_at"] is None


def test_different_persisted_claim_key_cannot_be_revoked_by_the_probe(kernel, release):
    order, _, _, grant = probe._claim(kernel, release)
    db = Store()
    db.update("host_work_orders", order.attempt_id, {"claim_key": "another-claim"})
    with pytest.raises(ValueError, match="isolated owner"):
        probe._revoke_probe_authority(kernel, order)
    assert db.get("policy_grants", grant)["status"] == "ACTIVE"


def test_current_source_cannot_close_while_created_target_absence_is_unknown(monkeypatch):
    identity = {"agent_id": "fixture"}
    fence = {"identity": identity, "lease_id": "lease", "fencing_token": "fence"}
    calls = []
    def request(_kernel, method, path, *args):
        calls.append((method, path))
        return {"deerflow_container": None}
    monkeypatch.setattr(probe, "kernel_json", request)
    order = SimpleNamespace(attempt_id="attempt")
    source = SimpleNamespace(create_sent=True, absent=True)
    target = SimpleNamespace(create_sent=True, absent=False)
    with pytest.raises(ValueError, match="generation"):
        probe._kernel_close(object(), order, fence, (source, target))
    assert not calls
