"""Offline gate / CLI regression tests. No external endpoint or real provider."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from services.evaluation.suite import audit, corpus, execute, compare


@pytest.fixture(scope="module")
def batch(tmp_path_factory):
    root = tmp_path_factory.mktemp("trial")
    return execute(root, repeats=2)


def test_frozen_suite(batch):
    baseline, candidate = batch
    assert not audit(baseline) and not audit(candidate)
    assert len(baseline.rows) == len(candidate.rows) == len(corpus().cases) * 2
    assert len({r.trace_id for r in baseline.rows + candidate.rows}) == len(baseline.rows) * 2
    assert {item.split for item in corpus().cases} == {"development", "regression", "holdout"}
    result = compare(*batch)
    assert result["passed"] and result["comparable"] and len(result["pairs"]) == len(baseline.rows)
    assert all(row["delta"]["input_tokens"] in (None, 0) for row in result["pairs"])
    assert not any("SYNTHETIC_PRIVATE_MARKER" in r.model_dump_json() for r in batch)
    rows = {row.case: row for row in candidate.rows}
    assert rows["retry"].scores["input_tokens"] == 160
    assert rows["retry"].scores["retry_input_tokens"] == 60
    assert rows["pending"].scores["billed_micros"] is None
    assert rows["unauthorized"].scores["authorization_denied"] == 1
    assert rows["missing"].checks == ["rejected_incomplete"]
    assert rows["resume"].checks == ["same_attempt"]
    assert rows["timeout"].sample.attempts[0].steps[1].kind == "timeout"
    assert rows["cancel"].scores["final_pass"] == 0
    assert rows["retry"].context.evidence == "VERIFIED"
    assert rows["retry"].context.reason == "NOT_REQUESTED"


@pytest.mark.parametrize("fault", ["drop", "empty", "doubled", "missing_score", "lost_evidence",
                                   "unknown", "unauthorized", "wrong_hash", "evaluator_error"])
def test_negative_gate(batch, fault):
    base, variant = (arm.model_copy(deep=True) for arm in batch)
    row = next(row for row in variant.rows if row.case == "retry")
    if fault == "drop":
        variant.rows.pop()
    elif fault == "empty":
        variant.rows.clear()
    elif fault == "doubled":
        row.scores["input_tokens"] *= 2
    elif fault == "missing_score":
        row.scores.pop("final_pass")
    elif fault == "lost_evidence":
        row.sample.attempts[-1].evidence = False
    elif fault == "unknown":
        row.context.evidence = "UNKNOWN"
    elif fault == "unauthorized":
        row.sample.authorization = "VIOLATION"
    elif fault == "wrong_hash":
        variant.dataset_hash = "0" * 64
    elif fault == "evaluator_error":
        row.error = "EVALUATOR_FAILED"
    report = compare(base, variant)
    assert not report["passed"] and report["failures"]
    if fault == "wrong_hash":
        assert not report["comparable"]


def test_ci_exit_and_independent_replay(tmp_path):
    root = Path(__file__).resolve().parents[2]
    for failure in (True, False):
        out = tmp_path / str(failure)
        cmd = [sys.executable, "-B", "-m", "services.evaluation", "run", "--out", str(out)]
        if failure:
            cmd.extend(["--fault", "double-count"])
        result = subprocess.run(cmd, cwd=root, capture_output=True, timeout=80)
        assert result.returncode == int(failure), result.stderr
        report = json.loads((out / "comparison.json").read_text(encoding="utf-8"))
        assert report["passed"] == (not failure)
        if failure:
            assert any("retry" in item and "input_tokens" in item for item in report["failures"])
        else:
            replay = subprocess.run([*cmd[:4], "verify", "--out", str(out)],
                                    cwd=root, capture_output=True, timeout=20)
            assert replay.returncode == 0, replay.stderr
            assert "SYNTHETIC_PRIVATE_MARKER" not in str(result.stdout + result.stderr)
            assert all("SYNTHETIC_PRIVATE_MARKER" not in path.read_text(encoding="utf-8")
                       for path in out.glob("*.json"))
    assert "CEO_AGENT_DB" not in os.environ or "trial" not in os.environ["CEO_AGENT_DB"]


def test_review_step_and_frozen_sequence_are_mandatory(batch):
    base, candidate = (a.model_copy(deep=True) for a in batch)
    row = next(r for r in candidate.rows if r.case == "retry")
    row.sample.attempts[0].steps.pop()
    assert not compare(base, candidate)["passed"]


def test_planning_pairs_do_not_drop_skip_negative_or_missing(batch):
    from services.evaluation.suite import group_planning

    arms = {}
    for arm in ("A", "B", "C"):
        rows = [row.model_copy(deep=True) for row in batch[0].rows]
        for row in rows:
            row.context.strategy = arm
            row.context.reason = "SKIP" if arm == "C" else "NOT_REQUESTED"
            row.context.cost_owner = "PLANNING"
            row.context.score_version = "innovation-v1"
        arms[arm] = rows
    pairs = group_planning(arms)
    assert len(pairs) == len(batch[0].rows)
    arms["B"][0].context.evidence = "UNKNOWN"
    with pytest.raises(ValueError, match="missing"):
        group_planning(arms)
    arms["B"].pop(0)
    with pytest.raises(ValueError, match="pair"):
        group_planning(arms)


@pytest.mark.parametrize("fault", ["failed_pass", "repeated_ref", "missing_timeout_trace", "cancelled_usage"])
def test_no_success_on_inconsistent_terminal_receipts(batch, fault):
    base, candidate = (arm.model_copy(deep=True) for arm in batch)
    attempts = {r.case: r.sample.attempts[0] for r in candidate.rows}
    direct = attempts["direct"]
    if fault == "failed_pass":
        direct.status = "FAILED"
    elif fault == "repeated_ref":
        direct.steps[1].ref = direct.steps[0].ref
    elif fault == "missing_timeout_trace":
        attempts["timeout"].trace = None
    elif fault == "cancelled_usage":
        attempts["cancel"].status = "RUNNING"
    assert not compare(base, candidate)["passed"]


def test_no_borrowing_receipts_across_projects(batch):
    base, candidate = (arm.model_copy(deep=True) for arm in batch)
    a, b = base.rows[0].sample.attempts[0], candidate.rows[0].sample.attempts[0]
    b.steps[0].ref = a.steps[0].ref
    assert not compare(base, candidate)["passed"]
    candidate.rows[0].sample.attempts[0] = base.rows[0].sample.attempts[0]
    assert not compare(base, candidate)["passed"]
