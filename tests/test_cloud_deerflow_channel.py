"""The authenticated operator pipe must preserve real Kernel checks and PostgreSQL state."""
import asyncio
from base64 import b64decode, b64encode
from datetime import datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from services.control_plane.main import create_app
from services.control_plane.store import Store
from test_cloud_business_store import database_cluster, postgres
from v2_kernel.test_host import capability, identity


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def modules():
    loaded = []
    try:
        for name in ("deerflow_operator", "deerflow_channel"):
            spec = spec_from_file_location(name, ROOT / "deploy/cloud-business" / (name + ".py"))
            module = module_from_spec(spec)
            sys.modules[name] = module
            loaded.append(name)
            spec.loader.exec_module(module)
        yield sys.modules["deerflow_operator"], sys.modules["deerflow_channel"]
    finally:
        for name in loaded:
            sys.modules.pop(name, None)


def frame(seq, method, path, body=None):
    return {"seq": seq, "method": method, "path": path,
            "body_base64": None if body is None else b64encode(json.dumps(body).encode()).decode()}


def unpack(result):
    return json.loads(b64decode(result["body_base64"], validate=True))


def test_operator_pipe_claim_persists_and_forbidden_request_does_not_mutate(postgres, modules, tmp_path, monkeypatch):
    operator, channel = modules
    monkeypatch.setenv("CEO_AGENT_ARTIFACTS", str(tmp_path / "artifacts"))
    with postgres():
        # The trusted operator prepares the task and capability before signing a scope.
        api = TestClient(create_app())  # No lifespan: do not start schedules or recover another worker.
        cap = capability(api)
        project = api.post("/api/v1/projects", json={"title": "Scoped pipe", "goal": "Synthetic scope check"}).json()
        task = api.post(f"/api/v1/projects/{project['project_id']}/plan", json={}).json()["tasks"][0]
        scope = operator.OperatorScope(project_id=project["project_id"], task_id=task["task_id"],
            identity=identity(), role="worker", expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            max_requests=16, claim_key="pipe-claim")
        requests = channel.OperatorChannel(scope, Store())
        claim = {"identity": identity(), "capability_id": cap["capability_id"], "idempotency_key": "pipe-claim"}
        result = asyncio.run(requests.request(frame(1, "POST", f"/api/v2/host/tasks/{task['task_id']}/claim", claim)))
        assert result["status"] == 201, result
        order = unpack(result)
        assert order["task_id"] == task["task_id"] and order["identity"] == identity()
        denied = asyncio.run(requests.request(frame(2, "POST", "/api/v1/projects", {"title": "forbidden"})))
        assert denied["status"] == 403
        assert len(Store().list("projects")) == 1
        status = asyncio.run(requests.request(frame(3, "GET", "/api/v1/system/status")))
        assert set(unpack(status)) == {"execution_enabled"}
    with postgres():
        assert Store().get("attempts", order["attempt_id"])["host_identity"] == identity()
        assert Store().get("host_work_orders", order["attempt_id"])["claim_key"] == "pipe-claim"


@pytest.mark.parametrize("change", ["scope", "seq", "query", "body", "duplicate"])
def test_channel_rejects_ambiguous_frames_before_store(modules, change):
    operator, channel = modules
    class Unreadable:
        def get(self, *args):
            pytest.fail("invalid frame reached Store")
    scope = operator.OperatorScope(project_id="00000000-0000-4000-8000-000000000001",
        task_id="00000000-0000-4000-8000-000000000002", identity=identity(), role="worker",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2), max_requests=8, claim_key="fixed")
    requests = channel.OperatorChannel(scope, Unreadable())
    request = frame(1, "GET", "/api/v1/system/status")
    if change == "scope": request["scope"] = {"role": "admin"}
    elif change == "seq": request["seq"] = True
    elif change == "query": request["path"] += "?expand=credentials"
    elif change == "body": request["body_base64"] = "invalid base64"
    else:
        raw = b'{"seq":1,"seq":2,"method":"GET","path":"/api/v1/system/status","body_base64":null}\n'
        with pytest.raises(ValueError): channel.decode_frame(raw)
        return
    with pytest.raises((ValueError, operator.OperatorRequestDenied)):
        asyncio.run(requests.request(request))


def test_reviewer_projection_never_contains_worker_fences_or_storage_paths(modules):
    _, channel = modules
    record = {"attempt_id": "test", "status": "SUBMITTED", "artifact_ids": ["artifact"],
              "evidence_ids": ["evidence"], "lease_id": "active lease", "fencing_token": "active fence",
              "host_identity": {"agent_id": "worker"}, "storage_path": "/private/location", "unknown_future": "secret",
              "deerflow_report_slots": [{"request_id": "worker-only-slot"}]}
    projected = channel.review_projection("/api/v1/attempts/test", record)
    assert projected == {"attempt_id": "test", "status": "SUBMITTED", "artifact_ids": ["artifact"], "evidence_ids": ["evidence"]}


