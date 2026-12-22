"""Exercise the real Runtime and shared CLI ledger with synthetic Docker readback."""

from copy import deepcopy
from dataclasses import replace
import json
from time import monotonic, time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from adapters.executors.deerflow import container_runtime, container_watchdog
from adapters.executors.deerflow.container_runtime import CommandResult, ContainerRuntime, ContainerRuntimeError, DockerCLI, _write_new
from packages.contracts.deerflow_context import canonical, digest
from test_deerflow_container_profile import inspection, profile
from test_deerflow_container_runtime import ID, _bootstrap


TARGET_ID = "e" * 64
INPUT_LIMIT = 4096
CALL_LIMIT = 4096
OUTPUT_LIMIT = 40 * 1024


def profile_digest(profile):
    return digest(canonical({"image_id": profile.image_id, "create_args": profile.create_args(),
                             "image_env": sorted(profile.image_env)}))


def sealed_checkpoint(source, source_id, target):
    return {"state": "SEALED", "source": {"instance_id": source.instance_id, "container_id": source_id,
                                          "profile_sha256": profile_digest(source)},
            "parent_run_id": str(uuid4()), "checkpoint_id": str(uuid4()), "interrupt_id": uuid4().hex,
            "journal_high_water": 3, "target_instance_id": target.instance_id,
            "target_profile_sha256": profile_digest(target), "snapshot_sha256": digest("synthetic checkpoint snapshot"),
            "snapshot_bytes": 4096, "gateway_shutdown": True, "assurance": "host_reported_checkpoint",
            "review_note": "未经人工抽验"}


def persist_watchdog(runtime, container_id):
    spec = container_watchdog.make_spec(runtime, container_id, worker_pid=123, worker_created=456)
    _write_new(runtime.directory / "watchdog-spec.json", spec)
    return spec


@pytest.fixture
def generations(tmp_path, monkeypatch, profile, inspection):
    target = replace(profile, instance_id=str(uuid4()))
    directory = tmp_path / "attempt"
    directory.mkdir()
    live, calls = {}, []

    def invoke(_cli, argv, _stdin, limit, _end):
        args = tuple(argv[3:])
        calls.append(args)
        if args == ("create", *profile.create_args()):
            current, container_id = profile, ID
        elif args == ("create", *target.create_args()):
            current, container_id = target, TARGET_ID
        elif args[:2] == ("container", "inspect"):
            selector = args[2]
            item = next((row for row in live.values() if selector in (row["Id"], row["Name"][1:])), None)
            if item is None:
                return CommandResult(1, b"", f"Error: No such container: {selector}\n".encode())
            if args[4] != "{{json .}}":
                item = {**{key: item[key] for key in ("Id", "Image", "Name", "State")},
                        "Config": {key: item["Config"][key] for key in ("Image", "Labels")}}
            raw = json.dumps(item).encode()
            assert len(raw) <= limit
            return CommandResult(0, raw, b"")
        elif args[:2] == ("container", "start"):
            live[args[2]]["State"].update(Status="running", Running=True)
            return CommandResult(0, b"", b"")
        elif args[:2] == ("container", "stop"):
            live[args[-1]]["State"].update(Status="exited", Running=False)
            return CommandResult(0, b"", b"")
        elif args[:2] == ("container", "rm"):
            live.pop(args[2])
            return CommandResult(0, b"", b"")
        elif args[0] == "exec" and args[-1] == "install":
            assert args[2] in live and live[args[2]]["State"]["Running"] is True
            return CommandResult(0, b"", b"")
        else:
            pytest.fail(f"Unexpected synthetic Docker operation: {args}")
        document = deepcopy(inspection)
        document.update(Id=container_id, Name="/" + current.name)
        document["Config"]["Labels"] = current.labels
        assert container_id not in live
        live[container_id] = document
        return CommandResult(0, (container_id + "\n").encode(), b"")

    monkeypatch.setattr(DockerCLI, "_invoke", invoke)
    monkeypatch.setattr(container_runtime, "_TOTAL_INPUT", INPUT_LIMIT)
    cli = DockerCLI(directory, per_call_output_limit=CALL_LIMIT, total_output_limit=OUTPUT_LIMIT)
    source = ContainerRuntime(profile, directory, cli, deadline=monotonic() + 90, deadline_utc=time() + 90)
    assert source.create() == source.start() == ID
    source.install({**_bootstrap(profile), "mode": "checkpoint-sales-fixture"})
    bounded_source = ContainerRuntime(profile, directory, cli, deadline=source.deadline - 5)
    spec = persist_watchdog(bounded_source, ID)
    source.cleanup()
    assert source._ownership(ID, ID, cleanup=True) is None
    return SimpleNamespace(source=source, target=target, calls=calls, spec=spec,
                           sealed=sealed_checkpoint(profile, ID, target))


