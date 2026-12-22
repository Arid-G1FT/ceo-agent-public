import base64
from hashlib import sha256
from io import BytesIO
import json
import subprocess
from time import monotonic

import pytest

from adapters.executors.deerflow import container_runtime
from adapters.executors.deerflow.container_runtime import (
    CommandResult,
    ContainerRuntime,
    ContainerRuntimeError,
    DockerCLI,
)
from test_deerflow_container_profile import ENTRY, PYTHON, inspection, profile


ID = "a" * 64


def test_authoritative_utc_deadline_is_not_extended_by_clock_projection(profile, cli, tmp_path, monkeypatch):
    monkeypatch.setattr(container_runtime, "time", lambda: 100.123)
    monkeypatch.setattr(container_runtime, "monotonic", lambda: 200.0)
    runtime = ContainerRuntime(profile, tmp_path, cli, deadline=201.0, deadline_utc=101.122)
    assert runtime._initial_deadline_utc <= 101.122
    assert runtime.deadline <= 200.999


@pytest.mark.parametrize("command,cleanup,deadline,expected", [
    (("container", "stop", "--time", "5", ID), True, None, 107.0),
    (("container", "inspect", ID), True, None, 105.0),
    (("container", "stop", "--time", "5", ID), True, 103.0, 103.0),
    (("container", "stop", "--time", "5", ID), False, None, 105.0),
    (("container", "stop", "--time", "6", ID), True, None, 105.0),
])
def test_watchdog_stop_grace_fits_cli_window_without_extending_explicit_deadline(
        tmp_path, monkeypatch, command, cleanup, deadline, expected):
    DockerCLI(tmp_path)
    cli = DockerCLI.reopen(tmp_path)
    observed = []
    monkeypatch.setattr(container_runtime, "monotonic", lambda: 100.0)
    def invoke(argv, data, limit, end):
        observed.append(end)
        return CommandResult(0, b"", b"")
    monkeypatch.setattr(cli, "_invoke", invoke)
    assert cli.run(command, cleanup=cleanup, deadline=deadline).error is None
    assert observed == [expected]


@pytest.mark.parametrize("deadline_utc", [float("inf"), float("nan"), True])
def test_authoritative_utc_deadline_rejects_invalid_values(profile, cli, tmp_path, deadline_utc):
    with pytest.raises(ValueError):
        ContainerRuntime(profile, tmp_path, cli, deadline=monotonic() + 60, deadline_utc=deadline_utc)
EXEC = (ID, PYTHON, "-B", ENTRY)
RESPONSE = {"status": 200, "headers": {"content-type": "application/json"}, "body_base64": "e30="}


class FakeCLI:
    def __init__(self, profile, inspection, directory):
        self.profile = profile
        self.inspection = inspection
        self.directory = directory
        self.calls = []
        self.create_result = CommandResult(0, (ID + "\n").encode(), b"")
        self.exists = False

    def run(self, args, *, input_data=None, cleanup=False, deadline=None, validate_output=None):
        args = tuple(args)
        self.calls.append((args, input_data, cleanup))
        if args[0] == "create":
            intent = json.loads((self.directory / "creation-intent.json").read_bytes())
            assert intent["version"] == 1
            assert intent["image_id"] == self.profile.image_id
            assert intent["attempt_id"] == self.profile.attempt_id
            assert intent["instance_id"] == self.profile.instance_id
            assert intent["image_env_sha256"]
            assert intent["deadline_utc"] > 0
            assert args == ("create", *self.profile.create_args())
            self.exists = True
            return self.create_result
        if args[:2] == ("container", "inspect"):
            assert args[2] in (ID, "b" * 64, self.profile.name)
            assert args[3] == "--format"
            assert validate_output is not None
            if not self.exists:
                result = CommandResult(1, b"", f"Error: No such container: {args[2]}\n".encode())
            else:
                if args[4] == "{{json .}}":
                    document = self.inspection
                else:
                    assert ".Config.Env" not in args[4]
                    document = {key: self.inspection[key] for key in ("Id", "Image", "Name", "State")}
                    document["Config"] = {
                        key: self.inspection["Config"][key] for key in ("Image", "Labels")
                    }
                result = CommandResult(0, json.dumps(document).encode(), b"")
            try:
                validate_output(result)
            except ContainerRuntimeError as exc:
                return CommandResult(result.returncode, b"", b"", error=str(exc))
            return result
        if args == ("container", "start", ID):
            self.inspection["State"].update(Status="running", Running=True)
        if args == ("container", "stop", "--time", "5", ID):
            self.inspection["State"].update(Status="exited", Running=False)
        if args == ("container", "rm", ID):
            self.exists = False
        if args == ("exec", "-i", *EXEC, "request"):
            return CommandResult(0, json.dumps(RESPONSE).encode(), b"")
        return CommandResult(0, b"", b"")

    @property
    def commands(self):
        return [args for args, _, _ in self.calls]


