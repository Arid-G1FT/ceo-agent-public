"""Kernel inference authorization with synthetic Run identities and no provider calls."""

from hashlib import sha256
from uuid import uuid4

import pytest

from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt
from packages.contracts.deerflow_inference import build_inference_request, inference_policy_sha256
from scripts.master_deerflow_manifest_probe import grant
from services.control_plane.store import Store
from tests.test_deerflow_broker_accounting import history
from tests.test_deerflow_container_manifest import LINUX, capability_payload, execution_manifest, fence_for, make_task, registration
from tests.test_deerflow_worker import bridge


PROVIDER = {"provider": "deepseek", "model": "deepseek-v4-pro", "endpoint": "https://api.deepseek.com/chat/completions"}
PAST = "2000-01-01T00:00:00+00:00"


def turn_hash(run, body_sha256, *, turn=1):
    return digest(canonical({"run_id": run, "body_sha256": body_sha256,
                             "egress_policy_sha256": inference_policy_sha256(), "turn": turn}))


@pytest.fixture(autouse=True)
def isolated_sqlite(monkeypatch):
    monkeypatch.setenv("CEO_AGENT_DB_BACKEND", "sqlite")


def prepare(bridge, *, model=PROVIDER["model"], inference=PROVIDER, ordinary_grant=True,
            egress_policy=inference_policy_sha256()):
    worker, gateway, _, _, post = bridge
    manifest = execution_manifest()
    if egress_policy is not None:
        manifest["egress_policy_sha256"] = egress_policy
    declaration = {**capability_payload([LINUX]), "model": model, "execution_manifest": manifest}
    capability = post("/api/v2/host/capabilities", declaration)
    task = make_task(post)
    order = worker.claim(task["task_id"], {"identity": declaration["identity"],
                         "capability_id": capability["capability_id"], "idempotency_key": "broker-authority"})
    grant_params = {"model_name": model, "prompt_sha256": digest(order.task_input["description"]),
                    "deerflow_execution_manifest_sha256": digest(canonical(manifest))}
    grant_id = None
    if ordinary_grant:
        grant(worker.kernel, order.model_dump(mode="json"), "run", grant_params)
    if inference is not None:
        grant_id = grant(worker.kernel, order.model_dump(mode="json"), "run",
                         {**grant_params, "deerflow_inference": inference})
    owner = fence_for(order)
    host_path = f"/api/v2/host/attempts/{order.attempt_id}"
    result = worker.kernel.post(host_path + "/deerflow-dispatch", json={**owner, "model_name": model, "phase": "prepare"})
    return worker.kernel, gateway, order, manifest, owner, host_path, grant_id, result


def running(bridge, *, bind_run=True, **options):
    client, gateway, order, manifest, owner, host_path, _, prepared = prepare(bridge, **options)
    assert prepared.status_code == 200, prepared.text
    container_path = f"/api/v1/attempts/{order.attempt_id}/deerflow-container"
    intent = registration(order, manifest)
    assert client.post(container_path, json={**owner, **intent}).status_code == 200
    container_owner = {**owner, "instance_id": intent["instance_id"], "container_id": digest(order.attempt_id)}
    observed = client.post(container_path + "/observe", json={**container_owner, "state": "running",
                           "image_id": intent["image_id"], "profile_sha256": intent["profile_sha256"]})
    assert observed.status_code == 200, observed.text
    run = str(uuid4())
    if bind_run:
        bound = client.post(host_path + "/deerflow-run", json={**owner, "run_id": run})
        assert bound.status_code == 200 and bound.json()["status"] == "RUNNING", bound.text
    grant_id = prepared.json()["grant_id"]
    if manifest.get("egress_policy_sha256") == inference_policy_sha256():
        body_sha256 = sha256(build_inference_request(dispatch_prompt(order.task_input, grant_id))).hexdigest()
    else:
        body_sha256 = digest("synthetic provider body for unsupported policy")
    body = {**container_owner, "phase": "send", "run_id": run, "request_id": str(uuid4()),
            "body_sha256": body_sha256, "turn_digest": turn_hash(run, body_sha256)}
    assert gateway.calls == []
    return client, container_path + "/inference-authorize", body, order.attempt_id, grant_id


@pytest.fixture
def live(bridge):
    return running(bridge)


def authorize(case, **change):
    client, path, body, _, _ = case
    return client.post(path, json={**body, **change})