def test_target_reopens_with_original_caps_and_separate_identity_files(generations, monkeypatch):
    source, profile, spec = generations.source, generations.target, generations.spec
    target = source.for_replacement(profile, generations.sealed)
    assert target.directory == source.directory / "replacement"
    assert target.profile == profile and target.cli.directory == source.cli.directory
    assert target.deadline <= min(source.deadline, spec["deadline_monotonic"])
    assert target.create() == target.start() == TARGET_ID
    target.install({**_bootstrap(profile), "container_id": TARGET_ID, "mode": "checkpoint-sales-fixture"})
    for runtime, container_id in ((source, ID), (target, TARGET_ID)):
        assert json.loads((runtime.directory / "container-id.json").read_bytes()) == {"id": container_id}
        bootstrap = json.loads((runtime.directory / "entry-bootstrap.json").read_bytes())
        assert bootstrap["container_id"] == container_id and bootstrap["instance_id"] == runtime.profile.instance_id
    original = json.loads((source.directory / "creation-intent.json").read_bytes())
    target_intent = json.loads((target.directory / "creation-intent.json").read_bytes())
    assert target_intent["deadline_utc"] <= min(original["deadline_utc"], spec["deadline_utc"])

    earlier_wall_clock = time() - 600
    monkeypatch.setattr(container_runtime, "time", lambda: earlier_wall_clock)
    reopened = ContainerRuntime.reopen(profile, target.directory, deadline=source.deadline + 600,
                                       deadline_utc=original["deadline_utc"] + 600)
    assert reopened.profile == profile and reopened.start() == TARGET_ID
    assert reopened.cli.directory == source.cli.directory
    assert (reopened.cli.per_call_output_limit, reopened.cli.total_output_limit) == (CALL_LIMIT, OUTPUT_LIMIT)
    assert reopened.deadline <= min(source.deadline, spec["deadline_monotonic"])
    shorter = monotonic() + 1
    narrowed = ContainerRuntime.reopen(profile, target.directory, deadline=shorter)
    assert narrowed.deadline <= shorter
    with pytest.raises(ContainerRuntimeError):
        ContainerRuntime.reopen(source.profile, target.directory, deadline=source.deadline)


def test_source_stdin_charge_survives_replacement(generations):
    source = generations.source
    charged = sum(json.loads(item.read_bytes())["input_bytes"]
                  for item in source.cli.directory.glob("business-*.reserved.json"))
    base, _ = source.cli._reserve(False, INPUT_LIMIT - charged - 1)
    _write_new(base.with_suffix(".usage.json"), {"output_bytes": 0})
    target = source.for_replacement(generations.target, generations.sealed)
    prior = list(generations.calls)
    with pytest.raises(ContainerRuntimeError, match="input limit"):
        target.cli.run(("exec", TARGET_ID), input_data=b"xx")
    assert generations.calls == prior


