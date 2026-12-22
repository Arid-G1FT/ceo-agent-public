from base64 import b64encode
from dataclasses import replace
import json
from uuid import uuid4

import pytest

import adapters.executors.deerflow.container_threads as transport
from adapters.executors.deerflow.container_profile import ContainerProfile
from adapters.executors.deerflow.container_runtime import ContainerRuntime, ContainerRuntimeError
from packages.contracts.deerflow_context import canonical, digest
from scripts.master_deerflow_manifest_probe import grant
from services.control_plane.store import Store
from tests.test_deerflow_container_manifest import execution_manifest, registration
from tests.test_deerflow_worker import bridge


class FakeRuntime(ContainerRuntime):
    def __init__(self, *responses, profile=None, container_id=None):
        self.responses = iter(responses)
        self.requests = []
        self.profile = profile
        self.container_id = container_id
        self.state = "running"
        self.intent_verified = True
        self.checks = []

    def _require_intent(self):
        self.checks.append("intent")
        if not self.intent_verified:
            raise ContainerRuntimeError("Missing persisted intent")

    def _container(self):
        self.checks.append("inspect")
        return self.container_id, {"State": {"Status": self.state, "Running": self.state == "running"}}

    def request(self, method, path, headers, body):
        self.requests.append((method, path, headers, body))
        return next(self.responses)


def reply(status, body=b""):
    return {"status": status, "headers": {}, "body_base64": b64encode(body).decode("ascii")}


def json_reply(document, status=200):
    return reply(status, json.dumps(document).encode())


class GatewayRuntime(FakeRuntime):
    def __init__(self, profile, container_id, gateway, writer_binding):
        super().__init__(profile=profile, container_id=container_id)
        self.gateway = gateway
        self.writer_binding = writer_binding

    def request(self, method, path, headers, body):
        self.requests.append((method, path, headers, body))
        attempt = self.profile.attempt_id
        thread = f"/api/threads/{attempt}"
        marker = {"ceo_agent_attempt_id": attempt}
        receipt = {"thread_id": attempt, "metadata": marker, "created_at": "synthetic"}
        if (method, path) == ("GET", "/api/ceo-agent/output-binding"):
            return json_reply(self.writer_binding)
        if (method, path) == ("POST", "/api/threads"):
            self.gateway.create(attempt)
            return json_reply(receipt, 201)
        if (method, path) == ("GET", thread):
            return json_reply(receipt)
        if (method, path) == ("POST", thread + "/runs"):
            run = self.gateway.submit_run(attempt, body["input"]["messages"][0]["content"],
                                          body["config"]["configurable"]["model_name"])
            return json_reply({**run, "metadata": marker}, 201)
        if (method, path) == ("GET", f"{thread}/runs/{self.gateway.run_id}"):
            return json_reply({**self.gateway.get_run(attempt, self.gateway.run_id), "metadata": marker})
        return json_reply(self.gateway._request(method, path))


def attach_owned_transport(worker, gateway, order, writer_binding=None):
    record = Store().get("attempts", order.attempt_id)["deerflow_container"]
    profile = ContainerProfile(record["image_id"], order.attempt_id, record["instance_id"])
    runtime = GatewayRuntime(profile, record["container_id"], gateway, writer_binding)
    worker.gateway = transport.ContainerThreads(runtime)
    return runtime


def test_container_threads_reuses_thread_and_idempotent_run_wire_contract():
    attempt, run = str(uuid4()), str(uuid4())
    marker = {"ceo_agent_attempt_id": attempt}
    thread = {"thread_id": attempt, "metadata": marker, "created_at": "synthetic"}
    accepted = {**thread, "run_id": run, "status": "running", "llm_call_count": 0,
                "total_input_tokens": 0, "total_output_tokens": 0, "total_tokens": 0}
    runtime = FakeRuntime(json_reply(thread, 201), json_reply(thread), json_reply(accepted, 201))
    threads = transport.ContainerThreads(runtime)
    assert threads.create(attempt) == {"thread_id": attempt, "created_at": "synthetic"}
    assert threads.submit_run(attempt, "safe fixture", "fixture")["run_id"] == run
    create, get, submit = runtime.requests
    assert create == ("POST", "/api/threads", {"Content-Type": "application/json"},
                      {"thread_id": attempt, "metadata": marker})
    assert get == ("GET", f"/api/threads/{attempt}", {"Content-Type": "application/json"}, None)
    assert submit[:3] == ("POST", f"/api/threads/{attempt}/runs",
                         {"Content-Type": "application/json", "Idempotency-Key": attempt})
    assert submit[3]["metadata"] == marker
    assert submit[3]["config"] == {"configurable": {"model_name": "fixture"}}


