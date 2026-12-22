import hashlib
from uuid import uuid4

import pytest

from services.control_plane.store import Store
from tests.test_deerflow_worker import bridge, journal_row


def setup_pause(bridge):
    worker, gateway, order, grant, post = bridge
    grant()
    parent = worker.start(order)["run_id"]
    gateway.status = "waiting_for_input"
    gateway.journal = [journal_row(order, gateway, 1, "run.terminal", {"status": "waiting_for_input"})]
    worker.poll(order, parent)
    checkpoint = str(uuid4())
    interrupt = uuid4().hex
    params = {"parent_run_id": parent, "checkpoint_id": checkpoint, "interrupt_id": interrupt,
              "reply_sha256": hashlib.sha256(b"continue").hexdigest(), "model_name": "fixture"}
    action = {"capability": "deerflow", "actions": ["resume"], "resource_path": "deerflow/" + order.task_id,
              "params": params}
    def approve():
        decision = post("/api/v1/decisions", {"project_id": order.project_id, "requested_action": action})
        post(f"/api/v1/decisions/{decision['decision_id']}/approve", {})
        return post("/api/v1/permissions/grants", {"decision_id": decision["decision_id"], "node_id": order.node_id})
    return worker, gateway, order, parent, checkpoint, interrupt, approve


def test_resume_requires_exact_separate_decision_and_pinned_native_interrupt(bridge, monkeypatch):
    worker, gateway, order, parent, checkpoint, interrupt, approve = setup_pause(bridge)
    def no_read(*args):
        pytest.fail("unapproved resume made a gateway call")
    monkeypatch.setattr(gateway, "pending_input", no_read, raising=False)
    with pytest.raises(RuntimeError, match="403"):
        worker.resume_checkpoint(order, parent, checkpoint, interrupt, "continue")
    approve()
    with pytest.raises(RuntimeError, match="403"):
        worker.resume_checkpoint(order, parent, checkpoint, interrupt, "different")
    monkeypatch.setattr(gateway, "pending_input", lambda att: (str(uuid4()), interrupt), raising=False)
    with pytest.raises(ValueError, match="checkpoint"):
        worker.resume_checkpoint(order, parent, checkpoint, interrupt, "continue")
    assert not Store().get("attempts", order.attempt_id).get("deerflow_resume_pending")


def test_keyed_retry_after_lost_response_preserves_root_and_unique_child_receipt(bridge, monkeypatch):
    worker, gateway, order, parent, checkpoint, interrupt, approve = setup_pause(bridge)
    grant = approve()
    child = str(uuid4())
    requests = []
    original_get = gateway.get_run
    initial_receipt = gateway.get_run(order.attempt_id, parent)
    def get_run(att, run_id):
        if run_id == parent and gateway.run_id != parent:
            return {**initial_receipt, "status": "success"}
        return original_get(att, run_id)
    monkeypatch.setattr(gateway, "get_run", get_run)
    monkeypatch.setattr(gateway, "pending_input", lambda att: (checkpoint, interrupt), raising=False)
    def send(att, parent_run, checkpoint_id, interrupt_id, reply, model, key):
        assert (att, parent_run, checkpoint_id, interrupt_id, reply, model) == (
            order.attempt_id, parent, checkpoint, interrupt, "continue", "fixture")
        requests.append(key)
        gateway.run_id = child
        gateway.status = "running"
        gateway.journal = []
        if len(requests) == 1:
            raise TimeoutError("response lost")
        return gateway.get_run(att, child)
    monkeypatch.setattr(gateway, "submit_resume", send, raising=False)
    with pytest.raises(TimeoutError):
        worker.resume_checkpoint(order, parent, checkpoint, interrupt, "continue")
    current = Store().get("attempts", order.attempt_id)
    assert current["deerflow_resume_pending"]["grant_id"] == grant["grant_id"]
    assert current["deerflow_run_id"] == parent
    monkeypatch.setattr(gateway, "pending_input", lambda att: pytest.fail("paused graph already advanced"))
    resumed = worker.resume_checkpoint(order, parent, checkpoint, interrupt, "continue")
    assert resumed == worker.resume_checkpoint(order, parent, checkpoint, interrupt, "continue")
    assert requests == [requests[0], requests[0]]
    attempt = Store().get("attempts", order.attempt_id)
    assert attempt["deerflow_run_id"] == parent and attempt["deerflow_current_run_id"] == child
    previous, = attempt["deerflow_continuations"]
    assert previous["parent_run_id"] == parent and previous["run_id"] == child
    assert previous["checkpoint_id"] == checkpoint and previous["grant_id"] == grant["grant_id"]
    assert not attempt["deerflow_resume_pending"] and attempt["deerflow_event_cursor"] == 0
    claim = {"identity": order.identity.model_dump(), "capability_id": attempt["capability_id"],
             "idempotency_key": "fixture"}
    owned, active = worker.recover(order.task_id, claim)
    assert active["run_id"] == child and grant["grant_id"] in owned.grant_refs
    with pytest.raises(RuntimeError, match="409"):
        worker.poll(order, parent)
    gateway.status = "success"
    receipt = worker.submit_receipt(order, child)
    assert receipt["status"] == "SUBMITTED" and receipt == worker.submit_receipt(order, child)
    assert (receipt["usage"]["input_tokens"], receipt["usage"]["output_tokens"]) == (22, 14)
    assert "run-lineage" in receipt["usage"]["source_ref"]
    assert len(Store().list("host_results")) == 1


def test_missing_durable_pause_event_cannot_reserve_or_send(bridge, monkeypatch):
    worker, gateway, order, parent, checkpoint, interrupt, approve = setup_pause(bridge)
    approve()
    Store().update("attempts", order.attempt_id, {"deerflow_event_cursor": 0, "deerflow_terminal_event_seen": False})
    gateway.journal = []
    monkeypatch.setattr(gateway, "pending_input", lambda att: (checkpoint, interrupt))
    monkeypatch.setattr(gateway, "submit_resume", lambda *args: pytest.fail("undurable pause was resumed"))
    monkeypatch.setattr("adapters.executors.deerflow.worker.JOURNAL_SETTLE_SECONDS", 0)
    with pytest.raises(TimeoutError):
        worker.resume_checkpoint(order, parent, checkpoint, interrupt, "continue")
    assert not Store().get("attempts", order.attempt_id).get("deerflow_resume_pending")


@pytest.mark.parametrize("kind", ["hitl_approval", "unknown", None])
def test_only_informational_interrupts_may_use_the_text_continuation(bridge, kind, monkeypatch):
    _, gateway, order, _, _ = bridge
    monkeypatch.setattr(gateway, "resume", lambda attempt: None)
    monkeypatch.setattr(gateway, "_request", lambda *args: {"checkpoint_id": str(uuid4()),
        "tasks": [{"interrupts": [{"id": uuid4().hex, "value": {"kind": kind}}]}]})
    with pytest.raises(ValueError, match="informational"):
        gateway.pending_input(order.attempt_id)