@pytest.fixture
def cli(profile, inspection, tmp_path):
    return FakeCLI(profile, inspection, tmp_path)


@pytest.fixture
def runtime(profile, cli, tmp_path):
    return ContainerRuntime(profile, tmp_path, cli, deadline=monotonic() + 60)


def _bootstrap(profile):
    return {
        "attempt_id": profile.attempt_id,
        "instance_id": profile.instance_id,
        "container_id": ID,
        "grant_id": "96d91285-0406-46db-9034-7a9dea7dd832",
        "prompt_sha256": "c" * 64,
        "files": {
            "brief.md": {"content_type": "text/markdown", "max_bytes": 8192},
            "sales.csv": {"content_type": "text/csv", "max_bytes": 8192},
        },
        "mode": "regional-sales-fixture",
    }


def test_owned_lifecycle_checks_profile_and_passes_input_as_json(runtime, cli, profile):
    assert runtime.create() == ID
    assert runtime.start() == ID
    assert runtime.start() == ID
    assert cli.commands.count(("container", "start", ID)) == 1
    bootstrap = _bootstrap(profile)
    body = {"text": "'; & run-untrusted-text"}
    assert runtime.install(bootstrap) is None
    assert runtime.request("POST", "/fixture", {"Content-Type": "application/json"}, body) == RESPONSE
    runtime.stop()
    for mode, payload in (
        ("install", bootstrap),
        ("request", {"method": "POST", "path": "/fixture", "headers": {"Content-Type": "application/json"}, "body": body}),
        ("stop", None),
    ):
        command = ("exec", "-i", *EXEC, mode) if payload is not None else ("exec", *EXEC, mode)
        position = cli.commands.index(command)
        assert cli.commands[position - 1] == ("container", "inspect", ID, "--format", "{{json .}}")
        raw = cli.calls[position][1]
        assert (json.loads(raw) if raw is not None else None) == payload
    runtime.cleanup()
    assert ("container", "stop", "--time", "5", ID) in cli.commands
    assert cli.commands[-2] == ("container", "rm", ID)
    assert cli.commands[-1][:4] == ("container", "inspect", ID, "--format")


def test_requires_existing_intent_before_start_exec_or_cleanup(runtime, cli):
    cli.exists = True
    for operation in (runtime.start, runtime.stop, runtime.cleanup, lambda: runtime.request("GET", "/", {}, None)):
        with pytest.raises(ContainerRuntimeError, match="intent"):
            operation()
    assert not cli.calls


def test_lost_create_response_recovers_by_name_without_repeating_create(runtime, cli, profile, tmp_path):
    cli.create_result = CommandResult(None, b"", b"", error="timeout")
    assert runtime.create() == ID
    assert cli.commands[1][:4] == ("container", "inspect", profile.name, "--format")
    assert cli.commands[1][4] != "{{json .}}"
    recovered = ContainerRuntime(profile, tmp_path, cli, deadline=monotonic() + 60)
    assert recovered.create() == ID
    assert sum(command[0] == "create" for command in cli.commands) == 1
    assert cli.commands[-1] == ("container", "inspect", ID, "--format", "{{json .}}")