def test_container_threads_rejects_foreign_thread_before_run_submission():
    attempt, foreign = str(uuid4()), str(uuid4())
    runtime = FakeRuntime(json_reply({"thread_id": foreign, "metadata": {"ceo_agent_attempt_id": foreign},
                                      "created_at": "synthetic"}))
    with pytest.raises(ValueError, match="thread receipt"):
        transport.ContainerThreads(runtime).submit_run(attempt, "safe fixture", "fixture")
    assert len(runtime.requests) == 1 and runtime.requests[0][:2] == ("GET", f"/api/threads/{attempt}")


def test_container_threads_rejects_redirect_without_a_second_request():
    runtime = FakeRuntime({"status": 302, "headers": {"location": "http://example.invalid"}, "body_base64": ""})
    with pytest.raises(RuntimeError, match="DeerFlow HTTP 302"):
        transport.ContainerThreads(runtime)._request("GET", "/health")
    assert len(runtime.requests) == 1


@pytest.mark.parametrize("status", [202, 204])
def test_container_threads_status_only_accepts_original_cancel_codes(status):
    runtime = FakeRuntime(reply(status))
    assert transport.ContainerThreads(runtime)._request("POST", "/cancel", status_only=True) == status


def test_container_threads_status_only_rejects_ordinary_success_code():
    runtime = FakeRuntime(json_reply({"status": "synthetic"}))
    with pytest.raises(RuntimeError, match="DeerFlow HTTP 200"):
        transport.ContainerThreads(runtime)._request("POST", "/cancel", status_only=True)


def test_container_threads_keeps_decoded_json_and_artifact_byte_limits(monkeypatch):
    monkeypatch.setattr(transport, "MAX_JSON_RESPONSE_BYTES", 4)
    runtime = FakeRuntime(reply(200, b"true"), reply(200, b" true"), reply(200, b"12345"), reply(200, b"12345"))
    threads = transport.ContainerThreads(runtime)
    assert threads._request("GET", "/health") is True
    with pytest.raises(ValueError, match="transport byte limit"):
        threads._request("GET", "/health")
    assert threads._request("GET", "/artifact", byte_limit=5) == b"12345"
    with pytest.raises(ValueError, match="recorded byte length"):
        threads._request("GET", "/artifact", byte_limit=4)


def test_container_threads_strictly_decodes_bridge_bytes():
    runtime = FakeRuntime({"status": 200, "headers": {}, "body_base64": "dHJ1ZQ==!"})
    with pytest.raises(ValueError):
        transport.ContainerThreads(runtime)._request("GET", "/health")


def output_case(bridge, *, linux=True, files=True):
    worker, gateway, _, _, post = bridge
    capability = "deerflow.dedicated_linux_container" if linux else "deerflow.dedicated_windows_job"
    manifest = execution_manifest() if linux else None
    release = {"execution_manifest": manifest} if linux else {}
    identity = {"harness": "test", "agent_id": "bounded-file-worker", "provider_session_id": str(uuid4())}
    cap = post("/api/v2/host/capabilities", {"identity": identity, "model": "fixture",
        "tools": ["write_approved_file", "present_files", capability],
        "sessions": "UNVERIFIED", "subagents": "UNAVAILABLE", "cancel": "UNVERIFIED", "resume": "UNVERIFIED",
        "events": "UNVERIFIED", "workspace": "synthetic", "permission_coverage": "PARTIAL",
        "permission_gaps": ["fixture only"], "source_refs": ["test_deerflow_container_threads.py"], **release})
    project = post("/api/v1/projects", {"title": "Fixture writer", "goal": "local output"})
    sizes = {"brief.md": 512, "sales.csv": 128}
    output = {"deerflow_output_files": list(sizes), "deerflow_output_limits": sizes} if files else {}
    task, = post(f"/api/v1/projects/{project['project_id']}/plan", {"tasks": [
        {"title": "write", "description": "synthetic files", "permissions": ["deerflow"],
         "deerflow_context": "work-order/v1", **output},
    ]})["tasks"]
    order = worker.claim(task["task_id"], {"identity": identity, "idempotency_key": "fixture-writer",
                                         "capability_id": cap["capability_id"]})
    context = order.task_input["deerflow_context"]
    approval = ({"deerflow_execution_manifest_sha256": order.task_input["deerflow_execution_manifest"]["sha256"]}
                if linux else {})
    grant_id = grant(worker.kernel, order.model_dump(mode="json"), "run", {
        "model_name": "fixture", "prompt_sha256": digest("synthetic files"),
        "deerflow_context_version": "work-order/v1", "deerflow_context_sha256": context["sha256"],
        **output, **approval,
    })
    attempt = order.attempt_id
    fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
    dispatch = post(f"/api/v2/host/attempts/{attempt}/deerflow-dispatch",
                    {**fence, "model_name": "fixture", "phase": "prepare"})
    expected = {"attempt_id": attempt, "grant_id": grant_id,
                "files_sha256": digest(canonical(context["snapshot"].get("output_policy", {}))),
                "input_sha256": dispatch["input_sha256"]}
    if linux:
        prefix = f"/api/v1/attempts/{attempt}/deerflow-container"
        intent = registration(order, manifest)
        binding = {key: intent[key] for key in ("instance_id", "image_id", "profile_sha256")}
        post(prefix, {**fence, **intent})
        record = post(prefix + "/observe", {**fence, **binding, "container_id": "d" * 64, "state": "running"})
        expected.update(instance_id=record["instance_id"], container_id=record["container_id"])
    else:
        job = post(f"/api/v1/attempts/{attempt}/deerflow-job", {**fence, "job_id": str(uuid4())})
        expected.update(job_id=job["job_id"])
    return worker, gateway, order, expected


