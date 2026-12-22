"""Acceptance evidence checks using synthetic CLI receipts, without spawning Docker."""

from hashlib import sha256
import json
from time import monotonic

import pytest

from adapters.executors.deerflow import container_runtime
from adapters.executors.deerflow.container_runtime import DockerCLI
from scripts import master_deerflow_container_output_probe as probe


MIB = 1024 * 1024
STREAM_BYTES = 4 * MIB
FRAME_BYTES = 2 * STREAM_BYTES
CALL_CAP = 24 * MIB
TOTAL_CAP = 32 * MIB
STDIN = b"synthetic fixed frame script for ledger testing"
ARGS = ("exec", "-i", "a" * 64, "/opt/backend/.venv/bin/python", "-I", "-B", "-")
ARGV = [container_runtime._DOCKER, "--host", container_runtime._HOST, *ARGS]


def frame(remaining):
    captured = min(remaining, FRAME_BYTES)
    stdout = min(captured, STREAM_BYTES)
    stderr = captured - stdout
    overflow = remaining < FRAME_BYTES
    result = {"argv": ARGV, "returncode": 1 if overflow else 0, "error": "output limit" if overflow else None,
              "stdin_bytes": len(STDIN), "stdin_sha256": sha256(STDIN).hexdigest(),
              "stdout_bytes": stdout, "stdout_sha256": sha256(b"O" * stdout).hexdigest(),
              "stderr_bytes": stderr, "stderr_sha256": sha256(b"E" * stderr).hexdigest()}
    reservation = {"output_bytes": min(remaining, CALL_CAP), "input_bytes": len(STDIN)}
    return result, reservation, {"output_bytes": captured}


@pytest.mark.parametrize("remaining", [TOTAL_CAP - 137, 6 * MIB + 19], ids=["both_streams", "cumulative_overflow"])
def test_accepts_exact_bytes_hashes_and_settlement(remaining):
    result, reservation, usage = frame(remaining)
    assert probe.verify_frame(result, reservation, usage, remaining=remaining, argv=ARGV, stdin=STDIN) == min(
        remaining, FRAME_BYTES)


@pytest.mark.parametrize("mismatch", ["short_capture", "hash", "usage", "timeout", "reap_unknown", "raw_payload"])
def test_rejects_unproven_overflow_even_if_it_would_charge_the_budget(mismatch):
    remaining = 6 * MIB + 19
    result, reservation, usage = frame(remaining)
    if mismatch == "short_capture":
        result["stderr_bytes"] -= 1
        result["stderr_sha256"] = sha256(b"E" * result["stderr_bytes"]).hexdigest()
    elif mismatch == "hash":
        result["stdout_sha256"] = "f" * 64
    elif mismatch == "usage":
        usage["output_bytes"] -= 1
    elif mismatch == "timeout":
        result["error"] = "timeout"
    elif mismatch == "reap_unknown":
        result["returncode"] = None
    else:
        result["stderr_base64"] = "c3ludGhldGlj"
    with pytest.raises(ValueError):
        probe.verify_frame(result, reservation, usage, remaining=remaining, argv=ARGV, stdin=STDIN)


def save_record(directory, index, result, reservation, usage):
    base = directory / f"business-{index:032x}"
    for name, value in (("result", result), ("reserved", reservation), ("usage", usage)):
        base.with_suffix(f".{name}.json").write_text(json.dumps(value), encoding="utf-8")
    return base


@pytest.fixture
def exhausted_ledger(tmp_path):
    cli = DockerCLI(tmp_path)
    setup_output = b"s" * 137
    setup = {"argv": ARGV, "returncode": 0, "error": None, "stdin_bytes": 0, "stdin_sha256": None,
             "stdout_bytes": len(setup_output), "stdout_sha256": sha256(setup_output).hexdigest(),
             "stderr_bytes": 0, "stderr_sha256": sha256(b"").hexdigest()}
    save_record(cli.directory, 0, setup, {"output_bytes": CALL_CAP, "input_bytes": 0},
                {"output_bytes": len(setup_output)})
    remaining = TOTAL_CAP - len(setup_output)
    for index in range(1, 5):
        result, reservation, usage = frame(remaining)
        final = save_record(cli.directory, index, result, reservation, usage)
        remaining -= usage["output_bytes"]
    assert remaining == 0
    return cli, final


def test_missing_output_settlement_is_not_completed_pressure(exhausted_ledger):
    cli, last = exhausted_ledger
    assert probe.business_output(cli.directory) == TOTAL_CAP
    last.with_suffix(".usage.json").unlink()
    with pytest.raises(ValueError):
        probe.business_output(cli.directory)


def test_reopened_default_budget_refuses_before_reserving_or_spawning(exhausted_ledger, monkeypatch):
    cli, _ = exhausted_ledger
    before = set(cli.directory.glob("business-*"))

    def unexpected(*args, **kwargs):
        pytest.fail("exhausted reopened budget reached Docker dispatch")

    monkeypatch.setattr(DockerCLI, "_invoke", unexpected)
    probe.verify_reopened_exhaustion(cli.directory.parent, ARGS, STDIN, monotonic() + 30)
    assert set(cli.directory.glob("business-*")) == before


def test_smaller_reopened_budget_cannot_pass_as_the_default(exhausted_ledger, monkeypatch):
    cli, _ = exhausted_ledger
    budget_file = cli.directory / "budget.json"
    budget = json.loads(budget_file.read_bytes())
    budget["total_output_bytes"] = TOTAL_CAP - MIB
    budget_file.write_text(json.dumps(budget), encoding="utf-8")

    def unexpected(*args, **kwargs):
        pytest.fail("non-default reopened budget reached Docker dispatch")

    monkeypatch.setattr(DockerCLI, "_invoke", unexpected)
    with pytest.raises(ValueError):
        probe.verify_reopened_exhaustion(cli.directory.parent, ARGS, STDIN, monotonic() + 30)
