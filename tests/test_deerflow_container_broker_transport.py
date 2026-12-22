"""Synthetic Docker stdio and Provider Broker transport checks."""

from base64 import b64decode, b64encode
import json
from time import monotonic
from uuid import uuid4

import pytest

from adapters.executors.deerflow.container_broker import make_request, make_response
from adapters.executors.deerflow.container_runtime import CommandResult, ContainerRuntime, ContainerRuntimeError, DockerCLI, _write_new
from adapters.executors.deerflow.container_threads import ContainerThreads
from tests.test_deerflow_broker_accounting import history
from tests.test_deerflow_provider_broker import CONTENT, book_state, case
from test_deerflow_container_profile import inspection, profile
from test_deerflow_container_runtime import EXEC, ID, FakeCLI, _bootstrap


BROKER_MODES = {"provider-pull", "provider-push", "report-pull", "report-push", "report-tool"}
SYNTHETIC_OUTPUT = "Synthetic provider output retained only by the transport caller."


class MailboxCLI(FakeCLI):
    def __init__(self, profile, inspection, directory):
        super().__init__(profile, inspection, directory)
        self.payload_retention = []
        self.mailbox_request = None
        self.accepted_id = None
        self.receipt = None
        self.gateway_content = {"message": SYNTHETIC_OUTPUT}
        self.check_bootstrap = False

    def run(self, args, *, input_data=None, cleanup=False, deadline=None, validate_output=None, retain_payload=True):
        args = tuple(args)
        self.payload_retention.append((args, retain_payload))
        if args[0] == "exec" and args[-1] == "install" and self.check_bootstrap:
            assert json.loads((self.directory / "entry-bootstrap.json").read_bytes()) == json.loads(input_data)
        if args[0] == "exec" and args[-1] in (*BROKER_MODES, "request"):
            self.calls.append((args, input_data, cleanup))
            if args[-1] in ("provider-pull", "report-pull"):
                output = {"request": self.mailbox_request}
            elif args[-1] in ("provider-push", "report-push"):
                output = {"accepted": self.accepted_id}
            elif args[-1] == "report-tool":
                output = {"receipt": self.receipt}
            else:
                encoded = b64encode(json.dumps(self.gateway_content).encode()).decode("ascii")
                output = {"status": 200, "headers": {"content-type": "application/json"}, "body_base64": encoded}
            result = CommandResult(0, json.dumps(output).encode(), b"")
            if validate_output is not None:
                validate_output(result)
            return result
        return super().run(args, input_data=input_data, cleanup=cleanup, deadline=deadline, validate_output=validate_output)


@pytest.fixture
def owned(profile, inspection, tmp_path):
    cli = MailboxCLI(profile, inspection, tmp_path)
    runtime = ContainerRuntime(profile, tmp_path, cli, deadline=monotonic() + 60)
    assert runtime.create() == runtime.start() == ID
    return runtime, cli


def text_binding(runtime):
    return {**_bootstrap(runtime.profile), "mode": "text-broker", "files": {}}


def test_checkpoint_gateway_payload_does_not_enter_shared_docker_evidence(tmp_path, profile, inspection, monkeypatch):
    cli = DockerCLI(tmp_path)
    runtime = ContainerRuntime(profile, tmp_path, cli, deadline=monotonic() + 60)
    _write_new(runtime._intent, {**runtime._identity, "deadline_utc": runtime._initial_deadline_utc})
    _write_new(runtime._id_file, {"id": ID})
    _write_new(runtime._bootstrap_file, {**_bootstrap(profile), "mode": "checkpoint-sales-fixture"})
    inspection["State"].update(Status="running", Running=True)
    response = {"status": 200, "headers": {}, "body_base64": b64encode(SYNTHETIC_OUTPUT.encode()).decode()}
    raw = json.dumps(response).encode()

    def invoke(argv, *_):
        if argv[3:5] == ["container", "inspect"]:
            return CommandResult(0, json.dumps(inspection).encode(), b"")
        assert argv[-1] == "request"
        return CommandResult(0, raw, b"")

    monkeypatch.setattr(cli, "_invoke", invoke)
    assert runtime.request("GET", f"/api/threads/{profile.attempt_id}/state", {}, None) == response
    entry, = [json.loads(path.read_bytes()) for path in cli.directory.glob("*.result.json")
              if json.loads(path.read_bytes())["argv"][-1] == "request"]
    assert "stdout_base64" not in entry and "stderr_base64" not in entry
    assert entry["stdout_bytes"] == len(raw) and entry["stdout_sha256"]