def test_windows_transport_preserves_loopback_worker_contract_and_has_no_automatic_retry():
    from adapters.executors.deerflow.cloud_channel import OperatorTransport
    sent = []
    def exchange(request):
        sent.append(request)
        return {"seq": request["seq"], "status": 200, "content_type": "application/json",
                "body_base64": b64encode(b'{"execution_enabled":true}').decode()}
    with httpx.Client(transport=OperatorTransport(exchange), base_url="http://127.0.0.1") as client:
        assert client.get("/api/v1/system/status").json() == {"execution_enabled": True}
        with pytest.raises(ValueError): client.get("https://example.org/")
        with pytest.raises(ValueError): client.get("/api/v1/system/status?extra=1")
    assert len(sent) == 1 and sent[0]["seq"] == 1
    count = []
    def failed(request):
        count.append(request)
        raise OSError("transport disconnected")
    with httpx.Client(transport=OperatorTransport(failed), base_url="http://127.0.0.1") as client:
        with pytest.raises(OSError): client.post("/api/v2/host/results", json={"fixture": True})
        with pytest.raises(OSError): client.post("/api/v2/host/results", json={"fixture": True})
    assert len(count) == 1  # A broken session cannot replay an ambiguous write.


@pytest.mark.parametrize("change", ["seq", "status", "extra", "body", "size"])
def test_windows_transport_rejects_unbound_or_oversized_reply(change):
    from adapters.executors.deerflow.cloud_channel import OperatorTransport
    def exchange(request):
        response = {"seq": request["seq"], "status": 200, "content_type": "application/json", "body_base64": "e30="}
        if change == "seq": response["seq"] += 1
        elif change == "status": response["status"] = True
        elif change == "extra": response["headers"] = {"Set-Cookie": "not forwarded"}
        elif change == "body": response["body_base64"] = "invalid"
        else: response["body_base64"] = "A" * (4 * 1024 * 1024)
        return response
    with httpx.Client(transport=OperatorTransport(exchange), base_url="http://127.0.0.1") as client:
        with pytest.raises(ValueError): client.get("/api/v1/system/status")


def test_cancelled_inflight_write_closes_both_channel_and_transport(modules):
    from adapters.executors.deerflow.cloud_channel import OperatorTransport
    operator, channel = modules
    scope = operator.OperatorScope(project_id="00000000-0000-4000-8000-000000000001",
        task_id="00000000-0000-4000-8000-000000000002", identity=identity(), role="worker",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2), max_requests=8, claim_key="fixed")
    requests = channel.OperatorChannel(scope, object())
    async def cancelled():
        entered = asyncio.Event()
        async def pending(scope, receive, send):
            entered.set()
            await asyncio.Future()
        requests.app = pending
        task = asyncio.create_task(requests.request(frame(1, "GET", "/api/v1/system/status")))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert requests.closed
        with pytest.raises(ValueError): await requests.request(frame(2, "GET", "/api/v1/system/status"))
    asyncio.run(cancelled())
    calls = []
    def interrupted(request):
        calls.append(request)
        raise KeyboardInterrupt()
    transport = OperatorTransport(interrupted)
    with httpx.Client(transport=transport, base_url="http://127.0.0.1") as client:
        with pytest.raises(KeyboardInterrupt): client.get("/api/v1/system/status")
        assert transport.broken
        with pytest.raises(OSError): client.get("/api/v1/system/status")
    assert len(calls) == 1


def test_channel_honors_original_monotonic_scope_deadline(modules):
    from time import monotonic
    operator, channel = modules
    scope = operator.OperatorScope(project_id="00000000-0000-4000-8000-000000000001",
        task_id="00000000-0000-4000-8000-000000000002", identity=identity(), role="worker",
        expires_at=datetime.now(timezone.utc) + timedelta(days=1), max_requests=8, claim_key="fixed")
    requests = channel.OperatorChannel(scope, object())
    async def slow(scope, receive, send):
        await asyncio.sleep(0.2)
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b'{"execution_enabled":true}'})
    requests.app = slow
    requests.gate._deadline = monotonic() + 0.05
    with pytest.raises(OSError):
        asyncio.run(requests.request(frame(1, "GET", "/api/v1/system/status")))
    assert requests.closed


def test_review_projection_includes_bound_evidence_and_rejects_foreign_records(modules):
    _, channel = modules
    record = {"attempt_id": "attempt", "task_id": "task", "status": "SUBMITTED", "artifact_ids": ["artifact"],
              "evidence_ids": ["evidence"], "evidence": [{"evidence_id": "evidence", "attempt_id": "attempt",
                  "task_id": "task", "artifact_id": "artifact", "statement": "Read the actual artifact", "extra": "hidden"}]}
    actual = channel.review_projection("/api/v1/attempts/attempt", record)
    assert actual["evidence"] == [{"evidence_id": "evidence", "artifact_id": "artifact", "statement": "Read the actual artifact"}]
    for key in ("attempt_id", "task_id", "artifact_id", "evidence_id"):
        old = record["evidence"][0][key]
        record["evidence"][0][key] = "foreign"
        with pytest.raises(ValueError): channel.review_projection("/api/v1/attempts/attempt", record)
        record["evidence"][0][key] = old


def test_final_response_is_bounded_after_projection_encoding(modules):
    operator, channel = modules
    scope = operator.OperatorScope(project_id="00000000-0000-4000-8000-000000000001",
        task_id="00000000-0000-4000-8000-000000000002", identity=identity(), role="worker",
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2), max_requests=8, claim_key="fixed")
    requests = channel.OperatorChannel(scope, object())
    with pytest.raises(ValueError): requests._reply(200, b"x" * (channel.MAX_RESPONSE + 1))
