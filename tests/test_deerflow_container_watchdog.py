import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from adapters.executors.deerflow import container_watchdog as watch
from adapters.executors.deerflow.container_runtime import ContainerRuntimeError


def test_sanitized_worker_and_watchdog_resolve_the_same_host_python():
    code = """
import os
from pathlib import Path
import sys
from adapters.executors.deerflow import container_watchdog
from scripts import master_deerflow_container_kernel_probe, master_deerflow_l2_release_probe

assert container_watchdog.HOST_PYTHON == master_deerflow_container_kernel_probe.HOST_PYTHON
assert container_watchdog.HOST_PYTHON == master_deerflow_l2_release_probe.HOST_PYTHON
if os.name == 'nt':
    assert container_watchdog.HOST_PYTHON == Path(sys.argv[1])
"""
    subprocess.run(
        [sys.executable, "-B", "-c", code, str(watch.HOST_PYTHON)],
        cwd=watch.ROOT,
        env={"SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"), "PYTHONDONTWRITEBYTECODE": "1"},
        check=True,
    )


class Clock:
    def __init__(self):
        self.value = 100.0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds


class Runtime:
    def __init__(self, directory, clock, *, fail=False):
        self.directory = directory
        self.profile = SimpleNamespace(attempt_id="attempt", instance_id="instance")
        self.deadline = 136.0
        self.cleaned_at = None
        self.clock = clock
        self.fail = fail

    def cleanup(self):
        self.cleaned_at = self.clock.now()
        if self.fail:
            raise ContainerRuntimeError("owned container remains running")


def observe(tmp_path, monkeypatch, *, alive=lambda: True, request=None, fail=False):
    clock = Clock()
    runtime = Runtime(tmp_path, clock, fail=fail)
    monkeypatch.setattr(watch, "monotonic", clock.now)
    monkeypatch.setattr(watch, "sleep", clock.sleep)
    if request is not None:
        (tmp_path / "watchdog-stop.json").write_text(json.dumps(request))
    receipt = watch.monitor(runtime, "a" * 64, alive)
    return clock, runtime, receipt


def test_deadline_cleanup_runs_without_a_worker_call(tmp_path, monkeypatch):
    clock, runtime, receipt = observe(tmp_path, monkeypatch)
    assert 101 <= runtime.cleaned_at <= 101.2
    assert receipt["reason"] == "deadline"
    assert receipt["container_id"] == "a" * 64
    assert receipt["container_absent"] is True
    assert receipt["process_cleanup_status"] == "CLEANED"
    assert receipt["review_note"] == "未经人工抽验"
    assert json.loads((tmp_path / "watchdog-receipt.json").read_text()) == receipt


def test_worker_exit_triggers_cleanup_before_deadline(tmp_path, monkeypatch):
    _, runtime, receipt = observe(tmp_path, monkeypatch, alive=lambda: False)
    assert runtime.cleaned_at == 100
    assert receipt["reason"] == "worker_lost"


def test_worker_handle_failure_still_attempts_cleanup_and_is_not_clean_receipt(tmp_path, monkeypatch):
    def failed():
        raise OSError("unconfirmed process state")
    _, runtime, receipt = observe(tmp_path, monkeypatch, alive=failed)
    assert runtime.cleaned_at == 100
    assert receipt["reason"] == "monitor_error"
    assert receipt["container_absent"] is True
    assert receipt["status"] == "FAILED"


def test_failed_removal_never_claims_cleaned(tmp_path, monkeypatch):
    _, _, receipt = observe(tmp_path, monkeypatch, alive=lambda: False, fail=True)
    assert receipt["container_absent"] is False
    assert receipt["process_cleanup_status"] == "UNCONFIRMED"
    assert receipt["status"] == "FAILED"


def test_owned_completion_request_runs_cleanup(tmp_path, monkeypatch):
    request = {"container_id": "a" * 64, "reason": "success"}
    _, runtime, receipt = observe(tmp_path, monkeypatch, request=request)
    assert runtime.cleaned_at == 100
    assert receipt["reason"] == "success"


@pytest.mark.parametrize("stop_request", [
    {"container_id": "b" * 64, "reason": "success"},
    {"container_id": "a" * 64, "reason": "anything"},
    {"container_id": "a" * 64, "reason": "success", "deadline": 1000},
])
def test_malformed_or_foreign_stop_request_fails_closed(tmp_path, monkeypatch, stop_request):
    _, runtime, receipt = observe(tmp_path, monkeypatch, request=stop_request)
    assert runtime.cleaned_at == 100
    assert receipt["reason"] == "monitor_error"
    assert receipt["status"] == "FAILED"


def test_deadline_wins_over_late_success_request(tmp_path, monkeypatch):
    clock = Clock()
    runtime = Runtime(tmp_path, clock)
    runtime.deadline = 99
    monkeypatch.setattr(watch, "monotonic", clock.now)
    (tmp_path / "watchdog-stop.json").write_text(json.dumps({"container_id": "a" * 64, "reason": "success"}))
    receipt = watch.monitor(runtime, "a" * 64, lambda: True)
    assert receipt["reason"] == "deadline"