def test_install_persists_bootstrap_before_entry_and_rejects_mode_change(owned):
    runtime, cli = owned
    cli.check_bootstrap = True
    bootstrap = text_binding(runtime)
    runtime.install(bootstrap)
    runtime.install(bootstrap)
    prior = list(cli.commands)
    with pytest.raises(ContainerRuntimeError):
        runtime.install(_bootstrap(runtime.profile))
    assert (runtime.directory / "entry-bootstrap.json").is_file()
    assert json.loads((runtime.directory / "entry-bootstrap.json").read_bytes()) == bootstrap
    assert [cmd for cmd in cli.commands[len(prior):] if cmd[0] == "exec"] == []


@pytest.mark.parametrize("mode,retain", [("text-broker", False), ("regional-sales-fixture", True)])
def test_gateway_reads_follow_persisted_mode_on_runtime_reopen(owned, mode, retain):
    runtime, cli = owned
    runtime.install(text_binding(runtime) if mode == "text-broker" else _bootstrap(runtime.profile))
    reopened = ContainerRuntime(runtime.profile, runtime.directory, cli, deadline=runtime.deadline)
    threads = ContainerThreads(reopened)
    attempt, run = runtime.profile.attempt_id, str(uuid4())
    message_path = f"/api/threads/{attempt}/runs/{run}/messages"
    response = reopened.request("GET", message_path, {}, None)
    assert json.loads(b64decode(response["body_base64"])) == {"message": SYNTHETIC_OUTPUT}
    assert threads._request("GET", message_path) == {"message": SYNTHETIC_OUTPUT}

    cli.gateway_content = [{"thread_id": attempt, "run_id": run, "seq": 1, "event_type": "llm.ai.response",
                            "content": SYNTHETIC_OUTPUT, "created_at": "2026-11-18T10:01:05Z"}]
    event, = threads.event_page(attempt, run, 0)
    assert event["event_type"] == "llm.ai.response" and "content" not in event
    calls = [(cmd, flag) for cmd, flag in cli.payload_retention if cmd == ("exec", "-i", *EXEC, "request")]
    assert [flag for _, flag in calls] == [retain, retain, retain]


def test_mailbox_execs_use_fixed_entry_and_do_not_retain_payload(owned):
    runtime, cli = owned
    runtime.install(text_binding(runtime))
    request = make_request(str(uuid4()), text_binding(runtime)["prompt_sha256"])
    envelope = make_response(request, b"synthetic provider payload")
    assert runtime.pull_provider_request(ID) is None
    cli.mailbox_request = request
    assert runtime.pull_provider_request(ID) == request
    cli.accepted_id = request["request_id"]
    assert runtime.push_provider_response(ID, envelope) is None
    cli.accepted_id = str(uuid4())
    with pytest.raises(ContainerRuntimeError):
        runtime.push_provider_response(ID, envelope)

    pull = ("exec", *EXEC, "provider-pull")
    push = ("exec", "-i", *EXEC, "provider-push")
    reads = [(index, cmd, stdin) for index, (cmd, stdin, _) in enumerate(cli.calls) if cmd in (pull, push)]
    assert [cmd for _, cmd, _ in reads] == [pull, pull, push, push]
    for index, command, stdin in reads:
        assert cli.commands[index - 1] == ("container", "inspect", ID, "--format", "{{json .}}")
        assert (None if stdin is None else json.loads(stdin)) == (None if command == pull else envelope)
    assert [flag for cmd, flag in cli.payload_retention if cmd in (pull, push)] == [False] * 4


