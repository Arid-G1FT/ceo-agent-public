"""Host Broker delivery against synthetic Kernel, transport and project books."""

from base64 import b64encode
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from time import monotonic
from traceback import format_exception
from types import SimpleNamespace
from uuid import uuid4

import pytest

from adapters.executors.deerflow.container_profile import ContainerProfile
from adapters.executors.kimi_code import provider
from packages.contracts.deerflow_context import canonical, digest, dispatch_prompt, freeze_execution_manifest
from packages.contracts.deerflow_inference import (
    build_inference_request, inference_policy, inference_policy_sha256, inference_turn_digest,
)
from packages.contracts.v2 import WorkOrder
from tests.test_deerflow_broker_accounting import ATTEMPT, REQUEST, history
from tests.test_deerflow_container_manifest import execution_manifest


PROMPT = "Summarize the synthetic project using the approved note."
CONTENT = "Synthetic project summary."
CANARY = "sk-broker-test-canary-653a204bd2d1"
PROVIDER_USAGE = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}


def completion(*, text=CONTENT, usage=PROVIDER_USAGE):
    result = {"id": "chatcmpl-synthetic-broker", "object": "chat.completion", "created": 1,
              "model": inference_policy()["model"], "choices": [{"index": 0, "finish_reason": "stop",
              "message": {"role": "assistant", "content": text}}]}
    if usage is not None:
        result["usage"] = usage
    return canonical(result).encode("utf-8")


def reply(status_code, document):
    return SimpleNamespace(status_code=status_code, is_success=200 <= status_code < 300,
                           json=lambda: deepcopy(document))


class FakeRuntime:
    def __init__(self, directory, profile):
        self.directory = directory
        self.profile = profile
        self.container_id = "d" * 64
        self.deadline = monotonic() + 45
        self.starts = 0

    def start(self):
        self.starts += 1
        return self.container_id


class FakeKernel:
    def __init__(self, order, attempt, body):
        self.attempt = attempt
        self.fence = order.model_dump(mode="json", include={"identity", "lease_id", "fencing_token"})
        self.body_hash = sha256(body).hexdigest()
        self.path = f"/api/v1/attempts/{order.attempt_id}"
        self.phases = []
        self.requests_at_authorization = []
        self.deny_send_at = None
        self.deny_delivery = False
        self.active_request = None

    def get(self, path, *, follow_redirects=False):
        assert follow_redirects is False
        if path == "/api/v1/system/status":
            return reply(200, {"execution_enabled": True})
        assert path == self.path
        return reply(200, self.attempt)

    def post(self, path, *, json, follow_redirects=False):
        assert path == self.path + "/deerflow-container/inference-authorize"
        assert follow_redirects is False
        phase, run, request_id = (json[key] for key in ("phase", "run_id", "request_id"))
        container = self.attempt["deerflow_container"]
        assert phase in ("send", "deliver") and run == self.attempt["deerflow_run_id"]
        preflight = json.get("preflight", False)
        assert type(preflight) is bool and (not preflight or phase == "send")
        assert json == {**self.fence, "instance_id": container["instance_id"], "container_id": container["container_id"],
                        "phase": phase, "run_id": run, "request_id": request_id, "body_sha256": self.body_hash,
                        **({"preflight": True} if preflight else {}),
                        "turn_digest": inference_turn_digest(run, self.body_hash)}
        self.phases.append(phase)
        self.requests_at_authorization.append(provider.load_ledger()["request_count"])
        if ((phase == "send" and self.phases.count("send") == self.deny_send_at)
                or (phase == "deliver" and self.deny_delivery)):
            return reply(403, {"detail": "synthetic authorization withdrawn"})
        if self.active_request not in (None, request_id) or (phase == "deliver" and self.active_request is None):
            return reply(409, {"detail": "inference turn already bound"})
        if not preflight:
            self.active_request = request_id
        policy = inference_policy()
        return reply(200, {"decision": "CHECKED" if preflight else "ALLOW",
                           **{key: policy[key] for key in ("provider", "model", "endpoint")},
                           "grant_id": self.attempt["deerflow_grant_id"], "attempt_id": self.attempt["attempt_id"],
                           "run_id": run, "request_id": request_id, "egress_policy_sha256": inference_policy_sha256()})


class SyntheticSender:
    def __init__(self, api):
        self.api = api
        self.status = 200
        self.body = completion()
        self.requests = []
        self.before_return = None

    def __call__(self, body, *, deadline):
        self.requests.append((body, deadline, provider.load_ledger()))
        if self.before_return is not None:
            self.before_return(deadline)
        if isinstance(self.body, Exception):
            raise self.body
        return self.api.ProviderResponse(self.status, self.body)


