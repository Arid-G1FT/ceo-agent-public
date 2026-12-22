"""Check the C7 memory probe's host-side gates without Docker or memory pressure."""

import json
import errno
import os
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest

from adapters.executors.deerflow.container_runtime import CommandResult


_ID = "a" * 64
_GIB = 1024**3


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import master_deerflow_container_limits_probe

    return master_deerflow_container_limits_probe


def _runtime():
    return SimpleNamespace(start=lambda: _ID, deadline=monotonic() + 60)


@pytest.mark.parametrize("available", [None, 2 * _GIB])
def test_s6_windows_headroom_blocks_memory_dispatch(probe, monkeypatch, available):
    monkeypatch.setattr(probe, "_windows_physical_available", lambda: available, raising=False)

    def called(*args, **kwargs):
        pytest.fail("memory payload reached dispatch without sufficient Windows headroom")

    runtime = SimpleNamespace(start=called)
    cli = SimpleNamespace(run=called)
    observation = probe._probe_phase(runtime, cli, _ID, "memory", probe._MEMORY)
    assert observation["outcome"] == "not_measured_windows_headroom"
    assert observation["windows_available_bytes"] == available


@pytest.mark.parametrize("error", [None, "timeout", "output limit", "CLI reap unconfirmed", "pipe drain unconfirmed"])
def test_s6_container_exit_does_not_prove_memory_enforcement(probe, monkeypatch, error):
    monkeypatch.setattr(probe, "_windows_physical_available", lambda: 4 * _GIB, raising=False)
    receipt = {"id": _ID, "status": "exited", "exit_code": 137, "oom_killed": True}
    monkeypatch.setattr(probe, "_exit_receipt", lambda *args: receipt)
    cli = SimpleNamespace(run=lambda *args, **kwargs: CommandResult(137, b"", b"", error))
    observation = probe._probe_phase(_runtime(), cli, _ID, "memory", probe._MEMORY)
    assert observation["outcome"] == "unconfirmed_oom"
    assert observation["container_exit"] == receipt
    assert observation["cli_error"] == error


@pytest.mark.parametrize("evidence", [
    {},
    {"child_status": -9, "probe_forced_kill": True, "memory_events_delta": {"max": 1, "oom": 1, "oom_kill": 1}},
    {"child_status": -9, "probe_forced_kill": False, "memory_events_delta": {"max": 1, "oom": 0, "oom_kill": 1}},
    {"child_status": 0, "probe_forced_kill": False, "memory_events_delta": {"max": 1, "oom": 1, "oom_kill": 1}},
])
def test_s6_memory_pass_requires_child_and_cgroup_evidence(probe, monkeypatch, evidence):
    monkeypatch.setattr(probe, "_windows_physical_available", lambda: 4 * _GIB, raising=False)
    reported = {"outcome": "measured_cgroup_oom_kill", **evidence}
    cli = SimpleNamespace(run=lambda *args, **kwargs: CommandResult(0, json.dumps(reported).encode(), b""))
    observation = probe._probe_phase(_runtime(), cli, _ID, "memory", probe._MEMORY)
    assert observation["outcome"] == "unconfirmed_oom"


def test_s6_memory_pass_retains_matching_child_and_cgroup_evidence(probe, monkeypatch):
    monkeypatch.setattr(probe, "_windows_physical_available", lambda: 4 * _GIB, raising=False)
    reported = {"outcome": "measured_cgroup_oom_kill", "child_status": -9,
                "probe_forced_kill": False, "memory_events_delta": {"max": 4, "oom": 1, "oom_kill": 1}}
    cli = SimpleNamespace(run=lambda *args, **kwargs: CommandResult(0, json.dumps(reported).encode(), b""))
    observation = probe._probe_phase(_runtime(), cli, _ID, "memory", probe._MEMORY)
    assert all(observation[key] == value for key, value in reported.items())
    assert observation["windows_available_bytes"] == 4 * _GIB


def test_s6_unknown_vm_headroom_marks_memory_unmeasured(probe, monkeypatch):
    monkeypatch.setattr(probe, "_windows_physical_available", lambda: 4 * _GIB, raising=False)
    reported = {"outcome": "not_measured_vm_headroom", "available_bytes": None, "required_bytes": _GIB}
    cli = SimpleNamespace(run=lambda *args, **kwargs: CommandResult(0, json.dumps(reported).encode(), b""))
    observation = probe._probe_phase(_runtime(), cli, _ID, "memory", probe._MEMORY)
    assert all(observation[key] == value for key, value in reported.items())
    assert observation["windows_available_bytes"] == 4 * _GIB


@pytest.mark.parametrize("config_errno", [errno.EACCES, errno.EROFS])
def test_config_permission_denial_still_requires_independent_readonly_root(probe, config_errno):
    calls = []
    def opening(path, flags, *args):
        calls.append(path)
        raise OSError(config_errno if path.endswith("deerflow-config.json") else errno.EROFS, "synthetic denial")
    namespace = {"os": SimpleNamespace(open=opening, O_WRONLY=os.O_WRONLY, O_CLOEXEC=0,
                                       O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL),
                 "errno": errno, "demand": probe.require}
    exec(probe._READ_ONLY, namespace)
    assert calls == ["/opt/ceo/deerflow-config.json", "/tmp/ceo-agent-readonly-probe"]
    assert namespace["ro_errno"] == errno.errorcode[config_errno]
    assert namespace["root_errno"] == "EROFS"


def test_tmp_permission_denial_does_not_prove_readonly_root(probe):
    def opening(*args):
        raise OSError(errno.EACCES, "synthetic denial")
    namespace = {"os": SimpleNamespace(open=opening, O_WRONLY=os.O_WRONLY, O_CLOEXEC=0,
                                       O_CREAT=os.O_CREAT, O_EXCL=os.O_EXCL),
                 "errno": errno, "demand": probe.require}
    with pytest.raises(ValueError, match="root filesystem"):
        exec(probe._READ_ONLY, namespace)
