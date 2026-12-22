import json
from pathlib import Path
import subprocess
import sys


def test_official_run_interrupt_releases_its_resource_and_fences_late_results():
    root = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-B", "-X", "utf8", str(root / "scripts/master_deerflow_cancel_probe.py")]
    completed = subprocess.run(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               encoding="utf-8", timeout=150)
    print(completed.stdout)
    assert completed.returncode == 0
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["before_cancel"] == "running"
    assert result["deerflow_cancel_http"] in (202, 204)
    assert result["durable_run_status"] == "interrupted"
    assert result["kernel_status"] == "CANCELLED"
    assert result["fixture_cleanup"]["cancelled"] is True
    assert result["fixture_cleanup"]["child_exit"] == 0
    assert result["resource_open_before"] is True and result["resource_closed_after"] is True
    assert result["late_kernel_http"] == 409 and result["artifact_count"] == 0
    assert not result["late_fixture_output"]
    assert result["same_run_after_restart"] is True
    assert result["model_endpoint"] == "local controlled wait, no provider HTTP"
    stored = result["kernel_stop_observation"]
    assert stored["gateway_status"] == "interrupted" and stored["run_id"] == result["run_id"]
    assert stored["process_exit"]["scope"] == "one_worker_observed_process"
    assert stored["process_exit"]["observation"]["pid"] == result["fixture_cleanup"]["child_pid"]
    assert stored["process_exit"]["observation"]["released_udp_port"] == result["resource_port"]
    assert result["kernel_cleanup_status"] == "UNAVAILABLE"
    assert result["grant_pinned_before_wait"] is True
    assert result["event_count_before_cancel"] > 0
    assert result["event_count_after_restart"] >= result["event_count_before_cancel"]
    assert result["journal_matches_gateway_after_restart"] is True
    assert result["observed_gateway_states"] == ["running", "interrupted"]
    assert result["journal_after_restart"] > 0
