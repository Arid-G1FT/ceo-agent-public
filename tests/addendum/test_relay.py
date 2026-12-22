"""Exercise the private connector boundary, not vendor accounts."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import secrets

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from packages.contracts.schemas import now
from packages.contracts.v2 import MemoryCandidate
from services.control_plane.coordinator_gateway import KernelGateway
from services.coordinator.core import Coordinator
from services.coordinator.schemas import Correction, TriggerInput


@pytest.fixture
def relaycase(lab):
    from services.coordinator import relay
    db, kernel = lab.db, KernelGateway(lab.db)
    co = Coordinator(db, kernel)
    p = lab.project({"key": "notes"}, {"key": "execute", "dependencies": ["notes"]})
    res = lab.submit(lab.claim(p.tasks["notes"], lab.cap("notes")), "accepted revision")
    lab.review(res)
    active = lab.claim(p.tasks["execute"], lab.cap("running"))
    first = co.add_memory(MemoryCandidate(normalized_key="format", statement="obsolete",
                         origin="user", source_refs=[{"kind": "user", "private": "raw chat"}]))
    corrected = co.correct_memory(first["memory_id"], Correction(statement="compact", expected_version=1,
                                  source_refs=[{"kind": "user", "private": "raw chat"}]))
    private = co.add_memory(MemoryCandidate(normalized_key="private", statement="confidential notes",
                            origin="user", sensitivity="confidential", source_refs=[{"kind": "user"}]))
    decision = kernel.call("decision", {"project_id": p.id, "reason": "confirm draft",
                           "requested_action": {"type": "review", "detail": "private payload"}}, "d1")
    schedule = kernel.call("schedule", {"title": "review pending", "project_id": p.id,
                           "due_at": (now() - timedelta(minutes=1)).isoformat()}, "soon")
    artifact_id = res["artifact_ids"][0]
    client = TestClient(relay.app)
    bindings = {}
    def connect(kind, scopes=("read", "dispatch", "remind"), memories=None, lifetime=600):
        key = secrets.token_urlsafe(32)
        b = relay.bind(db, p.id, kind, key, scopes, memories if memories is not None else [corrected["memory_id"]],
                       [artifact_id], lifetime=lifetime)
        bindings[kind] = (key, b["connection_id"])
        assert key not in json.dumps(b)
        return b
    def transfer(kind, epoch):
        return relay.transfer(db, p.id, bindings[kind][1], epoch)["epoch"]
    def call(kind, action="snapshot", status=200, pid=p.id, credential=None, **payload):
        response = client.post("/v1/projects/" + pid + "/call", json={"action": action, **payload},
                               headers={"Authorization": "Bearer " + (credential or bindings[kind][0])})
        assert response.status_code == status, response.text
        return response.json()
    for kind in ("self", "dot", "muse"):
        connect(kind)
    epoch = transfer("self", 0)
    yield dict(locals())
    client.close()


@pytest.mark.parametrize("kind", ["dot", "muse"])
def test_transfer_minimal_snapshot_and_idempotent_intent(lab, relaycase, kind):
    case = relaycase
    call, p = case["call"], case["p"]
    before = call("self")
    count = len(lab.db.list("projects"))
    epoch = case["transfer"](kind, case["epoch"])
    after = call(kind)
    assert after["primary"] and not call("self")["primary"]
    assert after["project_id"] == before["project_id"] == p.id
    assert after["coordinator_id"] == "chief-of-staff"
    assert after["preferences"] == before["preferences"]
    assert after["preferences"][0]["statement"] == "compact" and after["preferences"][0]["version"] == 2
    assert after["preferences"][0]["source_hash"]
    assert after["decisions"][0]["reason"] == "confirm draft"
    assert after["reminders"][0]["schedule_id"] == case["schedule"]["schedule_id"]
    assert any(t["status"] == "IN_PROGRESS" for t in after["tasks"])
    assert after["artifacts"][0]["artifact_id"] == case["artifact_id"]
    assert call(kind, "artifact", artifact_id=case["artifact_id"])["content"] == "accepted revision"
    for marker in ("obsolete", "confidential notes", "raw chat", "private payload", "fencing_token",
                   "lease_id", "storage_path", "credential_hash", "provider_session_id"):
        assert marker not in json.dumps(after)
    assert count == len(lab.db.list("projects"))
    call(kind, "cursor", epoch=epoch, cursor=after["latest_cursor"])
    intent = dict(epoch=epoch, request_id="stable", instruction="Draft an amended release plan")
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts = list(pool.map(lambda _: call(kind, "intent", **intent), range(2)))
    assert receipts[0] == receipts[1]
    assert receipts[0]["status"] == "PENDING"
    assert len(lab.db.list("decisions", "project_id", p.id)) == 2
    call(kind, "intent", 409, **{**intent, "instruction": "conflict"})
    call(kind, "approve", 422, epoch=epoch)
    call("self", "intent", 403, **{**intent, "epoch": case["epoch"]})
    with pytest.raises(HTTPException):
        case["kernel"].call("decision", {"project_id": p.id, "reason": "old dispatch",
                            "requested_action": {"type": "review"}}, "old")
    assert lab.db.get("decisions", case["decision"]["decision_id"])["status"] == "PENDING"
    assert lab.db.get("attempts", case["active"]["attempt_id"])["status"] == "RUNNING"
    assert call(kind)["cursor"] == after["latest_cursor"]
    updated = case["transfer"]("self", epoch)
    call(kind, "intent", 403, **intent)
    call("self", "intent", 403, **{**intent, "epoch": case["epoch"]})
    assert call("self", "intent", **{**intent, "epoch": updated}) == receipts[0]


def test_binding_revocation_and_exact_scope(lab, relaycase):
    from services.coordinator import relay
    c = relaycase
    call = c["call"]
    call("dot", pid=lab.project({"key": "other"}).id, status=403)
    call("dot", credential="invalid", status=403)
    with pytest.raises(HTTPException):
        c["connect"]("muse", memories=[c["private"]["memory_id"]])
    with pytest.raises(HTTPException):
        c["connect"]("muse", memories=[c["first"]["memory_id"]])
    b = c["connect"]("dot", ("read",), [])
    assert call("dot")["preferences"] == []
    with pytest.raises(HTTPException):
        c["transfer"]("dot", c["epoch"])
    call("dot", "intent", 403, epoch=c["epoch"], request_id="no", instruction="no")
    relay.revoke(lab.db, c["p"].id, b["connection_id"])
    call("dot", status=403)
    with pytest.raises(HTTPException):
        c["transfer"]("muse", 0)


def test_occurrence_once_unknown_requires_reconciliation_on_switch(lab, relaycase):
    from services.coordinator import relay
    c, db = relaycase, lab.db
    call, p, schedule = c["call"], c["p"], c["schedule"]
    c["co"].patch_profile({"proactive_mode": "assist"})
    epoch = c["transfer"]("dot", c["epoch"])
    sid = schedule["schedule_id"]
    with pytest.raises(HTTPException):
        c["co"].trigger(TriggerInput(kind="schedule", source_id=sid, dedupe_key="legacy",
                         fingerprint="legacy", due_at=schedule["due_at"]))
    first = call("dot", "take", schedule_id=sid, epoch=epoch)
    assert first["status"] == "UNKNOWN" and first["payload"]["title"] == "review pending"
    assert "payload" not in call("dot", "take", schedule_id=sid, epoch=epoch)
    epoch = c["transfer"]("self", epoch)
    again = call("self", "take", schedule_id=sid, epoch=epoch)
    assert again["status"] == "UNKNOWN" and "payload" not in again
    assert again["delivery_id"] == first["delivery_id"]
    call("dot", "ack", 403, delivery_id=first["delivery_id"], epoch=epoch, receipt="r")
    call("self", "ack", 403, delivery_id=first["delivery_id"], epoch=epoch, receipt="r")
    relay.reconcile(db, p.id, first["delivery_id"], "DELIVERED", "receiver:one")
    assert call("self", "take", schedule_id=sid, epoch=epoch)["status"] == "DELIVERED"
    assert len(db.list("coordinator_triggers", "source_id", sid)) == 1
    second = c["kernel"].call("schedule", {"title": "other", "project_id": p.id,
                            "due_at": schedule["due_at"]}, "later")
    sid = second["schedule_id"]
    run = call("self", "take", schedule_id=sid, epoch=epoch)
    ack = call("self", "ack", delivery_id=run["delivery_id"], epoch=epoch, receipt="receiver:two")
    assert ack["status"] == "DELIVERED"
    assert "payload" not in call("self", "take", schedule_id=sid, epoch=epoch)


def test_copy_only_selected_corrections_and_cursor_to_an_existing_isolated_kernel(lab, relaycase, monkeypatch):
    from services.coordinator import relay
    from services.control_plane.store import Store
    c = relaycase
    pid = c["p"].id
    c["call"]("self", "cursor", epoch=c["epoch"], cursor=c["call"]("self")["latest_cursor"])
    bundle = relay.export_state(lab.db, pid, [c["corrected"]["memory_id"]])
    assert all(value not in json.dumps(bundle) for value in ("raw chat", "private payload",
               "confidential notes", "lease_id", "credential_hash"))
    monkeypatch.setenv("CEO_AGENT_DB", str(lab.tmp / "isolated.db"))
    target = Store()
    target.insert("projects", lab.db.get("projects", pid))
    for e in lab.db.events(pid)["items"]:
        target.event(pid, e["event_type"], {}, e["event_id"])
    with pytest.raises(HTTPException):
        relay.restore_state(target, pid, bundle["state"], "0" * 64)
    receipt = relay.restore_state(target, pid, bundle["state"], bundle["sha256"])
    assert receipt == relay.restore_state(target, pid, bundle["state"], bundle["sha256"])
    assert len(target.list("coordinator_memories")) == 1
    assert target.list("coordinator_memories")[0]["version"] == 2
    assert not target.list("settings", "kind", "secretary_connection")


def test_no_reminder_effect_in_observe_or_paused_execution(lab, relaycase):
    c = relaycase
    sid = c["schedule"]["schedule_id"]
    epoch = c["transfer"]("dot", c["epoch"])
    c["call"]("dot", "take", 403, epoch=epoch, schedule_id=sid)
    c["co"].patch_profile({"proactive_mode": "assist"})
    lab.db.insert("settings", {"setting_id": "execution", "enabled": False})
    c["call"]("dot", "take", 409, epoch=epoch, schedule_id=sid)
    assert not lab.db.list("coordinator_triggers", "source_id", sid)
    lab.db.update("settings", "execution", {"enabled": True})
    run = c["call"]("dot", "take", epoch=epoch, schedule_id=sid)
    assert run["payload"] and run["status"] == "UNKNOWN"
    c["co"].patch_profile({"proactive_mode": "observe"})
    assert "payload" not in c["call"]("dot", "take", epoch=epoch, schedule_id=sid)


def test_concurrent_delivery_to_an_isolated_receiver_and_retry_gate(lab, relaycase):
    from services.coordinator import relay
    c = relaycase
    c["co"].patch_profile({"proactive_mode": "assist"})
    sid = c["schedule"]["schedule_id"]
    current = c["transfer"]("muse", c["epoch"])
    receiver = lab.tmp / "receiver.jsonl"
    def take(_):
        delivery = c["call"]("muse", "take", epoch=current, schedule_id=sid)
        if delivery.get("payload"):
            with receiver.open("a", encoding="utf8") as stream:
                stream.write(json.dumps([delivery["delivery_id"], delivery["payload"]]) + "\n")
        return delivery["delivery_id"]
    with ThreadPoolExecutor(3) as clients:
        ids = list(clients.map(take, range(3)))
    assert len(set(ids)) == 1 and len(receiver.read_text().splitlines()) == 1
    epoch = c["transfer"]("self", current)
    assert "payload" not in c["call"]("self", "take", epoch=epoch, schedule_id=sid)
    relay.reconcile(lab.db, c["p"].id, ids[0], "DELIVERED", "isolated-receiver:1")
    assert c["call"]("self", "take", epoch=epoch, schedule_id=sid)["status"] == "DELIVERED"
    assert lab.db.get("attempts", c["active"]["attempt_id"])["status"] == "RUNNING"
    assert len(receiver.read_text().splitlines()) == 1


@pytest.mark.parametrize("mode,gate", [("observe", "OBSERVE"), ("assist", "PASS")])
def test_due_unclaimed_local_trigger_is_transferred_exactly_once(lab, relaycase, mode, gate):
    from services.coordinator.api import run_due_triggers
    c = relaycase
    sid = c["schedule"]["schedule_id"]
    c["co"].patch_profile({"proactive_mode": mode})
    row, = run_due_triggers(c["kernel"])["items"]
    assert row["gate"] == gate and not row["notify"]
    epoch = c["transfer"]("dot", c["epoch"])
    c["co"].patch_profile({"proactive_mode": "assist"})
    one = c["call"]("dot", "take", epoch=epoch, schedule_id=sid)
    assert "payload" in one and one["trigger_id"] == row["trigger_id"]
    assert "payload" not in c["call"]("dot", "take", epoch=epoch, schedule_id=sid)
    assert len(lab.db.list("coordinator_triggers", "source_id", sid)) == 1


@pytest.mark.parametrize("state", ["CLAIMED", "ASSESSED", "RELAY_CLAIMED"])
def test_transfer_does_not_steal_inflight_or_finished_reminders(lab, relaycase, state):
    from services.coordinator.api import run_due_triggers
    c = relaycase
    c["co"].patch_profile({"proactive_mode": "assist"})
    row, = run_due_triggers(c["kernel"])["items"]
    lab.db.update("coordinator_triggers", row["trigger_id"], {"semantic_status": state})
    epoch = c["transfer"]("muse", c["epoch"])
    c["call"]("muse", "take", 409, epoch=epoch, schedule_id=c["schedule"]["schedule_id"])
    assert not lab.db.list("settings", "kind", "secretary_delivery")