@pytest.mark.parametrize("direction", ["pull", "push"])
def test_mailbox_rejects_foreign_id_or_altered_profile_before_exec(owned, direction):
    runtime, cli = owned
    bootstrap = text_binding(runtime)
    runtime.install(bootstrap)
    envelope = make_response(make_request(str(uuid4()), bootstrap["prompt_sha256"]), b"synthetic payload")
    if direction == "pull":
        dispatch = runtime.pull_provider_request
    else:
        def dispatch(container_id):
            runtime.push_provider_response(container_id, envelope)

    with pytest.raises(ContainerRuntimeError):
        dispatch("b" * 64)
    cli.inspection["HostConfig"]["NetworkMode"] = "bridge"
    with pytest.raises(ContainerRuntimeError):
        dispatch(ID)
    assert not any(command[0] == "exec" and command[-1] in BROKER_MODES for command in cli.commands)


def test_unbound_native_request_waits_without_reservation_or_push(case, monkeypatch):
    request = make_request(case.run, case.prompt_hash)
    case.kernel.attempt["deerflow_run_id"] = None
    pulls, pushes = [], []

    def pull(container_id):
        assert case.runtime.starts > 0 and container_id == case.runtime.container_id
        pulls.append(request)
        return request

    def push(container_id, envelope):
        assert container_id == case.runtime.container_id
        pushes.append(envelope)

    monkeypatch.setattr(case.runtime, "pull_provider_request", pull, raising=False)
    monkeypatch.setattr(case.runtime, "push_provider_response", push, raising=False)
    broker = case.api.HostTextBroker(case.kernel, case.order, case.runtime, case.sender)
    assert broker.pump_once() is False
    assert pulls == [request] and not pushes and not case.sender.requests and not case.kernel.phases
    assert not book_state(case, requests=48, tokens=53870, reserved=False)
    case.kernel.attempt["deerflow_run_id"] = case.run
    assert broker.pump_once() is True
    assert pulls == [request, request] and len(pushes) == len(case.sender.requests) == 1
    assert pushes[0]["request_id"] == request["request_id"]


def test_lost_push_ack_redelivers_cached_envelope_with_one_send(case, monkeypatch):
    request = make_request(case.run, case.prompt_hash)
    delivered = []

    def pull(container_id):
        assert container_id == case.runtime.container_id
        return request

    def push(container_id, envelope):
        assert container_id == case.runtime.container_id
        delivered.append(envelope)
        if len(delivered) == 1:
            raise ContainerRuntimeError("Synthetic response acknowledgment lost")

    monkeypatch.setattr(case.runtime, "pull_provider_request", pull, raising=False)
    monkeypatch.setattr(case.runtime, "push_provider_response", push, raising=False)
    broker = case.api.HostTextBroker(case.kernel, case.order, case.runtime, case.sender)
    with pytest.raises((case.api.BrokerError, ContainerRuntimeError)):
        broker.pump_once()
    restarted = case.api.HostTextBroker(case.kernel, case.order, case.runtime, case.sender)
    assert restarted.pump_once() is True
    first, retry = delivered
    assert first == retry and first["status"] == "OK"
    assert json.loads(b64decode(first["body_base64"]))["choices"][0]["message"]["content"] == CONTENT
    assert len(case.sender.requests) == 1 and case.kernel.phases.count("deliver") == 2
    book_state(case, requests=49, tokens=53882, reserved=False)


def test_report_docker_mailbox_requires_owned_mode_and_bound_run(owned):
    from adapters.executors.deerflow.container_broker import make_report_request, make_report_response

    runtime, cli = owned
    run = str(uuid4())
    with pytest.raises(ContainerRuntimeError):
        runtime.pull_report_provider_request(ID, run)
    binding = {**_bootstrap(runtime.profile), "mode": "report-broker"}
    runtime.install(binding)
    request = make_report_request(run, binding["prompt_sha256"], slot=1, purpose="lead")
    assert runtime.pull_report_provider_request(ID, run) is None
    cli.mailbox_request = request
    assert runtime.pull_report_provider_request(ID, run) == request
    with pytest.raises(ContainerRuntimeError):
        runtime.pull_report_provider_request(ID, str(uuid4()))
    cli.accepted_id = request["request_id"]
    envelope = make_report_response(request, b"synthetic report result")
    runtime.push_report_provider_response(ID, run, envelope)
    pull, push = ("exec", "-i", *EXEC, "report-pull"), ("exec", "-i", *EXEC, "report-push")
    calls = [(argv, json.loads(stdin)) for argv, stdin, _ in cli.calls if argv in (pull, push)]
    assert calls[-1] == (push, envelope)
    assert calls[-3] == (pull, {"run_id": run})
    assert [flag for argv, flag in cli.payload_retention if argv in (pull,push)] == [False] * 4


