"""Kernel ownership tests; Docker observations here are synthetic unit fixtures."""
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from services.control_plane.store import Store
from tests.test_deerflow_container_manifest import approve_linux, claim_linux, registration
from tests.test_deerflow_container_threads import attach_owned_transport
from tests.test_deerflow_worker import bridge


@pytest.fixture
def container_order(bridge):
    worker, gateway, order, post, _, manifest = claim_linux(bridge)
    approve_linux(worker, order, manifest)
    fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
    dispatch = post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch",
                    {**fence, "model_name": "fixture", "phase": "prepare"})
    prefix = f"/api/v1/attempts/{order.attempt_id}/deerflow-container"
    intent = {**fence, **registration(order, manifest), "limit_ms": 1000}
    return worker, gateway, order, post, fence, prefix, intent, dispatch


def registered_live(case):
    worker, gateway, order, post, fence, prefix, intent, dispatch = case
    saved = post(prefix, intent)
    identity = {**fence, "instance_id": intent["instance_id"], "container_id": "d" * 64}
    seen = post(prefix + "/observe", {**identity, "image_id": intent["image_id"],
                                    "profile_sha256": intent["profile_sha256"], "state": "running"})
    assert seen["state"] == "RUNNING"
    attach_owned_transport(worker, gateway, order)
    return saved, identity


def test_container_intent_is_immutable_and_arms_deadline_before_native_dispatch(container_order):
    worker, _, order, post, _, prefix, intent, _ = container_order
    saved = post(prefix, intent)
    assert saved["state"] == "REGISTERED" and saved["scope"] == "dedicated_linux_gateway_container"
    assert post(prefix, intent) == saved
    for change in ({"instance_id": str(uuid4())}, {"image_id": "sha256:" + "e" * 64},
                   {"profile_sha256": "e" * 64}, {"limit_ms": 2000}):
        assert worker.kernel.post(prefix, json={**intent, **change}).status_code == 409
    attempt = Store().get("attempts", order.attempt_id)
    assert attempt["dedicated_deadline"]["instance_id"] == intent["instance_id"]
    assert attempt["dedicated_deadline"]["deadline_at"] == saved["deadline_at"]
    assert not attempt.get("deerflow_run_id")


def test_container_registration_requires_declared_capability_and_original_fence(bridge, container_order):
    worker, _, order, grant, post = bridge
    grant()
    fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
    post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch", {**fence, "model_name": "fixture"})
    payload = {**container_order[6], **fence}
    response = worker.kernel.post(f"/api/v1/attempts/{order.attempt_id}/deerflow-container", json=payload)
    assert response.status_code == 403
    worker2, _, _, _, _, prefix, intent, _ = container_order
    assert worker2.kernel.post(prefix, json={**intent, "fencing_token": "stale"}).status_code == 409


def test_container_observation_rejects_wrong_identity_profile_and_rebinding(container_order):
    worker, _, _, post, fence, prefix, intent, _ = container_order
    post(prefix, intent)
    body = {**fence, "instance_id": intent["instance_id"], "container_id": "d" * 64,
            "image_id": intent["image_id"], "profile_sha256": intent["profile_sha256"], "state": "created"}
    for field, value in (("instance_id", str(uuid4())), ("image_id", "sha256:" + "e" * 64),
                         ("profile_sha256", "e" * 64), ("fencing_token", "stale")):
        assert worker.kernel.post(prefix + "/observe", json={**body, field: value}).status_code == 409
    assert worker.kernel.post(prefix + "/observe", json={**body, "container_id": "short"}).status_code == 422
    post(prefix + "/observe", body)
    assert worker.kernel.post(prefix + "/observe", json={**body, "container_id": "f" * 64}).status_code == 409
    post(prefix + "/observe", {**body, "state": "running"})
    assert worker.kernel.post(prefix + "/observe", json=body).status_code == 409


