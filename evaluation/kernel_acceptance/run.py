"""No-provider development gate. Run with python -m evaluation.kernel_acceptance.run."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from scripts.check_trial_evidence import digest


ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PIN = "c37611f957d7ad22a72ecdb057f6573f0090c8ea5bb303264f56a8a29aff8091"
SCENARIO = "tests/evaluation/test_kernel_acceptance.py"
CASES = {
    "scope_approval_idempotent": "tests/addendum/test_reviewed_dispatch.py::test_owner_scope_is_atomic_and_idempotent",
    "vote_unavailable": "tests/addendum/test_roundtable.py::test_unavailable_expert_preserves_blocker_and_no_votes",
    "sandbox_denied": "tests/addendum/test_desktop_controls.py::test_unknown_native_capability_or_sandbox_drift_refuses_approval",
    "model_interrupted": "tests/addendum/test_native_turn_faults.py::test_unknown_is_reserved_without_replay_or_publication_across_restarts",
    "lease_expired": "tests/v2_kernel/test_host.py::test_manifest_and_expired_lease_and_conflicting_duplicate",
    "lead_disconnected": "tests/addendum/test_native_reconnect.py::test_reconnect_from_return_does_not_create_tasks_or_inherit_a_claim",
    "stale_evidence": "tests/addendum/test_native_review_receipt.py::test_verify_fresh_record_against_actual_submit_not_just_the_attempt",
    "cross_project": "tests/addendum/test_exchange.py::test_cross_project_and_stale_leases_cannot_teach_or_read",
    "offline_checker": "tests/v2_kernel/test_trial_evidence.py::test_fixture_not_live_and_no_automatic_rerun",
    "duplicate_order": "tests/addendum/test_delegated_recovery.py::test_direct_dispatch_is_also_eligible_but_never_twice",
    "loopback_http": SCENARIO + "::test_real_loopback",
}


# Concrete v1 denominator, not the parameter list discovered by pytest on this run.
# A rename, addition, omission or repeated phase is a reviewable mismatch, never an inferred pass.
STALE_KEYS = ("missing_start", "other_turn", "start_time", "claim_time", "evidence_text", "turn_charge")


def inventory(browser):
    selectors = dict(CASES)
    if browser:
        selectors["chromium"] = SCENARIO + "::test_compiled_workbench"
    groups = {key: [node] for key, node in selectors.items()}
    groups["stale_evidence"] = [CASES["stale_evidence"] + "[" + tag + "]" for tag in STALE_KEYS]
    return selectors, groups


def time_now():
    return datetime.now(timezone.utc).isoformat()


class Capture:
    """Capture the actual pytest outcome, including fixture errors/skips, never a declared score."""
    def __init__(self):
        self.stages = {}
        self.observations = {}
        self.collected = []
        self.deselected = []
        self.duplicates = set()

    def pytest_collection_finish(self, session):
        self.collected = [item.nodeid for item in session.items]

    def pytest_deselected(self, items):
        self.deselected.extend(item.nodeid for item in items)

    def pytest_runtest_logreport(self, report):
        stages = self.stages.setdefault(report.nodeid, {})
        if report.when in stages:
            self.duplicates.add(report.nodeid)
        value = "skipped" if hasattr(report, "wasxfail") else report.outcome
        # A repeated success must not overwrite an already observed failure.
        if stages.get(report.when) != "failed":
            stages[report.when] = value
        for name, value in report.user_properties:
            if name == "kernel-observation":
                self.observations[report.nodeid] = value


def outcome(stages):
    if "failed" in stages.values():
        return "FAIL"
    if stages == {"setup": "passed", "call": "passed", "teardown": "passed"}:
        return "PASS"
    return "NOT_VERIFIED"


def summarize(groups, capture):
    expected = [node for nodes in groups.values() for node in nodes]
    if len(expected) != len(set(expected)):
        raise ValueError("Frozen case inventory contains duplicate node IDs.")
    selected = Counter(capture.collected)
    skipped_selection = set(capture.deselected)
    observed = set(capture.stages)
    duplicates = sorted(set(capture.duplicates) | {k for k, n in selected.items() if n > 1})
    unexpected = sorted((set(selected) | skipped_selection | observed) - set(expected))
    rows = {}
    for name, nodes in groups.items():
        statuses = {}
        for node in nodes:
            value = outcome(capture.stages.get(node, {}))
            if value != "FAIL" and (selected[node] != 1 or node in skipped_selection or node in duplicates):
                value = "NOT_VERIFIED"
            statuses[node] = value
        values = set(statuses.values())
        row = {"status": "FAIL" if "FAIL" in values else "PASS" if values == {"PASS"} else "NOT_VERIFIED",
               "cases": statuses, "layer": "isolated_kernel" if name in ("loopback_http", "chromium") else "synthetic_contract"}
        if row["layer"] == "isolated_kernel":
            if nodes[0] in capture.observations:
                row["observed"] = capture.observations[nodes[0]]
            elif row["status"] == "PASS":
                row["status"] = "NOT_VERIFIED"
        rows[name] = row
    if "chromium" not in groups:
        rows["chromium"] = {"status": "NOT_RUN", "layer": "isolated_kernel"}
    counts = {"expected_count": len(expected), "collected_count": len(capture.collected),
              "reported_count": len(observed), "missing_selection": sorted(set(expected) - set(selected)),
              "missing_reports": sorted(set(expected) - observed), "deselected": sorted(skipped_selection),
              "duplicates": duplicates, "unexpected": unexpected}
    return rows, counts


def revision(*args):
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True,
                          text=True).stdout.strip()


def read_frozen(path):
    if digest(path) != PIN:
        raise ValueError("Public v1 freeze changed; create a new protocol rather than rescoring v1.")
    return json.loads(path.read_text(encoding="utf-8"))


def run(path, browser):
    path = path.resolve()
    if path.is_relative_to(ROOT):
        raise ValueError("Store local receipts outside this checkout.")
    protocol = HERE / "protocol-v1.json"
    spec = read_frozen(protocol)
    cases, groups = inventory(browser)
    capture = Capture()
    initial, counts = summarize(groups, capture)
    report = {"schema": 1, "protocol_sha256": digest(protocol), "split": spec["split"],
              "revision": revision("rev-parse", "HEAD"),
              "dirty_at_start": bool(revision("status", "--porcelain")),
              "environment": {"python": sys.version.split()[0], "platform": sys.platform},
              "started_at": time_now(), "status": "INTERRUPTED_OR_RUNNING",
              "real_host": "NOT_RUN", "cross_host_recovery": "NOT_RUN", "independent_holdout": "NOT_RUN",
              "manual_multi_codex": "NOT_RUN", "human_production": "NOT_RUN",
              "real_world_metrics": {k: None for k in spec["metrics"]}, "effectiveness_claim": False,
              "checks": initial, "inventory": counts, "browser_required": browser}
    with path.open("x+", encoding="utf-8") as stream:
        def write():
            stream.seek(0)
            json.dump(report, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.truncate()
            stream.flush()
        write()
        # No caller-supplied tests, report ingestion, models, services or host credentials.
        old = Path.cwd()
        os.chdir(ROOT)
        try:
            code = int(pytest.main(["-q", "-o", "addopts=", "-p", "no:cacheprovider",
                                    *cases.values()], plugins=[capture]))
        finally:
            os.chdir(old)
        rows, counts = summarize(groups, capture)
        ok = (code == 0 and not any(counts[k] for k in
              ("missing_selection", "missing_reports", "deselected", "duplicates", "unexpected"))
              and all(rows[k]["status"] == "PASS" for k in groups))
        report.update(finished_at=time_now(), status="SELECTED_DEV_CHECKS_PASSED" if ok else "NOT_VERIFIED",
                      pytest_exit=code, checks=rows, inventory=counts)
        write()
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new report file outside the checkout")
    parser.add_argument("--browser", action="store_true", help="require a prepared, compiled UI and local Chromium")
    args = parser.parse_args()
    try:
        return run(args.out, args.browser)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"evaluation did not finish: {exc}\n")


if __name__ == "__main__":
    sys.exit(main())