def test_report_gateway_entry_transports_only_bound_slots(tmp_path):
    from io import BytesIO
    from scripts import deerflow_container_entry as entry
    from adapters.executors.deerflow.container_broker import make_report_request, make_report_response, publish_report_request, read_report_response

    attempts = dict(attempt_id=str(uuid4()), instance_id=str(uuid4()), grant_id=str(uuid4()), container_id=ID,
                    prompt_sha256="a" * 64, mode="report-broker",
                    files={"brief.md": {"max_bytes": 512, "content_type": "text/markdown"},
                           "sales.csv": {"max_bytes": 128, "content_type": "text/csv"}})
    encode = lambda value: BytesIO(json.dumps(value).encode())
    entry.install(encode(attempts), tmp_path)
    config = entry.gateway_config(tmp_path, mode="report-broker")
    assert config["models"][0]["use"].endswith(":ReportBrokerChatModel")
    assert config["extensions"]["middlewares"][0]["class"].endswith(":GatewayReportMiddleware")
    run = str(uuid4())
    binding = {"run_id": run, "prompt_sha256": attempts["prompt_sha256"]}
    first = make_report_request(**binding, slot=1, purpose="lead")
    publish_report_request(tmp_path, first, **binding)
    assert entry.provider_mailbox("report-pull", encode({"run_id": run}), tmp_path) == {"request": first}
    with pytest.raises(ValueError):
        entry.provider_mailbox("provider-pull", BytesIO(), tmp_path)
    body = b"synthetic"
    assert entry.provider_mailbox("report-push", encode(make_report_response(first, body)), tmp_path) == {"accepted": first["request_id"]}
    assert read_report_response(tmp_path, first, **binding) == body


def test_report_tool_receipt_transport_retains_only_metadata(owned):
    runtime, cli = owned
    runtime.install({**_bootstrap(runtime.profile), "mode": "report-broker"})
    run, request_id = str(uuid4()), str(uuid4())
    call_id = "write-receipt-1"
    proof = {"attempt_id": runtime.profile.attempt_id, "run_id": run, "request_id": request_id,
             "response_sha256": "b" * 64, "call_id": call_id, "name": "write_approved_file",
             "result": {"bytes": 6, "sha256": "a" * 64, "content_type": "text/markdown",
                        "path": "/mnt/user-data/outputs/brief.md"}}
    cli.receipt = proof
    assert runtime.read_report_tool_receipt(ID, run, call_id) == proof
    cli.receipt = proof | {"run_id": str(uuid4())}
    with pytest.raises(ContainerRuntimeError):
        runtime.read_report_tool_receipt(ID, run, call_id)
    assert [retained for command, retained in cli.payload_retention if command[-1] == "report-tool"] == [False, False]


def test_report_entry_reads_only_the_requested_native_tool_receipt(tmp_path):
    from io import BytesIO
    from scripts import deerflow_container_entry as entry
    from adapters.executors.deerflow import container_broker as box

    att, run = str(uuid4()), str(uuid4())
    seed = dict(attempt_id=att, instance_id=str(uuid4()), grant_id=str(uuid4()), container_id=ID,
                prompt_sha256="a"*64, mode="report-broker",
                files={"brief.md": {"max_bytes": 512, "content_type": "text/markdown"},
                       "sales.csv": {"max_bytes": 128, "content_type": "text/csv"}})
    entry.install(BytesIO(json.dumps(seed).encode()), tmp_path)
    call_id = "write-1"
    receipt = {"attempt_id":att, "run_id":run, "request_id":str(uuid4()), "response_sha256":"b"*64,
               "call_id":call_id, "name":"write_approved_file", "result":{"size":4}}
    box._publish(box._tool_observation_path(tmp_path,run,call_id),receipt)
    pull = {"run_id":run, "call_id":call_id}
    assert entry.provider_mailbox("report-tool", BytesIO(json.dumps(pull).encode()),tmp_path) == {"receipt":receipt}
    pull["run_id"] = str(uuid4())
    assert entry.provider_mailbox("report-tool", BytesIO(json.dumps(pull).encode()),tmp_path) == {"receipt":None}