def test_prepare_accepts_exact_inference_grant_without_ordinary_grant(bridge):
    *_, grant_id, response = prepare(bridge, ordinary_grant=False)
    assert response.status_code == 200, response.text
    assert response.json()["grant_id"] == grant_id


def test_send_and_deliver_derive_fixed_destination_and_allow_exact_replay(live):
    # Deliver cannot manufacture a matching send authorization.
    assert authorize(live, phase="deliver").status_code == 409
    for phase in ("send", "send", "deliver", "deliver"):
        response = authorize(live, phase=phase)
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert receipt["decision"] == "ALLOW"
        assert {field: receipt[field] for field in PROVIDER} == PROVIDER
        assert receipt["egress_policy_sha256"] == inference_policy_sha256()
    body = live[2]
    binding, = Store().list("provider_events", "request_id", body["request_id"])
    assert {field: binding[field] for field in ("run_id", "request_id", "body_sha256", "turn_digest")} == {
        field: body[field] for field in ("run_id", "request_id", "body_sha256", "turn_digest")}
    assert binding["attempt_id"] == live[3]
    assert binding["egress_policy_sha256"] == inference_policy_sha256()
    assert not {"body", "messages", "headers", "api_key", "response"} & binding.keys()
    from services.control_plane import routing
    db = Store()
    order = db.get("host_work_orders", live[3])["order"]
    usage = routing.totals(db, order)["node_usage"]
    assert usage["requests"] == 1 and usage["tokens"] > 0


def test_text_preflight_cannot_spend_a_node_call_or_authorize_delivery(live):
    from services.control_plane import routing
    db = Store()
    order = db.get("host_work_orders", live[3])["order"]
    for _ in range(2):
        before = authorize(live, preflight=True)
        assert before.status_code == 200 and before.json()["decision"] == "CHECKED"
    assert not db.list("provider_events", "attempt_id", live[3])
    assert routing.totals(db, order)["node_usage"] == {"requests": 0, "tokens": 0}
    assert authorize(live, phase="deliver", preflight=True).status_code == 422
    assert authorize(live, phase="deliver").status_code == 409
    assert authorize(live).json()["decision"] == "ALLOW"
    assert routing.totals(db, order)["node_usage"]["requests"] == 1


@pytest.mark.parametrize("stop_before_mark", [False, True])
def test_missing_book_cannot_reopen_a_sent_text_request(live, history, tmp_path, monkeypatch, stop_before_mark):
    from adapters.executors.deerflow import provider_broker
    from adapters.executors.deerflow.container_profile import ContainerProfile
    from adapters.executors.kimi_code import provider
    from services.control_plane import meter, routing
    from tests.test_deerflow_broker_accounting import write_book
    from tests.test_deerflow_provider_broker import FakeRuntime, SyntheticSender

    client, _, body, aid, grant_id = live
    db = Store()
    order = db.get("host_work_orders", aid)["order"]
    manifest = order["task_input"]["deerflow_execution_manifest"]["snapshot"]
    profile = ContainerProfile(manifest["image_id"], aid, body["instance_id"])
    directory = tmp_path / "isolated-runtime"
    directory.mkdir()
    runtime = FakeRuntime(directory, profile)
    runtime.container_id = body["container_id"]
    sender = SyntheticSender(provider_broker)
    sender.body = RuntimeError("lost response")
    broker = provider_broker.HostTextBroker(client, order, runtime, sender)
    args = (body["run_id"], body["request_id"], digest(dispatch_prompt(order["task_input"], grant_id)))
    if stop_before_mark:
        def interrupt(receipt_id, binding, *, authorize):
            authorize()
            raise RuntimeError("interrupted before recording the send")
        with monkeypatch.context() as fault:
            fault.setattr(provider, "begin_broker_send", interrupt)
            with pytest.raises(provider_broker.BrokerError):
                broker.complete(*args)
        record = provider.project_broker_record(body["request_id"])
        assert record["broker_send_state"] == "RESERVED" and not sender.requests
        assert routing.totals(db, order)["node_usage"]["requests"] == 1
    with pytest.raises(provider_broker.BrokerError):
        broker.complete(*args)
    assert len(sender.requests) == 1
    usage = routing.totals(db, order)["node_usage"]
    assert usage["requests"] == 1 and usage["tokens"] > 0
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        meter.reconcile_deerflow(db, aid, body["request_id"])
    assert routing.totals(db, order)["node_usage"] == usage
    # Simulate a stale restore with a separate pair of synthetic books. Keep the original intact.
    restored = tmp_path / "restored"
    (restored / "data").mkdir(parents=True)
    main = restored / "data" / "real-usage-ledger.json"
    write_book(main)
    write_book(main.with_name(history.name))
    monkeypatch.setattr(provider, "ROOT", restored)
    monkeypatch.setenv("CEO_AGENT_LEDGER", str(main))
    with pytest.raises(provider_broker.BrokerError):
        broker.complete(*args)
    assert len(sender.requests) == 1 and provider.load_ledger()["request_count"] == 0
    assert routing.totals(db, order)["node_usage"] == usage