def test_invalid_existing_receipt_does_not_abandon_owned_container(tmp_path, monkeypatch):
    (tmp_path / "watchdog-receipt.json").write_text("old")
    _, runtime, receipt = observe(tmp_path, monkeypatch, alive=lambda: False)
    assert runtime.cleaned_at == 100
    assert receipt["container_absent"] is True
    assert (tmp_path / "watchdog-receipt.json").read_text() == "old"
    assert json.loads((tmp_path / "watchdog-receipt-1.json").read_text()) == receipt


@pytest.mark.parametrize("expired", [False, True])
def test_ack_is_not_published_for_dead_worker_or_expired_execution_window(tmp_path, monkeypatch, expired):
    clock = Clock()
    runtime = Runtime(tmp_path, clock)
    if expired:
        runtime.deadline = 101
    monkeypatch.setattr(watch, "monotonic", clock.now)
    monkeypatch.setattr(watch, "sleep", clock.sleep)
    ack = []
    watch.monitor(runtime, "a" * 64, lambda: expired, armed=lambda: ack.append(True))
    assert ack == []


@pytest.mark.parametrize("document", [
    {"attempt_id": "attempt", "instance_id": "instance", "container_id": "a" * 64},
    {"attempt_id": "attempt", "instance_id": "instance", "container_id": "a" * 64,
     "status": "VERIFIED", "container_absent": False, "process_cleanup_status": "CLEANED"},
])
def test_incomplete_or_contradictory_receipt_is_rejected(tmp_path, monkeypatch, document):
    clock = Clock()
    runtime = Runtime(tmp_path, clock)
    runtime._known_id = lambda: "a" * 64
    monkeypatch.setattr(watch, "monotonic", clock.now)
    monkeypatch.setattr(watch, "sleep", clock.sleep)
    (tmp_path / "watchdog-receipt.json").write_text(json.dumps(document))
    with pytest.raises(ContainerRuntimeError):
        watch._validate_receipt(document, runtime, "a" * 64, None)


def test_restored_watchdog_spec_cannot_extend_creation_deadline(tmp_path):
    # Runtime construction and identity checks are shared with the normal controller.
    from tests.test_deerflow_container_runtime import FakeCLI
    from adapters.executors.deerflow.container_profile import ContainerProfile
    from adapters.executors.deerflow.container_runtime import ContainerRuntime, _write_new
    from time import monotonic, time
    profile = ContainerProfile("sha256:" + "b" * 64, "11111111-1111-4111-8111-111111111111",
                               "22222222-2222-4222-8222-222222222222")
    runtime = ContainerRuntime(profile, tmp_path, FakeCLI(profile, {}, tmp_path), deadline=monotonic() + 30)
    original = time() + 12
    _write_new(tmp_path / "creation-intent.json", {**runtime._identity, "deadline_utc": original})
    spec = watch.make_spec(runtime, "a" * 64, 123, 456)
    assert spec["worker_pid"] == 123 and spec["worker_created"] == 456
    assert spec["deadline_utc"] <= original
    assert spec["deadline_monotonic"] <= monotonic() + 12
    with pytest.raises(ValueError):
        watch.validate_spec({**spec, "deadline_utc": float("inf")})
    with pytest.raises(ValueError):
        watch.validate_spec({**spec, "container_id": "short"})
    with pytest.raises(ValueError):
        watch.validate_spec({**spec, "worker_pid": True})


def test_s8_successful_receipt_replays_after_independent_absence_without_cleaning_twice(tmp_path, monkeypatch):
    _, runtime, first = observe(tmp_path, monkeypatch, alive=lambda: False)
    monkeypatch.setattr(watch, "_confirmed_absent", lambda *args: True, raising=False)
    def duplicate():
        pytest.fail("successful cleanup was performed twice")
    runtime.cleanup = duplicate
    again = watch.monitor(runtime, "a" * 64, lambda: False)
    assert again == first
    assert not (tmp_path / "watchdog-receipt-1.json").exists()


def test_s8_damaged_ack_retains_live_child_and_enters_recovery(tmp_path, monkeypatch):
    clock = Clock()
    runtime = Runtime(tmp_path, clock)
    runtime.deadline = 200
    runtime._require_intent = lambda **kwargs: None
    runtime._known_id = lambda: "a" * 64
    spec = {"synthetic": True}
    monkeypatch.setattr(watch, "make_spec", lambda *args: spec)
    monkeypatch.setattr(watch, "ProcessHandle", lambda *args: SimpleNamespace(created=456, close=lambda: None))
    process = SimpleNamespace(pid=789, poll=lambda: None)
    def spawn(*args, **kwargs):
        (tmp_path / "watchdog-ready.json").write_text("{broken")
        return process
    monkeypatch.setattr(watch.subprocess, "Popen", spawn)
    monkeypatch.setattr(watch, "monotonic", clock.now)
    recovery = []
    receipt = {"synthetic": "cleanup returned"}
    def request(*args, **kwargs):
        recovery.append(True)
        return receipt
    monkeypatch.setattr(watch, "request_cleanup", request)
    with pytest.raises(watch.WatchdogArmError) as error:
        watch.arm(runtime, "a" * 64)
    assert error.value.process is process and error.value.receipt is receipt
    assert recovery == [True]
