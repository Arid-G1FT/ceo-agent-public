"""Kernel replacement tests with synthetic native checkpoint and Docker observations."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from adapters.executors.deerflow.container_profile import ContainerProfile
from packages.contracts.deerflow_context import canonical, digest
from scripts.master_deerflow_manifest_probe import grant
from services.control_plane.store import Store
from tests.test_deerflow_container_manifest import approve_linux, claim_linux, fence_for, registration
from tests.test_deerflow_container_threads import attach_owned_transport
from tests.test_deerflow_worker import bridge, journal_row


PAST = "2000-01-01T00:00:00+00:00"
CURSOR = 7


@pytest.fixture(autouse=True)
def isolated_sqlite(monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")


def observed_container(bridge):
    worker, gateway, order, post, claim, manifest = claim_linux(bridge)
    grant_id = approve_linux(worker, order, manifest)
    fence = fence_for(order)
    host_path = f"/api/v2/host/attempts/{order.attempt_id}"
    post(host_path + "/deerflow-dispatch", {**fence, "model_name": "fixture", "phase": "prepare"})
    prefix = f"/api/v1/attempts/{order.attempt_id}/deerflow-container"
    intent = registration(order, manifest)
    post(prefix, {**fence, **intent})
    source = {**fence, "instance_id": intent["instance_id"], "container_id": digest(order.attempt_id)}
    observation = {**source, "image_id": intent["image_id"], "profile_sha256": intent["profile_sha256"],
                   "state": "running"}
    assert post(prefix + "/observe", observation)["state"] == "RUNNING"
    return SimpleNamespace(worker=worker, gateway=gateway, order=order, client=worker.kernel, claim=claim, manifest=manifest,
                           grant_id=grant_id, source=source, observation=observation, fence=fence, host_path=host_path,
                           prefix=prefix)


@pytest.fixture
def paused(bridge):
    case = observed_container(bridge)
    attach_owned_transport(case.worker, case.gateway, case.order)
    parent = case.worker.start(case.order)["run_id"]
    case.gateway.status = "waiting_for_input"
    case.gateway.journal = [journal_row(case.order, case.gateway, CURSOR, "run.terminal", {"status": "waiting_for_input"})]
    assert case.worker.poll(case.order, parent)["status"] == "waiting_for_input"
    target = registration(case.order, case.manifest)
    snapshot_hash = digest("synthetic sealed SQLite snapshot")
    case.bodies = {
        "checkpoint": {**case.source, "parent_run_id": parent, "checkpoint_id": str(uuid4()), "interrupt_id": uuid4().hex,
                       "journal_high_water": CURSOR, "target_instance_id": target["instance_id"],
                       "target_profile_sha256": target["profile_sha256"]},
        "checkpoint-seal": {**case.source, "snapshot_sha256": snapshot_hash, "snapshot_bytes": 4096, "gateway_shutdown": True},
        "replace": {**case.source, "target_container_id": digest("next " + case.source["container_id"]),
                    "snapshot_sha256": snapshot_hash, "source_absent": True, "restore_verified": True},
    }
    return case


def send(case, stage, **changes):
    return case.client.post(case.prefix + "/" + stage, json={**case.bodies[stage], **changes})


def accept(case, stage, state):
    response = send(case, stage)
    assert response.status_code == 200, response.text
    assert response.json()["state"] == state
    return response.json()


def attempt(case):
    return Store().get("attempts", case.order.attempt_id)


def approved_resume(case, owner):
    pause = case.bodies["checkpoint"]
    params = {field: pause[field] for field in ("parent_run_id", "checkpoint_id", "interrupt_id")}
    params.update(reply_sha256=digest("continue"), model_name="fixture")
    grant(case.client, case.order.model_dump(mode="json"), "resume", params)
    return {**owner, "run_id": params.pop("parent_run_id"), **params}


def test_replacement_preserves_authority_and_original_resource_history(paused):
    before = attempt(paused)
    original_grant = Store().get("policy_grants", paused.grant_id)
    frozen = accept(paused, "checkpoint", "FROZEN")
    pause = paused.bodies["checkpoint"]
    for field in ("parent_run_id", "checkpoint_id", "interrupt_id", "journal_high_water", "target_instance_id",
                  "target_profile_sha256"):
        assert frozen[field] == pause[field]
    assert accept(paused, "checkpoint", "FROZEN") == frozen
    assert send(paused, "checkpoint", target_instance_id=str(uuid4())).status_code == 409
    assert attempt(paused)["deerflow_container"]["state"] == "CHECKPOINTING"

    sealed = accept(paused, "checkpoint-seal", "SEALED")
    for field in ("snapshot_sha256", "snapshot_bytes"):
        assert sealed[field] == paused.bodies["checkpoint-seal"][field]
    assert accept(paused, "checkpoint-seal", "SEALED") == sealed
    assert send(paused, "checkpoint-seal", snapshot_sha256="a" * 64).status_code == 409
    assert attempt(paused)["deerflow_container"]["state"] == "CHECKPOINTING"

    restored = accept(paused, "replace", "RESTORED")
    assert accept(paused, "replace", "RESTORED") == restored
    assert send(paused, "replace", target_container_id="a" * 64).status_code == 409
    after = attempt(paused)
    for field in ("dedicated_deadline", "lease_id", "fencing_token", "lease_expires_at", "deerflow_grant_id",
                  "deerflow_run_id", "deerflow_gateway_status", "deerflow_terminal_event_seen", "deerflow_event_cursor"):
        assert after[field] == before[field]
    assert Store().get("policy_grants", paused.grant_id) == original_grant
    assert after["deerflow_checkpoint"]["state"] == "RESTORED"
    source = after["deerflow_checkpoint"]["source"]
    for field in ("instance_id", "container_id", "profile_sha256"):
        assert source[field] == before["deerflow_container"][field]
    new = after["deerflow_container"]
    assert new["state"] == "RUNNING"
    assert new["container_id"] == paused.bodies["replace"]["target_container_id"]
    assert new["spec"]["instance_id"] == new["instance_id"] == pause["target_instance_id"]
    assert new["spec"]["profile_sha256"] == new["profile_sha256"] == pause["target_profile_sha256"]
    for field in ("image_id", "grant_id", "execution_manifest_sha256", "profile_template_sha256", "deadline_at"):
        assert new[field] == before["deerflow_container"][field]


@pytest.mark.parametrize("missing", ["waiting", "terminal", "cursor", "parent", "resume_pending", "fence"])
def test_checkpoint_requires_the_owned_durable_pause(paused, missing):
    # Inject incomplete or conflicting observations after the valid Worker poll.
    state = {"waiting": {"deerflow_gateway_status": "running"}, "terminal": {"deerflow_terminal_event_seen": False},
             "resume_pending": {"deerflow_resume_pending": {"key": str(uuid4())}}}.get(missing)
    if state:
        Store().update("attempts", paused.order.attempt_id, state)
    request = {"cursor": {"journal_high_water": CURSOR + 1}, "parent": {"parent_run_id": str(uuid4())},
               "fence": {"fencing_token": "stale"}}.get(missing, {})
    assert send(paused, "checkpoint", **request).status_code == 409
    saved = attempt(paused)
    assert saved["deerflow_container"]["state"] == "RUNNING"
    assert not saved.get("deerflow_checkpoint")


def test_freeze_blocks_observe_dispatch_resume_and_recovery(paused):
    resume = approved_resume(paused, paused.source)
    accept(paused, "checkpoint", "FROZEN")
    assert paused.client.post(paused.prefix + "/observe", json=paused.observation).status_code == 409
    assert paused.client.post(paused.host_path + "/deerflow-dispatch", json={
        **paused.fence, "model_name": "fixture", "phase": "execute"}).status_code == 409
    for phase in ("check", "reserve"):
        assert paused.client.post(paused.host_path + "/deerflow-resume", json={**resume, "phase": phase}).status_code == 409
    recovery = f"/api/v2/host/tasks/{paused.order.task_id}/deerflow-recovery"
    assert paused.client.post(recovery, json={**paused.claim, "model_name": "fixture"}).status_code == 409
    saved = attempt(paused)
    assert saved["deerflow_container"]["state"] == "CHECKPOINTING"
    assert not saved.get("deerflow_resume_pending")


def test_freeze_blocks_heartbeat_renewal_of_attempt_and_work_order(paused):
    accept(paused, "checkpoint", "FROZEN")
    db = Store()
    before = attempt(paused)
    order_before = db.get("host_work_orders", paused.order.attempt_id)
    response = paused.client.post(paused.host_path + "/heartbeat", json={
        **paused.fence, "lease_seconds": 3600, "source_ref": "deerflow:checkpoint-freeze-test",
    })
    assert response.status_code == 409
    assert attempt(paused) == before
    assert db.get("host_work_orders", paused.order.attempt_id) == order_before


@pytest.mark.parametrize("route", ["deerflow-run", "deerflow-events"])
def test_freeze_blocks_ordinary_run_and_event_ingress(paused, route):
    accept(paused, "checkpoint", "FROZEN")
    before = attempt(paused)
    body = {**paused.fence, "run_id": paused.bodies["checkpoint"]["parent_run_id"]}
    if route == "deerflow-events":
        body.update(after_seq=CURSOR, gateway_status="success", events=[{
            "seq": CURSOR + 1, "event_type": "run.end", "source_type_sha256": digest("run.end"),
            "content_sha256": digest("synthetic late observation"), "occurred_at": "2026-11-18T10:01:05Z",
        }])
    response = paused.client.post(paused.host_path + "/" + route, json=body)
    assert response.status_code == 409
    assert attempt(paused) == before


def test_replacement_requires_ordered_phases_and_exact_bounded_proofs(paused):
    assert send(paused, "checkpoint-seal").status_code == 409
    assert send(paused, "replace").status_code == 409
    for bad in ({"checkpoint_id": "AAAAAAAA-0000-4000-8000-000000000000"}, {"interrupt_id": "a" * 31},
                {"journal_high_water": 0}, {"target_profile_sha256": "a" * 63}):
        assert send(paused, "checkpoint", **bad).status_code == 422
    assert send(paused, "checkpoint", target_instance_id=paused.source["instance_id"]).status_code == 409
    accept(paused, "checkpoint", "FROZEN")
    assert send(paused, "replace").status_code == 409
    for bad in ({"snapshot_bytes": 0}, {"snapshot_bytes": 4 * 1024 * 1024 + 1}, {"gateway_shutdown": False}):
        assert send(paused, "checkpoint-seal", **bad).status_code == 422
    accept(paused, "checkpoint-seal", "SEALED")
    for bad in ({"source_absent": False}, {"restore_verified": False}, {"target_container_id": "short"}):
        assert send(paused, "replace", **bad).status_code == 422
    assert send(paused, "replace", snapshot_sha256="e" * 64).status_code == 409
    assert attempt(paused)["deerflow_checkpoint"]["state"] == "SEALED"


def test_replacement_rejects_both_source_and_other_attempt_container_ids(paused, bridge):
    other = observed_container(bridge)
    accept(paused, "checkpoint", "FROZEN")
    accept(paused, "checkpoint-seal", "SEALED")
    for container_id in (paused.source["container_id"], other.source["container_id"]):
        assert send(paused, "replace", target_container_id=container_id).status_code == 409
    assert attempt(paused)["deerflow_container"]["container_id"] == paused.source["container_id"]
    assert attempt(other)["deerflow_container"]["container_id"] == other.source["container_id"]


def test_ordinary_registration_cannot_take_another_attempts_reserved_target_instance(paused, bridge):
    accept(paused, "checkpoint", "FROZEN")
    worker, _, order, post, _, manifest = claim_linux(bridge)
    approve_linux(worker, order, manifest)
    fence = fence_for(order)
    post(f"/api/v2/host/attempts/{order.attempt_id}/deerflow-dispatch",
         {**fence, "model_name": "fixture", "phase": "prepare"})
    intent = registration(order, manifest)
    reserved = paused.bodies["checkpoint"]["target_instance_id"]
    profile = ContainerProfile(intent["image_id"], order.attempt_id, reserved)
    intent.update(instance_id=reserved, profile_sha256=digest(canonical({
        "image_id": profile.image_id, "create_args": profile.create_args(), "image_env": sorted(profile.image_env),
    })))
    response = worker.kernel.post(f"/api/v1/attempts/{order.attempt_id}/deerflow-container", json={**fence, **intent})
    assert response.status_code == 409
    other = Store().get("attempts", order.attempt_id)
    assert not other.get("deerflow_container") and not other.get("dedicated_deadline")
    assert attempt(paused)["deerflow_checkpoint"]["target_instance_id"] == reserved


@pytest.mark.parametrize("lost, code", [("grant", 403), ("lease", 403), ("deadline", 409)])
def test_seal_and_replace_revalidate_live_authority(paused, lost, code):
    accept(paused, "checkpoint", "FROZEN")
    db = Store()
    if lost == "grant":
        table, item, field, value = "policy_grants", paused.grant_id, "status", "REVOKED"
    elif lost == "lease":
        table, item, field, value = "attempts", paused.order.attempt_id, "lease_expires_at", PAST
    else:
        table, item, field = "attempts", paused.order.attempt_id, "dedicated_deadline"
        value = {**attempt(paused)[field], "deadline_at": PAST}
    original = db.get(table, item)[field]
    db.update(table, item, {field: value})
    assert send(paused, "checkpoint-seal").status_code == code
    db.update(table, item, {field: original})
    accept(paused, "checkpoint-seal", "SEALED")
    db.update(table, item, {field: value})
    assert send(paused, "replace").status_code == code
    assert attempt(paused)["deerflow_container"]["state"] == "CHECKPOINTING"


def test_restored_identity_excludes_old_observe_inference_and_resume(paused):
    source_resume = approved_resume(paused, paused.source)
    accept(paused, "checkpoint", "FROZEN")
    accept(paused, "checkpoint-seal", "SEALED")
    accept(paused, "replace", "RESTORED")
    current = attempt(paused)["deerflow_container"]
    new_owner = {**paused.fence, **{field: current[field] for field in ("instance_id", "container_id")}}
    assert paused.client.post(paused.prefix + "/observe", json=paused.observation).status_code == 409
    inference = {**paused.source, "run_id": source_resume["run_id"], "request_id": str(uuid4()), "phase": "send",
                 "body_sha256": digest("synthetic body"), "turn_digest": digest("synthetic turn")}
    assert paused.client.post(paused.prefix + "/inference-authorize", json=inference).status_code == 409
    assert paused.client.post(paused.host_path + "/deerflow-resume", json={**source_resume, "phase": "check"}).status_code == 409
    target_resume = {**source_resume, **new_owner}
    reserved = paused.client.post(paused.host_path + "/deerflow-resume", json={**target_resume, "phase": "reserve"})
    assert reserved.status_code == 200 and reserved.json()["status"] == "reserved", reserved.text

    bind = {"run_id": source_resume["run_id"], "key": reserved.json()["key"], "child_run_id": str(uuid4())}
    path = paused.host_path + "/deerflow-resume-binding"
    assert paused.client.post(path, json={**paused.source, **bind}).status_code == 409
    bound = paused.client.post(path, json={**new_owner, **bind})
    assert bound.status_code == 200 and bound.json()["run_id"] == bind["child_run_id"], bound.text


@pytest.mark.parametrize("field,value", [("checkpoint_id", "b98a632a-b801-4e69-9990-6b2bf3cf1c28"),
                                         ("interrupt_id", "b" * 32)])
def test_first_restored_continuation_matches_the_sealed_pause(paused, field, value):
    accept(paused, "checkpoint", "FROZEN")
    accept(paused, "checkpoint-seal", "SEALED")
    accept(paused, "replace", "RESTORED")
    pause = paused.bodies["checkpoint"]
    params = {key: pause[key] for key in ("parent_run_id", "checkpoint_id", "interrupt_id")}
    params.update(reply_sha256=digest("continue"), model_name="fixture")
    params[field] = value
    grant(paused.client, paused.order.model_dump(mode="json"), "resume", params)
    current = attempt(paused)["deerflow_container"]
    owner = {**paused.fence, **{key: current[key] for key in ("instance_id", "container_id")}}
    body = {**owner, **params, "run_id": params["parent_run_id"], "phase": "reserve"}
    del body["parent_run_id"]
    assert paused.client.post(paused.host_path + "/deerflow-resume", json=body).status_code == 409
    assert not attempt(paused).get("deerflow_resume_pending")