def test_new_container_run_requires_prior_running_observation(container_order):
    worker, _, order, post, fence, prefix, intent, _ = container_order
    post(prefix, intent)
    response = worker.kernel.post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-run",
                                  json={**fence, "run_id": str(uuid4())})
    assert response.status_code == 409
    assert not Store().get("attempts", order.attempt_id).get("deerflow_run_id")


def test_container_deadline_blocks_dispatch_and_cannot_be_extended(container_order, monkeypatch):
    from services.control_plane import host
    worker, _, order, post, fence, prefix, intent, _ = container_order
    saved, _ = registered_live(container_order)
    cutoff = datetime.fromisoformat(saved["deadline_at"])
    monkeypatch.setattr(host, "now", lambda: cutoff)
    response = worker.kernel.post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch",
                                  json={**fence, "model_name": "fixture"})
    assert response.status_code == 409 and "deadline" in response.json()["detail"]
    assert post(prefix, intent)["deadline_at"] == saved["deadline_at"]


def test_cancelled_container_can_be_cleaned_without_gateway_or_original_run(container_order):
    worker, gateway, order, post, fence, prefix, intent, dispatch = container_order
    _, identity = registered_live(container_order)
    parent = worker.start(order)["run_id"]
    child = str(uuid4())
    Store().update("attempts", order.attempt_id, {"deerflow_current_run_id": child})
    post(f"/api/v2/host/attempts/{order.attempt_id}/cancel", {**fence, "run_id": child})
    def unavailable(*args):
        raise ConnectionRefusedError("gateway process already gone")
    gateway.get_run = unavailable
    proof = {**identity, "reason": "cancel", "container_absent": True}
    receipt = post(prefix + "/cleanup", proof)
    assert receipt["container_id"] == "d" * 64 and receipt["kernel_lease"] == "CLOSED"
    assert receipt["native_lease"] == "UNAVAILABLE" and receipt["process_cleanup_status"] == "CLEANED"
    assert receipt["run_id"] == child and parent != child
    assert post(prefix + "/cleanup", proof) == receipt
    assert worker.kernel.post(prefix + "/cleanup", json={**proof, "container_id": "e" * 64}).status_code == 409
    assert worker.kernel.post(prefix + "/cleanup", json={**proof, "reason": "gateway_crash"}).status_code == 409
    assert Store().get("policy_grants", dispatch["grant_id"])["status"] == "REVOKED"


def test_success_cleanup_requires_saved_terminal_result_and_preserves_replay(container_order):
    worker, gateway, order, post, _, prefix, _, _ = container_order
    _, identity = registered_live(container_order)
    run = worker.start(order)["run_id"]
    proof = {**identity, "reason": "success", "container_absent": True}
    assert worker.kernel.post(prefix + "/cleanup", json=proof).status_code == 409
    gateway.status = "success"
    receipt = worker.submit_receipt(order, run)
    closed = post(prefix + "/cleanup", proof)
    assert closed["run_id"] == run
    def unavailable(*args):
        raise ConnectionRefusedError("gateway already removed")
    gateway.get_run = unavailable
    assert worker.submit_receipt(order, run) == receipt


def test_container_lost_worker_cleanup_requires_expired_lease(container_order, monkeypatch):
    from services.control_plane import deerflow_container_lifecycle as life
    worker, _, order, post, _, prefix, _, _ = container_order
    _, identity = registered_live(container_order)
    proof = {**identity, "reason": "worker_lost", "container_absent": True}
    assert worker.kernel.post(prefix + "/cleanup", json=proof).status_code == 409
    cutoff = datetime.fromisoformat(Store().get("attempts", order.attempt_id)["lease_expires_at"])
    monkeypatch.setattr(life, "now", lambda: cutoff)
    assert post(prefix + "/cleanup", proof)["native_lease"] == "UNAVAILABLE"
    assert Store().get("attempts", order.attempt_id)["status"] == "CANCELLED"