def test_rejects_create_id_mismatch(runtime, cli):
    cli.create_result = CommandResult(0, b"b" * 64, b"")
    with pytest.raises(ContainerRuntimeError, match="identity"):
        runtime.create()
    assert not any(command[:2] == ("container", "start") for command in cli.commands)


@pytest.mark.parametrize(("section", "key", "value"), [
    (None, "Id", "b" * 64),
    (None, "Id", "a" * 12),
    (None, "Image", "sha256:" + "c" * 64),
    (None, "Name", "/foreign"),
    ("Config", "Labels", {}),
    ("HostConfig", "Privileged", True),
])
def test_rejects_inspect_mismatch_before_exec(runtime, cli, inspection, section, key, value):
    runtime.create()
    runtime.start()
    (inspection[section] if section else inspection)[key] = value
    with pytest.raises(ContainerRuntimeError):
        runtime.request("GET", "/", {}, None)
    assert not any(command[0] == "exec" for command in cli.commands)


@pytest.mark.parametrize(("section", "key", "value"), [
    (None, "Id", "b" * 64),
    (None, "Image", "sha256:" + "c" * 64),
    (None, "Name", "/foreign"),
    ("Config", "Labels", {}),
])
def test_cleanup_rejects_foreign_container(runtime, cli, inspection, section, key, value):
    runtime.create()
    runtime.start()
    (inspection[section] if section else inspection)[key] = value
    previous = len(cli.commands)
    with pytest.raises(ContainerRuntimeError, match="identity"):
        runtime.cleanup()
    command, = cli.commands[previous:]
    assert command[:4] == ("container", "inspect", ID, "--format")
    assert command[4] != "{{json .}}"


def test_cleanup_removes_owned_exited_container_without_running_profile(runtime, cli, inspection):
    runtime.create()
    runtime.start()
    inspection["State"].update(Status="exited", Running=False)
    runtime.cleanup()
    assert not any(command[:2] == ("container", "stop") for command in cli.commands)
    assert cli.commands[-2] == ("container", "rm", ID)
    assert cli.commands[-1][:4] == ("container", "inspect", ID, "--format")
    runtime.cleanup()
    assert sum(command[:2] == ("container", "rm") for command in cli.commands) == 1


def test_expired_intent_blocks_business_after_reopen_and_still_allows_cleanup(
    runtime, cli, profile, tmp_path, monkeypatch,
):
    runtime.create()
    runtime.start()
    previous = len(cli.calls)
    monkeypatch.setattr(container_runtime, "time", lambda: 2_000_000_000)
    reopened = ContainerRuntime(profile, tmp_path, cli, deadline=monotonic() + 60)
    with pytest.raises(ContainerRuntimeError, match="deadline"):
        reopened.request("GET", "/", {}, None)
    assert len(cli.calls) == previous
    reopened.cleanup()
    assert cli.calls[-2] == (("container", "rm", ID), None, True)
    assert cli.calls[-1][0][:4] == ("container", "inspect", ID, "--format")
    assert cli.calls[-1][2] is True


def test_deadline_blocks_create_before_writing_intent(profile, cli, tmp_path):
    runtime = ContainerRuntime(profile, tmp_path, cli, deadline=monotonic() - 1)
    with pytest.raises(ContainerRuntimeError, match="deadline"):
        runtime.create()
    assert not cli.calls
    assert not (tmp_path / "creation-intent.json").exists()


class FakeProcess:
    def __init__(self, stdout=b"", stderr=b"", *, wait_timeout=False):
        self.stdin = BytesIO()
        self.stdout = BytesIO(stdout)
        self.stderr = BytesIO(stderr)
        self.returncode = None
        self.wait_timeout = wait_timeout
        self.killed = False
        self.reaped = False

    def wait(self, timeout=None):
        if self.wait_timeout and not self.killed:
            raise subprocess.TimeoutExpired("docker-fixture", timeout)
        self.reaped = True
        self.returncode = -1 if self.killed else 0
        return self.returncode

    def kill(self):
        self.killed = True