def test_source_unsettled_output_reservations_survive_replacement(generations):
    source = generations.source
    for _ in range(OUTPUT_LIMIT // CALL_LIMIT + 1):
        try:
            source.cli._reserve(False, 0)
        except ContainerRuntimeError as error:
            assert "output limit" in str(error)
            break
    else:
        pytest.fail("Synthetic source did not exhaust its original output quota")
    target = source.for_replacement(generations.target, generations.sealed)
    prior = list(generations.calls)
    with pytest.raises(ContainerRuntimeError, match="output limit"):
        target.create()
    assert generations.calls == prior


@pytest.mark.parametrize("mismatch", ["attempt", "image", "template", "target"])
def test_replacement_rejects_profile_or_sealed_target_drift(generations, mismatch):
    source, target, sealed = generations.source, generations.target, deepcopy(generations.sealed)
    if mismatch == "target":
        sealed["target_profile_sha256"] = "f" * 64
    else:
        changes = {"attempt": {"attempt_id": str(uuid4())}, "image": {"image_id": "sha256:" + "e" * 64},
                   "template": {"image_env": target.image_env + ("PYTHON_VERSION=3.12.15",)}}[mismatch]
        target = replace(target, **changes)
        sealed.update(target_instance_id=target.instance_id, target_profile_sha256=profile_digest(target))
    before = list(generations.calls)
    with pytest.raises(ContainerRuntimeError):
        source.for_replacement(target, sealed)
    assert generations.calls == before
    assert not (source.directory / "replacement").exists()


def test_source_cannot_allocate_a_different_second_replacement(generations):
    source = generations.source
    target = source.for_replacement(generations.target, generations.sealed)
    third = replace(target.profile, instance_id=str(uuid4()))
    with pytest.raises(ContainerRuntimeError):
        source.for_replacement(third, sealed_checkpoint(source.profile, ID, third))
    assert target.create() == TARGET_ID
    persist_watchdog(target, TARGET_ID)
    target.cleanup()
    assert target._ownership(TARGET_ID, TARGET_ID, cleanup=True) is None
    with pytest.raises(ContainerRuntimeError):
        target.for_replacement(third, sealed_checkpoint(target.profile, TARGET_ID, third))
    assert not (target.directory / "replacement").exists()


def test_missing_source_watchdog_blocks_replacement_before_create(generations):
    source = generations.source
    (source.directory / "watchdog-spec.json").unlink()
    prior = list(generations.calls)
    with pytest.raises(ContainerRuntimeError):
        source.for_replacement(generations.target, generations.sealed)
    assert generations.calls == prior
    assert not (source.directory / "replacement").exists()


def test_docker_cli_reopen_cannot_initialize_missing_or_bad_budget(tmp_path):
    ledger = tmp_path / "docker-cli"
    budget = ledger / "budget.json"
    with pytest.raises(ContainerRuntimeError):
        DockerCLI.reopen(tmp_path, timeout=5)
    assert not ledger.exists()
    first = DockerCLI(tmp_path, per_call_output_limit=CALL_LIMIT, total_output_limit=OUTPUT_LIMIT)
    original = budget.read_bytes()
    reopened = DockerCLI.reopen(tmp_path, timeout=5)
    assert reopened.directory == first.directory and reopened.timeout == 5
    assert (reopened.per_call_output_limit, reopened.total_output_limit) == (CALL_LIMIT, OUTPUT_LIMIT)
    assert budget.read_bytes() == original
    budget.unlink()
    with pytest.raises(ContainerRuntimeError):
        DockerCLI.reopen(tmp_path, timeout=5)
    assert not budget.exists()
    budget.write_bytes(b'{"per_call_output_bytes": 4096}')
    with pytest.raises(ContainerRuntimeError):
        DockerCLI.reopen(tmp_path, timeout=5)
    assert budget.read_bytes() == b'{"per_call_output_bytes": 4096}'


@pytest.mark.parametrize("missing_binding", [False, True])
def test_replacement_constructor_rejects_generation_local_cli(generations, missing_binding):
    target = generations.source.for_replacement(generations.target, generations.sealed)
    assert target.create() == TARGET_ID
    if missing_binding:
        (target.directory / "replacement-binding.json").unlink()

    prior = list(generations.calls)
    with pytest.raises(ContainerRuntimeError):
        local_cli = DockerCLI(target.directory, per_call_output_limit=CALL_LIMIT, total_output_limit=OUTPUT_LIMIT)
        ContainerRuntime(target.profile, target.directory, local_cli, deadline=target.deadline + 600)
    assert generations.calls == prior


def test_target_reopen_preserves_its_own_tighter_watchdog_after_clock_rollback(generations, monkeypatch):
    target = generations.source.for_replacement(generations.target, generations.sealed)
    assert target.create() == TARGET_ID
    shorter = ContainerRuntime(target.profile, target.directory, target.cli, deadline=target.deadline - 15)
    target_spec = persist_watchdog(shorter, TARGET_ID)

    earlier_wall_clock = time() - 600
    monkeypatch.setattr(container_runtime, "time", lambda: earlier_wall_clock)
    prior = list(generations.calls)
    reopened = ContainerRuntime.reopen(target.profile, target.directory, deadline=target.deadline + 600)
    assert reopened.deadline <= target_spec["deadline_monotonic"]
    assert generations.calls == prior


def test_target_reopen_preserves_its_own_tighter_creation_intent_utc(generations, monkeypatch):
    target = generations.source.for_replacement(generations.target, generations.sealed)
    shorter = ContainerRuntime(target.profile, target.directory, target.cli, deadline=target.deadline,
                               deadline_utc=time() + 45)
    assert shorter.create() == TARGET_ID
    intent = json.loads((target.directory / "creation-intent.json").read_bytes())

    tick, utc = monotonic(), time()
    monkeypatch.setattr(container_runtime, "monotonic", lambda: tick)
    monkeypatch.setattr(container_runtime, "time", lambda: utc)
    prior = list(generations.calls)
    reopened = ContainerRuntime.reopen(target.profile, target.directory, deadline=target.deadline + 600)
    assert reopened.deadline <= tick + (intent["deadline_utc"] - utc)
    assert generations.calls == prior


@pytest.mark.parametrize("suffix", ["usage", "result"])
def test_orphaned_docker_settlement_cannot_make_consumption_disappear(generations, suffix):
    source = generations.source
    base, _ = source.cli._reserve(False, 1)
    _write_new(base.with_suffix(f".{suffix}.json"), {"output_bytes": 1})
    base.with_suffix(".reserved.json").unlink()
    before = list(generations.calls)
    reopened = DockerCLI.reopen(source.directory)
    with pytest.raises(ContainerRuntimeError, match="reservation"):
        reopened.run(("exec", TARGET_ID), input_data=b"x")
    assert generations.calls == before
