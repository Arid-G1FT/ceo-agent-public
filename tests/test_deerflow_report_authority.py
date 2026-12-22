"""Kernel report slots with synthetic request and delivery hashes."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
from packages.contracts.deerflow_inference import inference_policy_sha256
from packages.contracts.deerflow_report import build_report_request, report_policy_sha256
from scripts.master_deerflow_manifest_probe import grant
from services.control_plane.store import Store
from test_cloud_business_store import database_cluster, postgres
from tests.test_deerflow_broker_accounting import history
from tests.test_deerflow_broker_authority import PROVIDER, authorize, bridge, isolated_sqlite, running
from tests.test_deerflow_container_manifest import LINUX, capability_payload, execution_manifest, fence_for, registration


@pytest.fixture
def report(bridge):
    return make_report(bridge)


def make_report(bridge, *, bind_run=True, budget=None, sibling=None):
    worker, gateway, _, _, post = bridge
    manifest = {**execution_manifest(), "egress_policy_sha256": report_policy_sha256()}
    declaration = {**capability_payload([LINUX]), "model": PROVIDER["model"], "execution_manifest": manifest}
    capability = post("/api/v2/host/capabilities", declaration)
    project = post("/api/v1/projects", {"title": "Report authority fixture", "goal": "Verify bounded report calls."})
    limits = {"brief.md": 8192, "sales.csv": 4096}
    plan = post(f"/api/v2/host/projects/{project['project_id']}/plan", {
        "nodes": [{"key": "worker", "title": "Report writer", "profile": "workflow_worker",
                   "mission": "Write the report", "reason": "synthetic", "budget": budget or {},
                   "permissions": ["deerflow", "text"] if budget else ["deerflow"]}],
        "tasks": [{"key": "report", "node": "worker", "title": "Synthetic sales report",
                   "description": "Return the approved Markdown and CSV sales report.",
                   "deerflow_context": "work-order/v1", "deerflow_output_files": list(limits),
                   "deerflow_output_limits": limits}] + ([sibling] if sibling else []),
    })
    assert len(plan["tasks"]) == (2 if sibling else 1)
    task = plan["tasks"][0]
    order = worker.claim(task["task_id"], {"identity": declaration["identity"],
                         "capability_id": capability["capability_id"], "idempotency_key": "report-authority"})
    frozen = order.task_input["deerflow_context"]
    files = frozen["snapshot"]["output_policy"]
    assert files == {"brief.md": {"content_type": "text/markdown", "max_bytes": 8192},
                     "sales.csv": {"content_type": "text/csv", "max_bytes": 4096}}
    grant_id = grant(worker.kernel, order.model_dump(mode="json"), "run", {
        "model_name": PROVIDER["model"], "prompt_sha256": digest(order.task_input["description"]),
        "deerflow_execution_manifest_sha256": digest(canonical(manifest)), "deerflow_inference": PROVIDER,
        "deerflow_context_version": "work-order/v1", "deerflow_context_sha256": frozen["sha256"],
        "deerflow_output_files": list(limits), "deerflow_output_limits": limits,
    })
    attempt_id = order.attempt_id
    fence = fence_for(order)
    host_path = f"/api/v2/host/attempts/{attempt_id}"
    prepared = post(host_path + "/deerflow-dispatch", {**fence, "model_name": PROVIDER["model"], "phase": "prepare"})
    assert prepared["grant_id"] == grant_id
    prefix = f"/api/v1/attempts/{attempt_id}/deerflow-container"
    intent = registration(order, manifest)
    post(prefix, {**fence, **intent})
    owner = {**fence, "instance_id": intent["instance_id"], "container_id": digest(attempt_id)}
    post(prefix + "/observe", {**owner, "image_id": intent["image_id"],
         "profile_sha256": intent["profile_sha256"], "state": "running"})
    run_id = str(uuid4())
    if bind_run:
        assert post(host_path + "/deerflow-run", {**fence, "run_id": run_id})["status"] == "RUNNING"
    assert gateway.calls == []
    body = build_report_request(dispatch_prompt(order.task_input, grant_id), files, [])
    return SimpleNamespace(client=worker.kernel, path=prefix + "/inference-authorize", owner=owner,
                           attempt_id=attempt_id, run_id=run_id, grant_id=grant_id, initial_hash=digest(body.decode()),
                           order=order, host_path=host_path)


def slot_request(report, slot, previous=None, purpose="lead", **changes):
    binding = {"slot": slot, "purpose": purpose, "run_id": report.run_id, "previous_delivery_sha256": previous,
               "body_sha256": report.initial_hash if slot == 1 else digest(f"synthetic report request {slot}")}
    payload = {**report.owner, **binding, "phase": "send", "request_id": str(uuid4()), **changes}
    # Keep the wire expectation independent of the new production digest helper, including in the red run.
    payload["turn_digest"] = digest(canonical({**{key: payload[key] for key in binding},
        "attempt_id": report.attempt_id, "egress_policy_sha256": report_policy_sha256()}))
    return payload


def send(report, request, **changes):
    return report.client.post(report.path, json={**request, **changes})


def deliver(report, request, response_hash):
    return send(report, request, phase="deliver", delivery_sha256=response_hash)


def allowed(response):
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "ALLOW"
    return response.json()


def rows(report):
    return Store().list("provider_events", "attempt_id", report.attempt_id)


def next_generation(report):
    # Exercise authorization against the state after a synthetic replacement and child Run binding.
    db = Store()
    current = db.get("attempts", report.attempt_id)["deerflow_container"]
    replacement = {"instance_id": str(uuid4()), "container_id": digest(current["container_id"] + " replacement")}
    report.owner.update(replacement)
    report.run_id = str(uuid4())
    db.update("attempts", report.attempt_id, {"deerflow_current_run_id": report.run_id,
              "deerflow_container": {**current, **replacement}})


def test_manifest_selects_report_or_text_authority_without_changing_v1(bridge, report):
    v1 = running(bridge)
    assert allowed(authorize(v1))["egress_policy_sha256"] == inference_policy_sha256()
    assert allowed(authorize(v1, phase="deliver"))["request_id"] == v1[2]["request_id"]
    assert authorize(v1, slot=1, purpose="lead").status_code in (403, 409, 422)
    first = slot_request(report, 1)
    missing_slot = {key: value for key, value in first.items() if key not in {"slot", "purpose"}}
    assert send(report, missing_slot).status_code in (403, 409, 422)
    assert send(report, first, request_id=v1[2]["request_id"]).status_code == 409
    assert rows(report) == []
    assert allowed(send(report, first))["egress_policy_sha256"] == report_policy_sha256()


def test_report_requires_ordered_send_then_delivery_with_matching_previous_hash(report):
    first = slot_request(report, 1)
    response_hash = digest("synthetic first response")
    second = slot_request(report, 2, response_hash)
    assert deliver(report, first, response_hash).status_code == 409
    assert send(report, second).status_code == 409
    assert send(report, slot_request(report, 1, purpose="summary")).status_code == 409
    assert rows(report) == []
    allowed(send(report, first))
    assert send(report, second).status_code == 409
    assert send(report, first, phase="deliver").status_code in (409, 422)
    assert send(report, first, delivery_sha256=response_hash).status_code in (409, 422)
    allowed(deliver(report, first, response_hash))
    assert send(report, slot_request(report, 3, response_hash)).status_code == 409
    assert send(report, slot_request(report, 2, digest("different response"))).status_code == 409
    allowed(send(report, second))
    assert [row["slot"] for row in rows(report)] == [1, 2]


def test_report_replays_exact_slot_and_delivery_without_rebinding(report):
    first = slot_request(report, 1)
    previous = digest("synthetic first response")
    allowed(send(report, first))
    allowed(deliver(report, first, previous))
    second = slot_request(report, 2, previous)
    send_receipt = allowed(send(report, second))
    assert allowed(send(report, second)) == send_receipt
    assert send(report, second, request_id=str(uuid4())).status_code == 409
    for changes in ({"body_sha256": digest("different request")}, {"purpose": "summary"},
                    {"previous_delivery_sha256": digest("different previous response")}):
        conflicting = slot_request(report, 2, previous, request_id=second["request_id"], **changes)
        assert send(report, conflicting).status_code == 409
    response_hash = digest("synthetic second response")
    deliver_receipt = allowed(deliver(report, second, response_hash))
    assert allowed(deliver(report, second, response_hash)) == deliver_receipt
    assert deliver(report, second, digest("different second response")).status_code == 409
    _, saved = rows(report)
    assert saved["request_id"] == second["request_id"] and saved["delivery_sha256"] == response_hash
    assert saved["dedupe_key"] == f"deerflow-report-slot:{report.attempt_id}:2"
    assert saved["provider_event_id"] == digest("deerflow-inference-request:" + second["request_id"])


def freeze_report_source(report):
    db = Store()
    db.update("attempts", report.attempt_id, {"deerflow_gateway_status": "waiting_for_input",
              "deerflow_event_cursor": 13, "deerflow_terminal_event_seen": True})
    slots = sorted(rows(report), key=lambda row: row["slot"])
    freeze = {**report.owner, "parent_run_id": report.run_id, "checkpoint_id": str(uuid4()),
              "interrupt_id": "3"*32, "journal_high_water": 13, "target_instance_id": str(uuid4()),
              "target_profile_sha256": digest("target-generation")}
    witness = {"slots": [{"request_id": row["request_id"], "delivery_sha256": row["delivery_sha256"],
                          "host_receipt_sha256": digest("settled:" + row["request_id"]),
                          "tool_observation_sha256": (digest("observed:" + row["request_id"])
                                                       if row["purpose"] == "lead" else None)}
                         for row in slots], "files": {"brief.md": digest("downloaded brief")}}
    return freeze, witness


def seal_report_source(report, freeze, witness):
    base = report.path.removesuffix("/inference-authorize")
    freeze_result = report.client.post(base + "/checkpoint", json={**freeze, "report_source": witness})
    assert freeze_result.status_code == 200, freeze_result.text
    assert freeze_result.json()["report_source"] == witness
    assert report.client.post(base + "/checkpoint", json={**freeze, "report_source": witness}).json() == freeze_result.json()
    seal = {**report.owner, "snapshot_sha256": digest("native snapshot"), "snapshot_bytes": 4096,
            "gateway_shutdown": True}
    sealed = report.client.post(base + "/checkpoint-seal", json=seal)
    assert sealed.status_code == 200, sealed.text
    assert len(sealed.json()["report_source_seal_sha256"]) == 64
    replacement = {**report.owner, "target_container_id": digest("target container"), "source_absent": True,
                   "restore_verified": True, "snapshot_sha256": seal["snapshot_sha256"]}
    result = report.client.post(base + "/replace", json=replacement)
    assert result.status_code == 200, result.text
    return result.json()


def bind_report_resume(report, restored):
    report.owner.update(instance_id=restored["target_instance_id"],
                        container_id=restored["replacement_proof"]["target_container_id"])
    step = {key: restored[key] for key in ("parent_run_id", "checkpoint_id", "interrupt_id")}
    step.update(model_name=PROVIDER["model"], reply_sha256=digest("continue"))
    resume_grant = grant(report.client, report.order.model_dump(mode="json"), "resume", step)
    resume = {**report.owner, **{key: value for key, value in step.items() if key != "parent_run_id"},
              "run_id": step["parent_run_id"], "phase": "reserve"}
    response = report.client.post(report.host_path + "/deerflow-resume", json=resume)
    assert response.status_code == 200, response.text
    report.run_id = str(uuid4())
    response = report.client.post(report.host_path + "/deerflow-resume-binding", json={
        **report.owner, "run_id": step["parent_run_id"], "child_run_id": report.run_id,
        "key": response.json()["key"]})
    assert response.status_code == 200, response.text
    assert Store().get("attempts", report.attempt_id)["deerflow_continuations"][0]["grant_id"] == resume_grant


def test_report_checkpoint_requires_immutable_complete_source_proof(report):
    first = slot_request(report, 1)
    allowed(send(report, first))
    previous = digest("synthetic first response")
    allowed(deliver(report, first, previous))
    freeze, witness = freeze_report_source(report)
    base = report.path.removesuffix("/inference-authorize")
    assert report.client.post(base + "/checkpoint", json=freeze).status_code == 409
    from copy import deepcopy
    damaged = deepcopy(witness)
    damaged["slots"][0]["delivery_sha256"] = digest("a different response")
    wire = {**freeze, "report_source": damaged}
    assert report.client.post(base + "/checkpoint", json=wire).status_code == 409
    pending = slot_request(report, 2, previous)
    allowed(send(report, pending))
    assert report.client.post(base + "/checkpoint", json={**freeze, "report_source": witness}).status_code == 409
    assert Store().get("attempts", report.attempt_id).get("deerflow_checkpoint") is None


def test_delivered_slot_does_not_authorize_a_new_run_without_sealed_source(report):
    first = slot_request(report, 1)
    allowed(send(report, first))
    previous = digest("synthetic first response")
    allowed(deliver(report, first, previous))
    before = rows(report)
    next_generation(report)
    assert send(report, slot_request(report, 2, previous)).status_code == 409
    assert rows(report) == before


def test_pending_send_stops_new_generation_without_registering_delivery(report):
    first = slot_request(report, 1)
    allowed(send(report, first))
    next_generation(report)
    response_hash = digest("synthetic undelivered first response")
    assert deliver(report, first, response_hash).status_code == 409
    rebound = slot_request(report, 1, request_id=first["request_id"])
    assert send(report, rebound).status_code == 409
    assert send(report, slot_request(report, 2, response_hash)).status_code == 409
    pending, = rows(report)
    assert pending["run_id"] == first["run_id"] and pending.get("delivery_sha256") is None


def test_six_total_slots_and_one_summary_across_generations(report):
    previous = None
    for slot in range(1, 7):
        if slot == 3:
            freeze, witness = freeze_report_source(report)
            restored = seal_report_source(report, freeze, witness)
            bind_report_resume(report, restored)
            assert send(report, slot_request(report, 3, previous, "summary")).status_code == 409
        payload = slot_request(report, slot, previous, "summary" if slot == 2 else "lead")
        allowed(send(report, payload))
        previous = digest(f"synthetic response {slot}")
        allowed(deliver(report, payload, previous))
    assert send(report, slot_request(report, 7, previous)).status_code == 422
    saved = rows(report)
    assert [row["slot"] for row in saved] == list(range(1, 7))
    assert [row["slot"] for row in saved if row["purpose"] == "summary"] == [2]
    assert len({row["run_id"] for row in saved}) == 2


@pytest.mark.parametrize("lost, code", [("revoked", 403), ("grant_expired", 403),
                                       ("lease_expired", 403), ("deadline", 409)])
def test_report_rechecks_original_grant_on_send_replay_and_delivery(report, lost, code):
    first = slot_request(report, 1)
    allowed(send(report, first))
    db = Store()
    past = "2000-01-01T00:00:00+00:00"
    if lost == "revoked":
        db.update("policy_grants", report.grant_id, {"status": "REVOKED"})
    elif lost == "grant_expired":
        db.update("policy_grants", report.grant_id, {"expires_at": past})
    elif lost == "lease_expired":
        db.update("attempts", report.attempt_id, {"lease_expires_at": past})
    else:
        deadline = db.get("attempts", report.attempt_id)["dedicated_deadline"]
        db.update("attempts", report.attempt_id, {"dedicated_deadline": {**deadline, "deadline_at": past}})
    assert send(report, first).status_code == code
    assert deliver(report, first, digest("synthetic first response")).status_code == code
    pending, = rows(report)
    assert pending.get("delivery_sha256") is None


def test_self_consistent_forged_first_body_cannot_bind_slot(report):
    forged = slot_request(report, 1, body_sha256=digest("synthetic unapproved initial request"))
    assert send(report, forged).status_code == 409
    assert rows(report) == []
    allowed(send(report, slot_request(report, 1)))


@pytest.mark.parametrize("value", [True, "1", 1.0, 0, 7])
def test_report_slot_requires_bounded_strict_integer(report, value):
    assert send(report, slot_request(report, 1), slot=value).status_code == 422
    assert rows(report) == []


def test_concurrent_requests_cannot_bind_two_calls_to_same_next_slot(report):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    first = slot_request(report, 1)
    allowed(send(report, first))
    previous = digest("synthetic first response")
    allowed(deliver(report, first, previous))
    requests = [slot_request(report, 2, previous) for _ in range(2)]
    ready = Barrier(2)
    def compete(request):
        ready.wait(timeout=5)
        return send(report, request)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, requests))
    assert sorted(result.status_code for result in results) == [200, 409]
    saved = rows(report)
    assert [row["slot"] for row in saved] == [1, 2]
    winner = next(i for i, result in enumerate(results) if result.status_code == 200)
    assert saved[1]["request_id"] == requests[winner]["request_id"]
    assert not {"body", "messages", "headers", "api_key", "response"} & saved[1].keys()


def test_send_replay_reports_registered_delivery_for_missing_local_cache_guard(report):
    first = slot_request(report, 1)
    assert allowed(send(report, first))["delivery_sha256"] is None
    response_hash = digest("synthetic completed response")
    allowed(deliver(report, first, response_hash))
    before = rows(report)
    assert allowed(send(report, first))["delivery_sha256"] == response_hash
    assert rows(report) == before


def test_completed_delivery_replay_still_requires_live_authority(report):
    first = slot_request(report, 1)
    allowed(send(report, first))
    response_hash = digest("synthetic completed response")
    allowed(deliver(report, first, response_hash))
    Store().update("policy_grants", report.grant_id, {"status": "REVOKED"})
    assert deliver(report, first, response_hash).status_code == 403
    assert send(report, first).status_code == 403


def test_postgres_slot_race_and_pending_delivery_survive_restart(postgres):
    from fastapi.testclient import TestClient
    from adapters.executors.deerflow.worker import DeerFlowWorker
    from services.control_plane.main import create_app
    from tests.test_deerflow_worker import Gateway

    with postgres():
        api = TestClient(create_app(), base_url="http://127.0.0.1")  # No lifespan or background recovery.
        try:
            def post(path, body):
                response = api.post(path, json=body)
                response.raise_for_status()
                return response.json()
            gateway = Gateway()
            report = make_report((DeerFlowWorker(api, gateway, "fixture"), gateway, None, None, post))
            test_concurrent_requests_cannot_bind_two_calls_to_same_next_slot(report)
            saved = rows(report)
            assert Store().backend == "postgres"
        finally:
            api.close()
    with postgres():
        report.client = TestClient(create_app(), base_url="http://127.0.0.1")
        try:
            assert rows(report) == saved
            response_hash = digest("synthetic durable second response")
            assert send(report, slot_request(report, 3, response_hash)).status_code == 409
            second = slot_request(report, 2, saved[0]["delivery_sha256"], request_id=saved[1]["request_id"])
            allowed(deliver(report, second, response_hash))
            third = slot_request(report, 3, response_hash, "summary")
            allowed(send(report, third))
            allowed(deliver(report, third, digest("synthetic summary response")))
            assert [row["slot"] for row in rows(report)] == [1, 2, 3]
        finally:
            report.client.close()


def test_attempt_exposes_only_its_committed_report_slot_metadata(report, bridge):
    first = slot_request(report, 1)
    allowed(send(report, first))
    response_hash = digest("synthetic verified response")
    allowed(deliver(report, first, response_hash))
    row, = rows(report)
    Store().update("provider_events", row["provider_event_id"], {
        "body": "synthetic private payload", "headers": {"synthetic": "private"}, "storage_path": "/private/cache"})
    v1 = running(bridge)
    allowed(authorize(v1))
    response = report.client.get(f"/api/v1/attempts/{report.attempt_id}")
    assert response.status_code == 200, response.text
    observed, = response.json()["deerflow_report_slots"]
    fields = {"attempt_id", "slot", "purpose", "run_id", "request_id", "container_id", "instance_id", "grant_id",
              "body_sha256", "turn_digest", "previous_delivery_sha256", "delivery_sha256", "egress_policy_sha256"}
    assert observed == {key: row.get(key) for key in fields}
    assert observed["delivery_sha256"] == response_hash
    assert "deerflow_report_slots" not in v1[0].get(f"/api/v1/attempts/{v1[3]}").json()


@pytest.mark.parametrize("native_first", [False, True])
def test_report_and_native_share_frozen_node_limit(bridge, native_first):
    from fastapi import HTTPException
    from adapters.executors.native import bridge as native
    from services.control_plane import governance, routing
    from tests.addendum.test_operator_window import allow
    db = Store()
    report = make_report(bridge, budget={"requests": 1, "tokens": 40000})
    pid = report.order.project_id
    sibling = bridge[-1](f"/api/v1/projects/{pid}/tasks", {"node_id": report.order.node_id, "status": "READY",
                         "title": "Native", "description": "Text"})
    governance.amend(db, sibling["task_id"], 1, governance.Charter(network="host_policy"))
    other = native.claim(sibling["task_id"], "claude-code", "cli", "a1", "other")
    proof = allow(db, pid)
    request = slot_request(report, 1)
    if native_first:
        native.prepare(db, other, "native", approved=True, meter=proof)
        assert send(report, request).status_code == 409
        assert not rows(report)
    else:
        assert allowed(send(report, request)) == allowed(send(report, request))
        with pytest.raises(HTTPException) as held:
            native.prepare(db, other, "native", approved=True, meter=proof)
        assert held.value.status_code == 409
        assert len(rows(report)) == 1
    usage = routing.totals(db, other)
    assert usage["node_usage"]["requests"] == 1 and usage["project_usage"]["requests"] == 0


@pytest.mark.parametrize("managed_first", [True, False])
def test_managed_session_and_report_share_one_node(bridge, managed_first):
    from datetime import timedelta
    from packages.contracts.schemas import now
    from services.control_plane import routing
    from tests.addendum.test_operator_window import allow, G
    db = Store()
    sibling = dict(key="managed", node="worker", title="routed", description="text",
                   routing_policy={"routes": [G], "max_call_tokens": 800})
    report = make_report(bridge, budget={"requests": 1, "tokens": 40000}, sibling=sibling)
    pid = report.order.project_id
    routing.authorize(db, pid, [G], requests=4, tokens=4000, expires=now()+timedelta(minutes=3), meter=allow(db, pid))
    declaration = {**capability_payload(["text"]), "model": G["model"]}
    declaration["identity"]["harness"] = "dsh"
    cap = bridge[-1]("/api/v2/host/capabilities", declaration)
    task, = db.list("tasks", "title", "routed")
    order = bridge[-1](f"/api/v2/host/tasks/{task['task_id']}/claim", {"identity": declaration["identity"],
                       "capability_id": cap["capability_id"], "idempotency_key": "DSH"})
    assert order["node_id"] == report.order.node_id
    request = routing.Reserve(**{k: order[k] for k in ("identity", "lease_id", "fencing_token")},
                              session_id=order["identity"]["provider_session_id"], call_id="first", route=G,
                              turn=1, step=1)
    slot = slot_request(report, 1)
    if not managed_first:
        allowed(send(report, slot))
    result = routing.reserve(order["attempt_id"], request)
    if managed_first:
        assert result["dispatch"] and send(report, slot).status_code == 409
    else:
        assert result.status_code == 409
    assert routing.totals(db, order)["node_usage"]["requests"] == 1


def test_report_node_budget_keeps_the_next_slot_bound(bridge):
    report = make_report(bridge, budget={"requests": 6, "tokens": 16000})
    first = slot_request(report, 1)
    allowed(send(report, first))
    previous = digest("delivered")
    allowed(deliver(report, first, previous))
    assert send(report, slot_request(report, 2, previous)).status_code == 409
    assert len(rows(report)) == 1


@pytest.mark.parametrize("interruption", [None, "book_refusal", "after_book", "after_binding"])
def test_host_broker_and_kernel_agree_on_delivery_with_isolated_books(report, history, tmp_path, monkeypatch, interruption):
    from adapters.executors.deerflow.container_profile import ContainerProfile
    from adapters.executors.deerflow.report_broker import HostReportBroker
    from adapters.executors.deerflow import provider_broker
    from adapters.executors.kimi_code import provider
    from tests.test_deerflow_provider_broker import FakeRuntime, SyntheticSender
    from tests.test_deerflow_report_contract import write_turn
    from tests.test_deerflow_report_response import response

    order = Store().get("host_work_orders", report.attempt_id)["order"]
    manifest = order["task_input"]["deerflow_execution_manifest"]["snapshot"]
    profile = ContainerProfile(manifest["image_id"], report.attempt_id, report.owner["instance_id"])
    directory = tmp_path / "host-runtime"
    directory.mkdir()
    runtime = FakeRuntime(directory, profile)
    runtime.container_id = report.owner["container_id"]
    sender = SyntheticSender(provider_broker)
    sender.body = canonical(response(write_turn()[0], finish="tool_calls")).encode()
    broker = HostReportBroker(report.client, order, runtime, sender)
    request_id = str(uuid4())
    prompt_hash = digest(dispatch_prompt(order["task_input"], report.grant_id))
    from services.control_plane import meter, routing
    db = Store()
    if interruption:
        with monkeypatch.context() as fault:
            if interruption == "book_refusal":
                fault.setenv("CEO_AGENT_MAX_REQUESTS", "60")
            elif interruption == "after_binding":
                def stop(receipt_id, binding, *, authorize):
                    authorize()
                    raise RuntimeError("stopped before send marker")
                fault.setattr(provider, "begin_broker_send", stop)
            else:
                fault.setattr(provider, "begin_broker_send", lambda *a, **kw: False)
            with pytest.raises(provider_broker.BrokerError):
                broker.complete_report(report.run_id, request_id, prompt_hash, slot=1, purpose="lead")
        assert not sender.requests
        if interruption == "after_binding":
            assert len(rows(report)) == routing.totals(db, order)["node_usage"]["requests"] == 1
        else:
            assert not rows(report)
            assert routing.totals(db, order)["node_usage"] == {"requests": 0, "tokens": 0}
        assert provider.load_ledger()["request_count"] == (48 if interruption == "book_refusal" else 49)
    result = broker.complete_report(report.run_id, request_id, prompt_hash, slot=1, purpose="lead")
    assert broker.complete_report(report.run_id, request_id, prompt_hash, slot=1, purpose="lead") == result
    assert len(sender.requests) == 1
    assigned, = rows(report)
    assert assigned["request_id"] == request_id and assigned["delivery_sha256"] == digest(result.decode())
    assert provider.load_ledger()["total_tokens"] == 53887
    assert provider.load_ledger()["request_count"] == 49
    before = routing.totals(db, order)["node_usage"]
    assert before["requests"] == 1 and before["tokens"] > 17
    from fastapi import HTTPException
    for aid, rid in ((report.attempt_id, str(uuid4())), (str(uuid4()), request_id)):
        with pytest.raises(HTTPException) as held:
            meter.reconcile_deerflow(db, aid, rid)
        assert held.value.status_code == 409 and before == routing.totals(db, order)["node_usage"]
    for _ in range(2):
        meter.reconcile_deerflow(db, report.attempt_id, request_id)
        assert routing.totals(db, order)["node_usage"] == {"requests": 1, "tokens": 17}
    assert provider.load_ledger()["total_tokens"] == 53887 and len(sender.requests) == 1


def test_host_and_kernel_seal_real_source_evidence_then_advance_without_resending(report, history, tmp_path):
    from adapters.executors.deerflow.container_profile import ContainerProfile
    from adapters.executors.deerflow.container_runtime import ContainerRuntime
    from adapters.executors.deerflow.report_broker import HostReportBroker
    from adapters.executors.deerflow import provider_broker
    from adapters.executors.kimi_code import provider
    from tests.test_deerflow_provider_broker import FakeRuntime, SyntheticSender
    from tests.test_deerflow_report_contract import write_turn
    from tests.test_deerflow_report_response import response

    order = report.order.model_dump(mode="json")
    manifest = order["task_input"]["deerflow_execution_manifest"]["snapshot"]
    source_profile = ContainerProfile(manifest["image_id"], report.attempt_id, report.owner["instance_id"])
    source_root = tmp_path / "host-runtime"
    source_root.mkdir()
    source_runtime = FakeRuntime(source_root, source_profile)
    source_runtime.container_id = report.owner["container_id"]
    sender = SyntheticSender(provider_broker)
    message, observation = write_turn()
    sender.body = canonical(response(message, finish="tool_calls")).encode()
    source = HostReportBroker(report.client, order, source_runtime, sender, observe_tool=lambda *_: observation)
    prompt_hash = digest(dispatch_prompt(order["task_input"], report.grant_id))
    original_request = str(uuid4())
    source.complete_report(report.run_id, original_request, prompt_hash, slot=1, purpose="lead")
    freeze, _ = freeze_report_source(report)
    target_profile = ContainerProfile(manifest["image_id"], report.attempt_id, freeze["target_instance_id"])
    freeze["target_profile_sha256"] = ContainerRuntime._profile_digest(target_profile)
    captured = source.checkpoint_source(report.run_id, prompt_hash)
    unchanged = provider.load_ledger()
    historic = history.read_bytes()
    restored = seal_report_source(report, freeze, captured)
    from packages.contracts.deerflow_report import retained_report_outputs
    with pytest.raises(ValueError, match="bound successor"):
        retained_report_outputs(order["task_input"], Store().get("attempts", report.attempt_id), report.run_id)
    bind_report_resume(report, restored)
    assert provider.load_ledger() == unchanged and len(sender.requests) == 1

    replacement = source_root / "replacement"
    replacement.mkdir()
    target = FakeRuntime(replacement, target_profile)
    target.container_id = report.owner["container_id"]
    sender.body = canonical(response(write_turn("sales.csv", "region,units\nSouth,17\n", "call_2")[0],
                                     finish="tool_calls")).encode()
    data = observation[0]["files"]
    broker = HostReportBroker(report.client, order, target, sender, read_restored_file=lambda name, _: data[name])
    next_id = str(uuid4())
    first = broker.complete_report(report.run_id, next_id, prompt_hash, slot=2, purpose="lead")
    assert broker.complete_report(report.run_id, next_id, prompt_hash, slot=2, purpose="lead") == first
    assert provider.load_ledger()["records"][0] == unchanged["records"][0]
    assert len(sender.requests) == 2 and history.read_bytes() == historic
    saved = sorted(rows(report), key=lambda row: row["slot"])
    assert [row["request_id"] for row in saved] == [original_request, next_id]
    assert saved[0]["run_id"] == freeze["parent_run_id"] and saved[1]["run_id"] == report.run_id
    assert saved[1]["previous_delivery_sha256"] == saved[0]["delivery_sha256"]

    Store().update("attempts", report.attempt_id, {"deerflow_gateway_status": "success",
                  "deerflow_terminal_event_seen": True})
    artifacts = [{"name": "deerflow-run.json", "content_type": "application/json", "content": "{}"},
                 {"name": "brief.md", "content_type": "text/markdown", "content": "Changed source file."},
                 {"name": "sales.csv", "content_type": "text/csv", "content": "region,units\nSouth,17\n"}]
    submission = {**{key: report.owner[key] for key in ("identity", "lease_id", "fencing_token")},
                  "attempt_id": report.attempt_id, "trace_id": report.run_id, "status": "SUBMITTED",
                  "idempotency_key": "deerflow-run-" + report.run_id, "summary": "Synthetic report completed",
                  "artifacts": artifacts, "evidence": [{"artifact_index": index, "statement": "synthetic"}
                                                      for index in range(len(artifacts))]}
    response = report.client.post("/api/v2/host/results", json=submission)
    assert response.status_code == 409, response.text
    assert not Store().list("artifacts", "attempt_id", report.attempt_id)
    artifacts[1]["content"] = data["brief.md"].decode("utf8")
    response = report.client.post("/api/v2/host/results", json=submission)
    assert response.status_code == 201, response.text
    assert len(response.json()["artifact_ids"]) == 3