def test_docker_cli_uses_fixed_exe_and_host_without_shell_and_records_output(tmp_path, monkeypatch):
    processes = []

    def popen(argv, **kwargs):
        assert tuple(argv) == (
            r"C:\Program Files\Docker\Docker\resources\bin\docker.exe",
            "--host",
            "npipe:////./pipe/dockerDesktopLinuxEngine",
            "exec",
            "& literal",
        )
        assert kwargs["shell"] is False
        assert set(kwargs["env"]) == {"SystemRoot", "DOCKER_CONFIG"}
        assert kwargs["env"]["DOCKER_CONFIG"].startswith(str(tmp_path))
        process = FakeProcess(b"\xff fixture", b"fixture warning")
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    result = DockerCLI(tmp_path).run(("exec", "& literal"), input_data=b"synthetic-only-payload")
    assert (result.returncode, result.stdout, result.stderr, result.error) == (0, b"\xff fixture", b"fixture warning", None)
    assert processes[0].reaped
    records = [json.loads(path.read_bytes()) for path in tmp_path.rglob("*.json")]
    record, = [item for item in records if "returncode" in item]
    assert record["argv"][-2:] == ["exec", "& literal"]
    assert record["returncode"] == 0
    assert base64.b64decode(record["stdout_base64"]) == b"\xff fixture"
    assert base64.b64decode(record["stderr_base64"]) == b"fixture warning"
    assert "synthetic-only-payload" not in json.dumps(records)


def test_docker_cli_kills_and_reaps_on_timeout(tmp_path, monkeypatch):
    process = FakeProcess(wait_timeout=True)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    result = DockerCLI(tmp_path, timeout=0.05).run(("create",))
    assert result.error == "timeout"
    assert process.killed and process.reaped


def test_docker_cli_cumulative_output_limit_survives_restart_and_allows_cleanup(tmp_path, monkeypatch):
    processes = []

    def popen(*args, **kwargs):
        process = FakeProcess(b"1234", b"5678")
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    first = DockerCLI(tmp_path, per_call_output_limit=8, total_output_limit=12)
    assert first.run(("create",)).error is None
    reopened = DockerCLI(tmp_path, per_call_output_limit=8, total_output_limit=12)
    result = reopened.run(("start",))
    assert result.error == "output limit"
    assert len(result.stdout) + len(result.stderr) == 4
    assert processes[1].killed and processes[1].reaped
    with pytest.raises(ContainerRuntimeError, match="output limit"):
        reopened.run(("exec",))
    assert len(processes) == 2
    assert reopened.run(("container", "rm", ID), cleanup=True).error is None


def test_docker_cli_hides_unverified_profile_output(tmp_path, monkeypatch):
    unexpected = b"unverified synthetic environment"
    process = FakeProcess(unexpected, unexpected)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)

    def reject(result):
        assert result.stdout == unexpected
        raise ContainerRuntimeError("Docker profile verification failed")

    result = DockerCLI(tmp_path).run(
        ("container", "inspect", ID, "--format", "{{json .}}"), validate_output=reject,
    )
    assert (result.returncode, result.stdout, result.stderr, result.error) == (
        0, b"", b"", "Docker profile verification failed",
    )
    record_path, = tmp_path.rglob("*.result.json")
    record = json.loads(record_path.read_bytes())
    assert "stdout_base64" not in record and "stderr_base64" not in record
    assert record["stdout_bytes"] == record["stderr_bytes"] == len(unexpected)
    assert record["stdout_sha256"] == record["stderr_sha256"]
    assert unexpected not in record_path.read_bytes()


def test_broker_transport_keeps_validated_payload_in_memory_only(tmp_path, monkeypatch):
    payload = b'{"synthetic_message":"broker-body-canary"}'
    warning = b"broker-stderr-canary"
    process = FakeProcess(payload, warning)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)

    def accept(result):
        assert result.stdout == payload and result.stderr == warning
        return True

    result = DockerCLI(tmp_path).run(
        ("exec", "-i", *EXEC, "broker-poll"), input_data=b"synthetic-broker-input",
        validate_output=accept, retain_payload=False,
    )
    assert result == CommandResult(0, payload, warning)
    record_path, = tmp_path.rglob("*.result.json")
    record = json.loads(record_path.read_bytes())
    assert "stdout_base64" not in record and "stderr_base64" not in record
    for stream, value in (("stdout", payload), ("stderr", warning)):
        assert record[stream + "_bytes"] == len(value)
        assert record[stream + "_sha256"] == sha256(value).hexdigest()
    for path in tmp_path.rglob("*.json"):
        raw = path.read_bytes()
        for value in (payload, warning, b"synthetic-broker-input"):
            assert value not in raw and base64.b64encode(value) not in raw