def test_inference_rejects_before_kernel_binds_initial_run(bridge):
    case = running(bridge, bind_run=False)
    db = Store()
    run_before = db.get("attempts", case[3]).get("deerflow_run_id")
    assert run_before is None
    assert authorize(case).status_code == 409
    assert not db.get("attempts", case[3]).get("deerflow_run_id")
    assert db.list("provider_events", "request_id", case[2]["request_id"]) == []


@pytest.mark.parametrize("tamper", ["container", "instance", "fence", "lease", "run", "state", "manifest"])
def test_inference_rejects_identity_or_execution_mismatch(live, tamper):
    _, _, _, attempt_id, _ = live
    db = Store()
    if tamper in ("state", "manifest"):
        container = db.get("attempts", attempt_id)["deerflow_container"]
        field, value = ("state", "CREATED") if tamper == "state" else ("execution_manifest_sha256", "e" * 64)
        db.update("attempts", attempt_id, {"deerflow_container": {**container, field: value}})
        changes = {}
    else:
        changes = {"container": {"container_id": "e" * 64}, "instance": {"instance_id": str(uuid4())},
                   "fence": {"fencing_token": "stale"}, "lease": {"lease_id": "stale"},
                   "run": {"run_id": str(uuid4())}}[tamper]
    assert authorize(live, **changes).status_code == 409


@pytest.mark.parametrize("options", [{"inference": None}, {"model": "fixture"},
                                    {"inference": {**PROVIDER, "endpoint": "https://example.invalid/chat/completions"}}])
def test_inference_rejects_unapproved_destination_or_prepared_model(bridge, options):
    assert authorize(running(bridge, **options)).status_code == 403


@pytest.mark.parametrize("egress_policy", [None, digest("unknown synthetic policy")], ids=["missing", "unknown"])
def test_exact_inference_grant_requires_the_supported_egress_policy(bridge, egress_policy):
    case = running(bridge, ordinary_grant=False, egress_policy=egress_policy)
    assert authorize(case).status_code == 403
    assert Store().list("provider_events", "request_id", case[2]["request_id"]) == []


def test_changed_frozen_egress_policy_blocks_delivery_and_new_send(live):
    assert authorize(live).status_code == 200
    _, _, body, attempt_id, _ = live
    db = Store()
    binding = db.list("provider_events", "request_id", body["request_id"])
    order = db.get("host_work_orders", attempt_id)["order"]
    pin = order["task_input"]["deerflow_execution_manifest"]
    snapshot = {**pin["snapshot"], "egress_policy_sha256": digest("changed synthetic policy")}
    order["task_input"]["deerflow_execution_manifest"] = {"snapshot": snapshot, "sha256": digest(canonical(snapshot))}
    db.update("host_work_orders", attempt_id, {"order": order})

    assert authorize(live, phase="deliver").status_code == 409
    new_request = str(uuid4())
    assert authorize(live, request_id=new_request, turn_digest=digest("second synthetic turn")).status_code == 409
    assert db.list("provider_events", "request_id", new_request) == []
    assert db.list("provider_events", "request_id", body["request_id"]) == binding


