"""A same-release resource verdict needs every exact probe and confirmed child OOM."""
from copy import deepcopy
from hashlib import sha256

import pytest


@pytest.fixture
def probe():
    from scripts import master_deerflow_l2_resource_probe
    return master_deerflow_l2_resource_probe


@pytest.fixture
def observations(probe):
    rows = {name: {"returncode": 0, "cli_error": None,
                   "stdin_sha256": sha256((probe.limits._COMMON + code).encode()).hexdigest()}
            for name, code in probe.limits._PHASES}
    rows["memory"].update(outcome="measured_cgroup_oom_kill", child_status=-9,
                          probe_forced_kill=False, memory_events_delta={"max": 1, "oom": 1, "oom_kill": 1})
    return rows


def test_complete_fixed_payload_observations_can_be_verified(probe, observations):
    probe.verify_measurements(observations)


@pytest.mark.parametrize("fault", ["missing", "payload", "timeout", "exit", "host_headroom", "forced_kill", "no_oom"])
def test_incomplete_or_unconfirmed_resource_probe_cannot_pass(probe, observations, fault):
    rows = deepcopy(observations)
    if fault == "missing":
        del rows["disk-inodes"]
    elif fault == "payload":
        rows["cpu"]["stdin_sha256"] = "0" * 64
    elif fault == "timeout":
        rows["pids"]["cli_error"] = "timeout"
    elif fault == "exit":
        rows["os-network"]["returncode"] = 1
    elif fault == "host_headroom":
        rows["memory"]["outcome"] = "not_measured_windows_headroom"
    elif fault == "forced_kill":
        rows["memory"]["probe_forced_kill"] = True
    else:
        rows["memory"]["memory_events_delta"]["oom_kill"] = 0
    with pytest.raises(ValueError):
        probe.verify_measurements(rows)