def test_broker_transport_redacts_rejected_payload_and_validation_error(tmp_path, monkeypatch):
    payload = b"broker-rejected-canary"
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess(payload, payload))

    def reject(result):
        raise ContainerRuntimeError(result.stdout.decode())

    result = DockerCLI(tmp_path).run(
        ("exec", "-i", *EXEC, "broker-poll"), validate_output=reject, retain_payload=False,
    )
    assert result.returncode == 0 and result.error
    assert result.stdout == result.stderr == b""
    assert payload.decode() not in result.error
    record_path, = tmp_path.rglob("*.result.json")
    record = json.loads(record_path.read_bytes())
    assert record["error"] == result.error
    assert "stdout_base64" not in record and "stderr_base64" not in record
    assert record["stdout_bytes"] == record["stderr_bytes"] == len(payload)
    assert payload not in record_path.read_bytes()


def test_broker_transport_redaction_preserves_persistent_output_quota(tmp_path, monkeypatch):
    processes = []

    def popen(*args, **kwargs):
        process = FakeProcess(b"1234", b"5678")
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    first = DockerCLI(tmp_path, per_call_output_limit=8, total_output_limit=12)
    assert first.run(("exec",), validate_output=lambda _: True, retain_payload=False).error is None
    reopened = DockerCLI(tmp_path, per_call_output_limit=8, total_output_limit=12)
    result = reopened.run(("exec",), validate_output=lambda _: True, retain_payload=False)
    assert result.error == "output limit"
    assert result.stdout == result.stderr == b""
    assert processes[1].killed and processes[1].reaped
    with pytest.raises(ContainerRuntimeError, match="output limit"):
        reopened.run(("exec",), retain_payload=False)
    assert len(processes) == 2
    for path in tmp_path.rglob("*.result.json"):
        record = json.loads(path.read_bytes())
        assert "stdout_base64" not in record and "stderr_base64" not in record


@pytest.mark.parametrize("error_type", [ValueError, TypeError])
def test_broker_transport_unexpected_validator_error_is_redacted_and_accounted(tmp_path, monkeypatch, error_type):
    payload = b"broker-validation-error-canary"
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess(payload, payload))

    def reject(_):
        raise error_type(payload.decode())

    result = DockerCLI(tmp_path).run(("exec",), validate_output=reject, retain_payload=False)
    assert result.error and payload.decode() not in result.error
    assert result.stdout == result.stderr == b""
    record_path, = tmp_path.rglob("*.result.json")
    record = json.loads(record_path.read_bytes())
    usage_path, = tmp_path.rglob("*.usage.json")
    assert json.loads(usage_path.read_bytes())["output_bytes"] == 2 * len(payload)
    assert record["error"] == result.error
    assert "stdout_base64" not in record and "stderr_base64" not in record
    assert payload not in record_path.read_bytes()


@pytest.mark.parametrize("validator", [None, lambda _: True])
def test_broker_transport_nonzero_exit_does_not_release_payload(tmp_path, monkeypatch, validator):
    payload = b"broker-command-error-canary"
    monkeypatch.setattr(DockerCLI, "_invoke", lambda *args: CommandResult(1, payload, payload))
    result = DockerCLI(tmp_path).run(("exec",), validate_output=validator, retain_payload=False)
    assert result.returncode == 1 and result.error
    assert result.stdout == result.stderr == b""
    record_path, = tmp_path.rglob("*.result.json")
    assert payload not in record_path.read_bytes()
    record = json.loads(record_path.read_bytes())
    assert record["returncode"] == 1
    assert "stdout_base64" not in record and "stderr_base64" not in record
    usage_path, = tmp_path.rglob("*.usage.json")
    assert json.loads(usage_path.read_bytes())["output_bytes"] == 2 * len(payload)