def test_later_inference_grant_cannot_replace_prepared_ordinary_grant(bridge):
    case = running(bridge, inference=None)
    client, _, owner, attempt_id, original_grant = case
    order = Store().get("host_work_orders", attempt_id)["order"]
    task_input = order["task_input"]
    newer = grant(client, order, "run", {"model_name": PROVIDER["model"],
                  "prompt_sha256": digest(task_input["description"]),
                  "deerflow_execution_manifest_sha256": task_input["deerflow_execution_manifest"]["sha256"],
                  "deerflow_inference": PROVIDER})
    assert newer != original_grant
    replay = client.post(f"/api/v2/host/attempts/{attempt_id}/deerflow-dispatch", json={
        **{key: owner[key] for key in ("identity", "lease_id", "fencing_token")},
        "model_name": PROVIDER["model"], "phase": "execute"})
    assert replay.status_code == 200 and replay.json()["grant_id"] == original_grant, replay.text
    assert authorize(case).status_code == 403


@pytest.mark.parametrize("lost, code", [("revoked", 403), ("grant_expired", 403), ("lease_expired", 403), ("deadline", 409)])
def test_send_replay_and_deliver_revalidate_live_authority(live, lost, code):
    _, _, _, attempt_id, grant_id = live
    assert authorize(live).status_code == 200
    db = Store()
    if lost == "revoked":
        db.update("policy_grants", grant_id, {"status": "REVOKED"})
    elif lost == "grant_expired":
        db.update("policy_grants", grant_id, {"expires_at": PAST})
    elif lost == "lease_expired":
        db.update("attempts", attempt_id, {"lease_expires_at": PAST})
    else:
        old = db.get("attempts", attempt_id)["dedicated_deadline"]
        db.update("attempts", attempt_id, {"dedicated_deadline": {**old, "deadline_at": PAST}})
    assert authorize(live).status_code == code
    assert authorize(live, phase="deliver").status_code == code


def test_same_turn_binds_one_request_and_one_body(live):
    assert authorize(live).status_code == 200
    assert authorize(live, request_id=str(uuid4())).status_code == 409
    assert authorize(live, body_sha256=digest("changed inference body")).status_code == 409
    assert authorize(live, turn_digest=digest("different trusted turn")).status_code == 409
    assert authorize(live, phase="deliver").status_code == 200


def test_first_send_cannot_bind_a_self_consistent_forged_body(live):
    body = live[2]
    forged_body = sha256(build_inference_request("A different synthetic prompt.")).hexdigest()
    assert authorize(live, body_sha256=forged_body, turn_digest=turn_hash(body["run_id"], forged_body)).status_code == 409
    assert Store().list("provider_events", "request_id", body["request_id"]) == []
    assert authorize(live).status_code == 200


def test_correct_body_cannot_open_a_second_turn(live):
    body = live[2]
    assert authorize(live).status_code == 200
    db = Store()
    binding = db.list("provider_events", "request_id", body["request_id"])
    second_request = str(uuid4())
    second_turn = turn_hash(body["run_id"], body["body_sha256"], turn=2)
    assert authorize(live, request_id=second_request, turn_digest=second_turn).status_code == 409
    assert db.list("provider_events", "request_id", second_request) == []
    assert db.list("provider_events", "request_id", body["request_id"]) == binding


def test_request_id_cannot_move_to_a_different_current_run(live):
    _, _, body, attempt_id, _ = live
    assert authorize(live).status_code == 200
    child = str(uuid4())
    Store().update("attempts", attempt_id, {"deerflow_current_run_id": child})
    assert authorize(live).status_code == 409
    child_turn = turn_hash(child, body["body_sha256"])
    assert authorize(live, run_id=child, turn_digest=child_turn).status_code == 409
    assert authorize(live, run_id=child, turn_digest=child_turn, request_id=str(uuid4())).status_code == 200


def test_request_id_cannot_move_across_attempts(live, bridge):
    assert authorize(live).status_code == 200
    other = running(bridge)
    assert authorize(other, request_id=live[2]["request_id"]).status_code == 409
    assert authorize(other).status_code == 200


@pytest.mark.parametrize("change", [{"endpoint": "https://example.invalid"}, {"headers": {}}, {"model": "fixture"},
                                    {"body": "unexpected raw request"}, {"phase": "skip"}, {"request_id": "not-a-uuid"},
                                    {"request_id": "AAAAAAAA-0000-4000-8000-000000000000"},
                                    {"run_id": "aaaaaaaa000040008000000000000000"},
                                    {"run_id": "BAD"}, {"body_sha256": "A" * 64}, {"turn_digest": "bad"}])
def test_inference_api_only_accepts_fixed_digest_contract(live, change):
    assert authorize(live, **change).status_code == 422
