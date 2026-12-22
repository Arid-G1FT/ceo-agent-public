from uuid import uuid4

import pytest

from services.control_plane.store import Store
from tests.test_deerflow_worker import bridge, execution_events, journal_row


def claim_identity(order):
    attempt = Store().get("attempts", order.attempt_id)
    return {"identity": order.identity.model_dump(), "capability_id": attempt["capability_id"],
            "idempotency_key": "fixture"}


def test_recovers_bound_run_and_original_contract_without_new_dispatch(bridge):
    worker, gateway, order, grant, _ = bridge
    authority = grant()
    run = worker.start(order)
    gateway.journal = [journal_row(order, gateway, 1, "run.start", "private fixture")]
    Store().update("attempts", order.attempt_id, {"reconciliation_status": "PENDING"})
    calls = gateway.calls.copy()
    recovered, observed = worker.recover(order.task_id, claim_identity(order))
    assert observed == run
    assert recovered.attempt_id == order.attempt_id and recovered.project_id == order.project_id
    assert recovered.responsibility == order.responsibility and recovered.task_input == order.task_input
    assert recovered.grant_refs == [authority["grant_id"]]
    attempt = Store().get("attempts", order.attempt_id)
    assert attempt["reconciliation_status"] == "RECONCILED" and attempt["deerflow_event_cursor"] == 1
    assert worker.recover(order.task_id, claim_identity(order)) == (recovered, observed)
    assert len(execution_events(order)) == 1 and calls == gateway.calls


@pytest.mark.parametrize("reason", ["unknown_task", "wrong_key", "wrong_capability", "wrong_identity", "unbound",
                                    "expired", "stale_fence", "grant_revoked", "node_revoked", "paused", "cancelled",
                                    "different_model"])
def test_recovery_does_not_claim_dispatch_or_contact_gateway_without_authority(bridge, reason, monkeypatch):
    worker, gateway, order, grant, post = bridge
    db = Store()
    authority = grant()
    credentials = claim_identity(order)
    task_id = order.task_id
    if reason != "unbound":
        worker.start(order)
    if reason == "unknown_task":
        task_id = str(uuid4())
    elif reason == "wrong_key":
        credentials["idempotency_key"] = "another-claim"
    elif reason == "wrong_capability":
        credentials["capability_id"] = "unregistered"
    elif reason == "wrong_identity":
        credentials["identity"]["agent_id"] = "other-worker"
    elif reason == "expired":
        db.update("attempts", order.attempt_id, {"lease_expires_at": "2000-01-01T00:00:00+00:00"})
    elif reason == "stale_fence":
        db.update("attempts", order.attempt_id, {"fencing_token": str(uuid4())})
    elif reason == "grant_revoked":
        db.update("policy_grants", authority["grant_id"], {"status": "REVOKED"})
    elif reason == "node_revoked":
        post(f"/api/v1/responsibilities/{order.node_id}/revoke", {})
    elif reason == "paused":
        post("/api/v1/system/pause", {"enabled": False})
    elif reason == "cancelled":
        post(f"/api/v2/host/attempts/{order.attempt_id}/cancel", worker._run_owner(order, gateway.run_id))
    elif reason == "different_model":
        worker.model_name = "another-model"
    size = len(db.list("attempts"))
    monkeypatch.setattr(gateway, "get_run", lambda *args: pytest.fail("unauthorized gateway read"))
    with pytest.raises(RuntimeError, match=r"Kernel HTTP (403|404|409)"):
        worker.recover(task_id, credentials)
    assert len(db.list("attempts")) == size