@pytest.mark.parametrize(("field", "value"), [
    ("attempt_id", "72fe841d-5096-41eb-b05d-0b8e496aed2b"),
    ("instance_id", "72fe841d-5096-41eb-b05d-0b8e496aed2b"),
    ("container_id", "b" * 64),
])
def test_bootstrap_identity_rejected_before_exec(runtime, cli, profile, field, value):
    runtime.create()
    runtime.start()
    message = _bootstrap(profile)
    message[field] = value
    with pytest.raises(ContainerRuntimeError, match="bootstrap identity"):
        runtime.install(message)
    assert not any(command[0] == "exec" for command in cli.commands)


def test_entry_input_limit_rejected_before_exec(runtime, cli):
    runtime.create()
    runtime.start()
    with pytest.raises(ContainerRuntimeError, match="input limit"):
        runtime.request("POST", "/fixture", {}, {"text": "x" * (256 * 1024)})
    assert not any(command[0] == "exec" for command in cli.commands)


def test_entry_input_limit_counts_utf8_bytes(runtime, cli):
    runtime.create()
    runtime.start()
    body = {"text": "数据" * 40_000}
    assert runtime.request("POST", "/fixture", {}, body) == RESPONSE
    assert len(cli.calls[-1][1]) <= 256 * 1024
    assert json.loads(cli.calls[-1][1])["body"] == body


def test_cli_input_limit_rejected_before_spawn(tmp_path, monkeypatch):
    def popen(*args, **kwargs):
        pytest.fail("oversized input launched Docker")

    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(ContainerRuntimeError, match="input limit"):
        DockerCLI(tmp_path).run(("exec",), input_data=b"x" * (256 * 1024 + 1))


def test_s5_stdin_quota_is_persistent_even_when_cli_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(container_runtime, "_TOTAL_INPUT", 10, raising=False)
    processes = []

    def popen(*args, **kwargs):
        process = FakeProcess(wait_timeout=not processes)
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", popen)
    assert DockerCLI(tmp_path, timeout=0.05).run(("exec",), input_data=b"123456").error == "timeout"
    reopened = DockerCLI(tmp_path)
    with pytest.raises(ContainerRuntimeError, match="input limit"):
        reopened.run(("exec",), input_data=b"12345")
    assert len(processes) == 1


def test_s5_docker_cli_cannot_reopen_with_larger_output_limits(tmp_path):
    DockerCLI(tmp_path, per_call_output_limit=8, total_output_limit=12)
    with pytest.raises(ContainerRuntimeError, match="budget configuration"):
        DockerCLI(tmp_path, per_call_output_limit=9, total_output_limit=13)


def test_s5_name_absence_does_not_resolve_inflight_creation(runtime, cli, monkeypatch):
    run = cli.run

    def lose_create(args, **kwargs):
        result = run(args, **kwargs)
        if args[0] == "create":
            cli.exists = False
        return result

    monkeypatch.setattr(cli, "run", lose_create)
    cli.create_result = CommandResult(None, b"", b"", error="timeout")
    with pytest.raises(ContainerRuntimeError, match="creation outcome is unresolved"):
        runtime.create()
    with pytest.raises(ContainerRuntimeError, match="UNRESOLVED"):
        runtime.cleanup()
    cli.exists = True
    runtime.cleanup()
    assert not cli.exists


def test_s5_foreign_projection_output_is_audited_without_label_values(profile, inspection, tmp_path, monkeypatch):
    inspection["Config"]["Labels"]["ceo-agent.attempt"] = "foreign-label-fixture"
    output = json.dumps(inspection).encode()
    command_outputs = iter(((ID + "\n").encode(), output))
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: FakeProcess(next(command_outputs)))
    runtime = ContainerRuntime(profile, tmp_path, DockerCLI(tmp_path), deadline=monotonic() + 60)
    with pytest.raises(ContainerRuntimeError, match="identity"):
        runtime.create()
    records = [json.loads(path.read_bytes()) for path in tmp_path.rglob("*.result.json")]
    inspect, = [item for item in records if item["argv"][3:5] == ["container", "inspect"]]
    assert "stdout_base64" not in inspect
    assert inspect["stdout_bytes"] == len(output)
    assert "identity" in inspect["error"]