@pytest.mark.parametrize("linux", [True, False], ids=["linux", "windows"])
def test_worker_starts_with_exact_owned_writer_binding(bridge, monkeypatch, linux):
    worker, gateway, order, expected = output_case(bridge, linux=linux)
    if linux:
        runtime = attach_owned_transport(worker, gateway, order, expected)
    else:
        monkeypatch.setattr(gateway, "writer_binding", lambda attempt: expected, raising=False)
    started = worker.start(order)
    assert started["run_id"] == gateway.run_id
    assert [call[0] for call in gateway.calls] == ["create", "run"]
    if linux:
        assert runtime.checks == ["intent", "inspect"]


@pytest.mark.parametrize("field", [
    "attempt_id", "grant_id", "instance_id", "container_id", "files_sha256", "input_sha256",
])
def test_worker_refuses_foreign_linux_writer_binding(bridge, field):
    worker, gateway, order, expected = output_case(bridge)
    replacement = "e" * 64 if field.endswith("sha256") or field == "container_id" else str(uuid4())
    runtime = attach_owned_transport(worker, gateway, order, {**expected, field: replacement})
    with pytest.raises(PermissionError, match="dedicated"):
        worker.start(order)
    assert gateway.calls == []
    assert runtime.checks == ["intent", "inspect"]
    assert len(runtime.requests) == 1 and runtime.requests[0][:2] == ("GET", "/api/ceo-agent/output-binding")


@pytest.mark.parametrize(("field", "replacement"), [
    ("attempt_id", "foreign"),
    ("grant_id", "foreign"),
    ("scope", "foreign"),
    ("instance_id", "not-a-uuid"),
    ("container_id", "d" * 12),
    ("container_id", None),
])
def test_worker_refuses_unusable_linux_registration_before_gateway_read(bridge, field, replacement):
    worker, gateway, order, expected = output_case(bridge)
    runtime = attach_owned_transport(worker, gateway, order, expected)
    db = Store()
    container = db.get("attempts", order.attempt_id)["deerflow_container"]
    db.update("attempts", order.attempt_id, {"deerflow_container": {**container, field: replacement}})
    with pytest.raises(PermissionError, match="dedicated"):
        worker.start(order)
    assert gateway.calls == []
    assert runtime.requests == []


@pytest.mark.parametrize("files", [True, False], ids=["files", "no-files"])
def test_ownership_rejects_plain_gateway_even_with_exact_binding(bridge, monkeypatch, files):
    worker, gateway, order, expected = output_case(bridge, files=files)
    monkeypatch.setattr(gateway, "writer_binding", lambda attempt: expected, raising=False)
    with pytest.raises(PermissionError, match="dedicated"):
        worker.start(order)
    assert gateway.calls == []


def test_ownership_accepts_owned_running_container_without_output_limits(bridge):
    worker, gateway, order, _ = output_case(bridge, files=False)
    runtime = attach_owned_transport(worker, gateway, order)
    assert worker.start(order)["run_id"] == gateway.run_id
    assert runtime.checks == ["intent", "inspect"]
    assert all(path != "/api/ceo-agent/output-binding" for _, path, _, _ in runtime.requests)


@pytest.mark.parametrize("field", ["attempt_id", "instance_id", "container_id", "image_id", "profile", "state", "intent"])
def test_ownership_rejects_wrong_runtime_before_gateway_requests(bridge, field):
    worker, gateway, order, expected = output_case(bridge)
    runtime = attach_owned_transport(worker, gateway, order, expected)
    if field in ("attempt_id", "instance_id"):
        runtime.profile = replace(runtime.profile, **{field: str(uuid4())})
    elif field == "image_id":
        runtime.profile = replace(runtime.profile, image_id="sha256:" + "e" * 64)
    elif field == "profile":
        runtime.profile = replace(runtime.profile, image_env=("LANG=C.UTF-8",))
    elif field == "container_id":
        runtime.container_id = "e" * 64
    elif field == "state":
        runtime.state = "created"
    else:
        runtime.intent_verified = False
    with pytest.raises((PermissionError, ContainerRuntimeError)):
        worker.start(order)
    assert runtime.checks and runtime.checks[0] == "intent"
    assert runtime.requests == [] and gateway.calls == []