def test_container_cleanup_revokes_owned_resume_grant_but_retains_shared(container_order):
    worker, _, order, post, fence, prefix, _, dispatch = container_order
    _, identity = registered_live(container_order)
    action = {"capability": "deerflow", "actions": ["resume"], "resource_path": "deerflow/" + order.task_id,
              "params": {"synthetic_scope": "cleanup"}}
    decision = post("/api/v1/decisions", {"project_id": order.project_id, "requested_action": action})
    post(f"/api/v1/decisions/{decision['decision_id']}/approve", {})
    resume_grant = post("/api/v1/permissions/grants", {"decision_id": decision["decision_id"], "node_id": order.node_id})
    db = Store()
    db.update("attempts", order.attempt_id, {"deerflow_resume_pending": {"grant_id": resume_grant["grant_id"]}})
    db.insert("attempts", {"attempt_id": str(uuid4()), "status": "SUSPENDED",
                          "deerflow_grant_id": dispatch["grant_id"]})
    post(f"/api/v2/host/attempts/{order.attempt_id}/cancel", fence)
    receipt = post(prefix + "/cleanup", {**identity, "reason": "cancel", "container_absent": True})
    assert receipt["grant_status"][dispatch["grant_id"]] == "RETAINED_SHARED"
    assert receipt["grant_status"][resume_grant["grant_id"]] == "REVOKED"
    assert db.get("policy_grants", dispatch["grant_id"])["status"] == "ACTIVE"
    assert db.get("policy_grants", resume_grant["grant_id"])["status"] == "REVOKED"

@pytest.mark.parametrize("native,reason", [("timeout", "upstream_timeout"), ("interrupted", "interrupted")])
def test_saved_non_success_terminal_can_close_and_replay(container_order, native, reason):
    worker, gateway, order, post, _, prefix, _, _ = container_order
    _, identity = registered_live(container_order)
    run = worker.start(order)["run_id"]
    gateway.status = native
    saved = worker.submit_receipt(order, run)
    assert saved["status"] == "FAILED"
    receipt = post(prefix + "/cleanup", {**identity, "reason": reason, "container_absent": True})
    assert receipt["run_id"] == run
    gateway.get_run = lambda *args: pytest.fail("closed gateway was accessed")
    assert worker.submit_receipt(order, run) == saved


def test_dispatch_refuses_before_container_observed_without_native_calls(container_order):
    worker, gateway, order, post, _, prefix, intent, _ = container_order
    post(prefix, intent)
    with pytest.raises(RuntimeError, match="409"):
        worker.start(order)
    assert gateway.calls == []


def test_initial_container_bind_after_deadline_only_records_cancelled_race(container_order, monkeypatch):
    from services.control_plane import host
    worker, _, order, post, fence, prefix, _, _ = container_order
    saved, _ = registered_live(container_order)
    monkeypatch.setattr(host, "now", lambda: datetime.fromisoformat(saved["deadline_at"]))
    run = str(uuid4())
    result = post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-run", {**fence, "run_id": run})
    assert result["status"] == "CANCELLED"
    attempt = Store().get("attempts", order.attempt_id)
    assert attempt["deerflow_run_id"] == run and attempt["status"] == "CANCELLED"


@pytest.mark.parametrize("first", ["linux", "windows"])
def test_windows_and_linux_resources_are_mutually_exclusive(container_order, first):
    worker, _, order, post, fence, prefix, intent, _ = container_order
    db = Store()
    capability = db.get("host_capabilities", db.get("attempts", order.attempt_id)["capability_id"])
    declaration = capability["declaration"]
    declaration["tools"].append("deerflow.dedicated_windows_job")
    db.update("host_capabilities", capability["capability_id"], {"declaration": declaration})
    windows = f"/api/v1/attempts/{order.attempt_id}/deerflow-job"
    job = {**fence, "job_id": str(uuid4())}
    if first == "linux":
        post(prefix, intent)
        assert worker.kernel.post(windows, json=job).status_code == 409
    else:
        post(windows, job)
        assert worker.kernel.post(prefix, json=intent).status_code == 409