@pytest.fixture
def case(tmp_path, history):
    # Deferred import lets pytest collect the full red scope before the Broker exists.
    from adapters.executors.deerflow import provider_broker as api

    run, grant, instance = (str(uuid4()) for _ in range(3))
    expiry = datetime.now(UTC) + timedelta(seconds=45)
    manifest = {**execution_manifest(), "egress_policy_sha256": inference_policy_sha256()}
    pin = freeze_execution_manifest(manifest)
    profile = ContainerProfile(manifest["image_id"], ATTEMPT, instance)
    frozen_profile = {"image_id": profile.image_id, "create_args": profile.create_args(), "image_env": []}
    context = {"version": "work-order/v1", "description_sha256": digest(PROMPT),
               "execution_manifest_sha256": pin["sha256"]}
    order = WorkOrder(attempt_id=ATTEMPT, project_id="synthetic-project", task_id="synthetic-task",
                      node_id="synthetic-deerflow", identity={"harness": "test", "agent_id": "synthetic-agent",
                      "provider_session_id": str(uuid4())}, lease_id=str(uuid4()), fencing_token=str(uuid4()),
                      lease_expires_at=expiry, responsibility={}, task_input={"description": PROMPT,
                      "deerflow_execution_manifest": pin, "deerflow_context": {
                          "snapshot": context, "sha256": digest(canonical(context))}})
    directory = tmp_path / "attempt"
    directory.mkdir()
    runtime = FakeRuntime(directory, profile)
    container = {"state": "RUNNING", "scope": "dedicated_linux_gateway_container", "attempt_id": ATTEMPT,
                 "instance_id": instance, "container_id": runtime.container_id, "image_id": profile.image_id,
                 "profile_sha256": digest(canonical(frozen_profile)), "grant_id": grant,
                 "execution_manifest_sha256": pin["sha256"], "profile_template_sha256": profile.template_sha256(),
                 "context_manifest_sha256": order.task_input["deerflow_context"]["sha256"],
                 "deadline_at": expiry.isoformat()}
    attempt = {"attempt_id": ATTEMPT, "project_id": order.project_id, "task_id": order.task_id, "status": "RUNNING",
               "provider": "host", "host_identity": order.identity.model_dump(), "lease_id": order.lease_id,
               "fencing_token": order.fencing_token, "lease_expires_at": expiry.isoformat(),
               "model": manifest.get("model", inference_policy()["model"]), "deerflow_inference_approved": True,
               "deerflow_run_id": run, "deerflow_grant_id": grant, "deerflow_container": container,
               "dedicated_deadline": {"deadline_at": expiry.isoformat()}}
    prompt = dispatch_prompt(order.task_input, grant)
    body = build_inference_request(prompt)
    kernel = FakeKernel(order, attempt, body)
    sender = SyntheticSender(api)
    return SimpleNamespace(api=api, order=order, runtime=runtime, kernel=kernel, sender=sender, run=run,
                           prompt_hash=digest(prompt), body=body, history=history,
                           history_bytes=history.read_bytes())


def complete(case, *, prompt_hash=None, request_id=REQUEST):
    broker = case.api.HostTextBroker(case.kernel, case.order, case.runtime, case.sender)
    return broker.complete(case.run, request_id, case.prompt_hash if prompt_hash is None else prompt_hash)


def book_state(case, *, requests, tokens, reserved):
    book = provider.load_ledger()
    assert (book["request_count"], book["total_tokens"]) == (requests, tokens)
    assert (book["reserved_tokens"] > 0) == reserved
    assert case.history.read_bytes() == case.history_bytes
    return book["records"]


def assert_not_retained(case, *values):
    files = [provider.ledger_path(), *case.runtime.directory.rglob("*")]
    for file in files:
        if file.is_file():
            data = file.read_bytes()
            for value in values:
                assert value not in data and b64encode(value) not in data


def test_host_reconstructs_body_and_authorizes_before_and_after_reservation(case):
    result = complete(case)
    assert json.loads(result)["choices"][0]["message"]["content"] == CONTENT
    assert case.runtime.starts >= 1
    assert case.kernel.phases == ["send", "send", "deliver"]
    assert case.kernel.requests_at_authorization == [48, 49, 49]
    (body, deadline, before_http), = case.sender.requests
    assert body == case.body
    assert deadline <= case.runtime.deadline and deadline <= monotonic() + 25
    assert before_http["reserved_tokens"] > 0
    assert before_http["records"][0]["broker_send_state"] == "SEND_STARTED"
    row, = book_state(case, requests=49, tokens=53882, reserved=False)
    assert (row["broker_request_id"], row["reconciliation_status"], row["tokens"]) == (REQUEST, "SETTLED", 12)
    assert (row["input_tokens"], row["output_tokens"]) == (10, 2)
    assert_not_retained(case, PROMPT.encode(), case.body)


def test_ack_loss_reopens_cache_with_fresh_delivery_authority(case):
    before = complete(case)
    assert complete(case) == before
    assert case.kernel.phases.count("deliver") == 2
    assert len(case.sender.requests) == 1
    case.kernel.deny_delivery = True
    with pytest.raises(case.api.BrokerError):
        complete(case)
    assert len(case.sender.requests) == 1
    book_state(case, requests=49, tokens=53882, reserved=False)