def test_s5_full_profile_audit_drops_stderr_even_if_stdout_passes(tmp_path, monkeypatch):
    process = FakeProcess(b"validated fixture", b"unexpected stderr fixture")
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    result = DockerCLI(tmp_path).run(("container", "inspect"), validate_output=lambda _: None)
    assert result.error is None
    record_path, = tmp_path.rglob("*.result.json")
    record = json.loads(record_path.read_bytes())
    assert base64.b64decode(record["stdout_base64"]) == b"validated fixture"
    assert "stderr_base64" not in record
    assert record["stderr_bytes"] == len(b"unexpected stderr fixture")
    assert record["stderr_sha256"]


def test_s5_truncated_write_never_publishes_final_identity(tmp_path, monkeypatch):
    destination = tmp_path / "container-id.json"

    def fail_during_write(value, target, **kwargs):
        target.write('{"id":')
        raise OSError("fixture write interrupted")

    monkeypatch.setattr(json, "dump", fail_during_write)
    with pytest.raises(OSError, match="fixture write interrupted"):
        container_runtime._write_new(destination, {"id": ID})
    assert not destination.exists()


def test_s5_corrupt_persisted_identity_prevents_cleanup(runtime, cli, tmp_path):
    runtime.create()
    (tmp_path / "container-id.json").write_text('{"id":')
    count = len(cli.calls)
    with pytest.raises(ContainerRuntimeError, match="persisted Docker container identity"):
        runtime.cleanup()
    assert len(cli.calls) == count and cli.exists


def test_s5_cli_reap_confirmation_has_a_bounded_wait(tmp_path, monkeypatch):
    class NeverReaped(FakeProcess):
        def wait(self, timeout=None):
            assert timeout is not None
            raise subprocess.TimeoutExpired("docker-fixture", timeout)

    process = NeverReaped()
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    result = DockerCLI(tmp_path, timeout=0.05).run(("create",))
    assert process.killed and not process.reaped
    assert result.returncode is None and "unconfirmed" in result.error


def test_s5_pipe_drain_not_confirmed_after_cli_exit(tmp_path, monkeypatch):
    from threading import Event

    unblock = Event()

    class LingeringPipe(BytesIO):
        def read(self, _size):
            unblock.wait(timeout=3)
            return b""

    process = FakeProcess()
    process.stdout = LingeringPipe()
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: process)
    try:
        result = DockerCLI(tmp_path, timeout=0.05).run(("create",))
        assert process.reaped and "unconfirmed" in result.error
    finally:
        unblock.set()


def test_s5_cleanup_confirms_full_id_absence_after_reported_remove(runtime, cli, monkeypatch):
    runtime.create()
    run = cli.run

    def leave_container(args, **kwargs):
        result = run(args, **kwargs)
        if tuple(args) == ("container", "rm", ID):
            cli.exists = True
        return result

    monkeypatch.setattr(cli, "run", leave_container)
    with pytest.raises(ContainerRuntimeError, match="removal.*unconfirmed"):
        runtime.cleanup()
    assert cli.commands[-1][:4] == ("container", "inspect", ID, "--format")
    assert cli.exists


def test_s5_attempt_cannot_reopen_with_another_docker_ledger(
    runtime, profile, tmp_path, monkeypatch,
):
    runtime.create()
    other_directory = tmp_path / "other-attempt"
    other_directory.mkdir()
    other_cli = DockerCLI(other_directory)

    def popen(*args, **kwargs):
        pytest.fail("alternate Docker ledger reached dispatch")

    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(ContainerRuntimeError, match="ledger.*directory"):
        reopened = ContainerRuntime(profile, tmp_path, other_cli, deadline=monotonic() + 60)
        reopened.create()