@pytest.mark.parametrize("event", ["cancel", "deadline", "grant_revoked"])
def test_cleanup_before_first_observation_does_not_require_business_authority(container_order, monkeypatch, event):
    from services.control_plane import deerflow_container_lifecycle as life
    worker, _, order, post, fence, prefix, intent, dispatch = container_order
    saved = post(prefix, intent)
    reason = "cancel"
    if event == "deadline":
        monkeypatch.setattr(life, "now", lambda: datetime.fromisoformat(saved["deadline_at"]))
        reason = "deadline"
    else:
        if event == "grant_revoked":
            Store().update("policy_grants", dispatch["grant_id"], {"status": "REVOKED"})
        post(f"/api/v2/host/attempts/{order.attempt_id}/cancel", fence)
    proof = {**fence, "instance_id": intent["instance_id"], "container_id": "d" * 64,
             "observed_image_id": intent["image_id"], "observed_profile_sha256": intent["profile_sha256"],
             "reason": reason, "container_absent": True}
    assert post(prefix + "/cleanup", proof)["container_id"] == "d" * 64
    assert Store().get("attempts", order.attempt_id)["deerflow_container"]["state"] == "CLOSED"


def test_uncreated_intent_requires_certain_outcome_and_never_claims_process_cleanup(container_order):
    worker, _, order, post, fence, prefix, intent, _ = container_order
    post(prefix, intent)
    post(f"/api/v2/host/attempts/{order.attempt_id}/cancel", fence)
    proof = {**fence, "instance_id": intent["instance_id"], "creation_outcome": "NOT_SENT", "name_absent": True}
    assert worker.kernel.post(prefix + "/abandon", json={**proof, "creation_outcome": "UNKNOWN"}).status_code == 422
    closed = post(prefix + "/abandon", proof)
    assert closed["process_cleanup_status"] == "NOT_CREATED"
    assert closed["container_id"] is None and closed["native_lease"] == "UNAVAILABLE"
    assert post(prefix + "/abandon", proof) == closed


def test_noncanonical_result_is_rejected_before_terminal_and_can_retry(container_order, monkeypatch):
    worker, gateway, order, post, _, prefix, _, _ = container_order
    _, identity = registered_live(container_order)
    run = worker.start(order)["run_id"]
    gateway.status = "error"
    original = worker._post
    def change_key(path, body):
        if path == "/api/v2/host/results":
            body = {**body, "idempotency_key": "unexpected-key"}
        return original(path, body)
    monkeypatch.setattr(worker, "_post", change_key)
    with pytest.raises(RuntimeError, match="409"):
        worker.submit_receipt(order, run)
    assert Store().get("attempts", order.attempt_id)["status"] == "RUNNING"
    assert not Store().list("host_results")
    monkeypatch.setattr(worker, "_post", original)
    saved = worker.submit_receipt(order, run)
    proof = {**identity, "reason": "error", "container_absent": True}
    assert post(prefix + "/cleanup", proof)["kernel_lease"] == "CLOSED"
    gateway.get_run = lambda *args: pytest.fail("closed gateway was accessed")
    assert worker.submit_receipt(order, run) == saved


def test_unregistered_container_cannot_bind_first_run(container_order):
    worker, _, order, _, fence, _, _, _ = container_order
    response = worker.kernel.post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-run",
                                  json={**fence, "run_id": str(uuid4())})
    assert response.status_code == 409
    assert not Store().get("attempts", order.attempt_id).get("deerflow_run_id")


def test_container_result_revoked_grant_cannot_close_attempt(container_order, monkeypatch):
    worker, gateway, order, _, _, _, _, dispatch = container_order
    registered_live(container_order)
    run = worker.start(order)["run_id"]
    gateway.status = "error"
    original = worker._post
    def revoke_before_submit(path, body):
        if path == "/api/v2/host/results":
            Store().update("policy_grants", dispatch["grant_id"], {"status": "REVOKED"})
        return original(path, body)
    monkeypatch.setattr(worker, "_post", revoke_before_submit)
    with pytest.raises(RuntimeError, match="403"):
        worker.submit_receipt(order, run)
    assert Store().get("attempts", order.attempt_id)["status"] == "RUNNING"
    assert not Store().list("host_results")