def test_kernel_not_yet_bound_is_retryable_without_reservation(case):
    case.kernel.attempt["deerflow_run_id"] = None
    with pytest.raises(case.api.BrokerNotReady):
        complete(case)
    assert not case.sender.requests and not case.kernel.phases
    assert not book_state(case, requests=48, tokens=53870, reserved=False)
    case.kernel.attempt["deerflow_run_id"] = case.run
    assert json.loads(complete(case))["choices"]


@pytest.mark.parametrize("invalid", ["prompt", "container"])
def test_input_and_full_container_mismatch_fail_before_reservation(case, invalid):
    if invalid == "container":
        case.runtime.container_id = "e" * 64
    with pytest.raises(case.api.BrokerError):
        complete(case, prompt_hash="0" * 64 if invalid == "prompt" else None)
    assert not case.sender.requests and not case.kernel.phases
    assert not book_state(case, requests=48, tokens=53870, reserved=False)


@pytest.mark.parametrize("denied_call", [1, 2])
def test_revocation_before_send_blocks_http_and_clears_unsent_reservation(case, denied_call):
    case.kernel.deny_send_at = denied_call
    with pytest.raises(case.api.BrokerError):
        complete(case)
    assert not case.sender.requests and case.kernel.phases == ["send"] * denied_call
    rows = book_state(case, requests=47 + denied_call, tokens=53870, reserved=False)
    if denied_call == 2:
        row, = rows
        assert (row["tokens"], row["process_started"], row["reconciliation_status"]) == (0, False, "SETTLED")


def test_revocation_after_send_still_accounts_actual_usage_before_denying_delivery(case):
    case.sender.before_return = lambda deadline: setattr(case.kernel, "deny_delivery", True)
    with pytest.raises(case.api.BrokerError):
        complete(case)
    assert case.kernel.phases == ["send", "send", "deliver"]
    row, = book_state(case, requests=49, tokens=53882, reserved=False)
    assert row["reconciliation_status"] == "SETTLED"
    assert len(case.sender.requests) == 1


@pytest.mark.parametrize("outcome", ["exception", "missing_usage", "oversized"])
def test_unknown_usage_holds_budget_and_blocks_resend(case, outcome, caplog):
    if outcome == "exception":
        case.sender.body = OSError(CANARY)
    elif outcome == "missing_usage":
        case.sender.body = completion(usage=None)
    else:
        case.sender.body = b" " * inference_policy()["max_response_bytes"] + completion()
    for _ in range(2):
        with pytest.raises(case.api.BrokerError) as error:
            complete(case)
        assert CANARY not in "".join(format_exception(error.value))
    assert CANARY not in caplog.text
    assert len(case.sender.requests) == 1 and "deliver" not in case.kernel.phases
    row, = book_state(case, requests=49, tokens=53870, reserved=True)
    assert (row["reconciliation_status"], row["tokens"]) == ("PENDING", None)
    assert_not_retained(case, CANARY.encode(), case.body)


def test_suspicious_output_is_billed_but_never_written_or_delivered(case, caplog):
    untrusted_body = completion(text=CANARY)
    case.sender.body = untrusted_body
    with pytest.raises(case.api.BrokerError) as error:
        complete(case)
    assert CANARY not in "".join(format_exception(error.value)) and CANARY not in caplog.text
    row, = book_state(case, requests=49, tokens=53882, reserved=False)
    assert (row["status"], row["reconciliation_status"], row["tokens"]) == ("FAILED", "SETTLED", 12)
    assert len(case.sender.requests) == 1 and "deliver" not in case.kernel.phases
    assert_not_retained(case, CANARY.encode(), untrusted_body)


def test_successful_cache_survives_exit_before_ledger_settlement(case, monkeypatch):
    class SimulatedExit(BaseException):
        pass

    def stop_before_settling(*args, **kwargs):
        raise SimulatedExit

    with monkeypatch.context() as patch:
        patch.setattr(provider, "settle", stop_before_settling)
        with pytest.raises(SimulatedExit):
            complete(case)
    row, = book_state(case, requests=49, tokens=53870, reserved=True)
    assert row["broker_send_state"] == "SEND_STARTED"
    assert "deliver" not in case.kernel.phases
    assert json.loads(complete(case))["choices"][0]["message"]["content"] == CONTENT
    assert len(case.sender.requests) == 1
    book_state(case, requests=49, tokens=53882, reserved=False)


def test_corrupt_cache_cannot_be_delivered_or_resent(case):
    complete(case)
    cache_files = list((case.runtime.directory / "provider-broker").rglob("*.json"))
    assert cache_files
    for path in cache_files:
        path.write_text("not a JSON cache entry", encoding="utf-8")
    with pytest.raises(case.api.BrokerError):
        complete(case)
    assert len(case.sender.requests) == 1
    book_state(case, requests=49, tokens=53882, reserved=False)


def test_late_sender_return_is_never_delivered(case, monkeypatch):
    clock = SimpleNamespace(tick=monotonic())
    monkeypatch.setattr(case.api, "monotonic", lambda: clock.tick)
    case.sender.before_return = lambda deadline: setattr(clock, "tick", deadline + 0.001)
    with pytest.raises(case.api.BrokerError):
        complete(case)
    assert len(case.sender.requests) == 1 and "deliver" not in case.kernel.phases
