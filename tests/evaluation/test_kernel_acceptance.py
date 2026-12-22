"""Same disposable project at every step. This never talks to the user's host or a provider."""
from datetime import datetime
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn

from services.control_plane.local_workbench import install
from services.control_plane.main import create_app
from tests.addendum.conftest import lab  # noqa: F401 -- imported fixture
from tests.addendum.test_reviewed_dispatch import BUILD, pilot, reviewed, verified, view
from tests.addendum.test_role_workbench import run
from evaluation.kernel_acceptance.run import HERE, ROOT, outcome, read_frozen


def http(port, path, method="GET", body=None):
    origin = f"http://127.0.0.1:{port}"
    conn = HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.request(method, path, None if body is None else json.dumps(body),
                     {"Origin": origin, "Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status in (200, 201), f"{method} {path.split('?')[0]}: {response.status}"
        return json.loads(response.read())
    finally:
        conn.close()


def inspect_browser(port, project, task, phase):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "SYSTEMROOT", "TEMP", "TMP", "LOCALAPPDATA", "USERPROFILE", "HOME", "PLAYWRIGHT_BROWSERS_PATH"}}
    output = subprocess.check_output(["node", str(HERE / "observe.mjs"), f"http://127.0.0.1:{port}",
                                      project, task, phase], cwd=ROOT / "apps/web", env=env, timeout=45)
    observed = json.loads(output)
    assert observed["matched_task"] == task and observed["phase"] == phase
    return observed


def scenario(p, tmp, patch, record, browser):
    assert Path(os.environ["CEO_AGENT_DB"]).resolve() == (tmp / "kernel.db").resolve()
    dist = ROOT / "apps/web/dist" if browser else tmp / "api-shell"
    if not browser:
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("<head></head>", encoding="utf-8")
    assert (dist / "index.html").is_file(), "Build the locked workbench before --browser."
    app = create_app()
    install(app, dist, BUILD, p.instance)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(32)
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off", log_level="error"))
        thread = Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            until = monotonic() + 8
            while not server.started and monotonic() < until:
                sleep(.02)
            assert server.started
            exercise(p, patch, record, browser, port)
        finally:
            server.should_exit = True
            thread.join(timeout=8)
            assert not thread.is_alive()


def check_projection(trail, pid, row):
    order, = [o for o in trail["orders"] if o["task_id"] == row["task_id"]]
    assert trail["project_id"] == pid and order["attempt_id"] == row["attempt_id"]
    assert trail["owner_acceptance"]["status"] != "RECORDED"  # no actual person in this fixture
    names = ["dispatch", "claim", "start", "submission", "independent_review"]
    prefix = ["DISPATCHED", "CLAIMED", "RUNNING", "SUBMITTED", "DONE"].index(row["phase"]) + 1
    refs = [row["task_id"], row["attempt_id"], row["attempt_id"],
            (row["deliveries"] or [None])[0], row["review_id"]]
    for i, name in enumerate(names):
        evidence = order["steps"][name]
        if i < prefix:
            assert evidence["status"] == "RECORDED" and refs[i] and evidence["ref"] == refs[i]
        else:
            assert evidence["status"] == "MISSING" and not evidence.get("ref")
    assert order["first_gap"] == (names[prefix] if prefix < len(names) else None)
    return {"first_gap": order["first_gap"], "refs": {name: order["steps"][name]["ref"] for name in names}}


def exercise(p, patch, record, browser, port):
    spec = read_frozen(HERE / "protocol-v1.json")
    base = "/api/v1/workbench/projects"
    request = {"key": "public-learning-pack", "goal": spec["task"]}
    created = http(port, base, "POST", request)
    p.pid = created["project_id"]
    assert http(port, base, "POST", request)["project_id"] == p.pid
    path = f"{base}/{p.pid}"
    http(port, path + "/scope", "PUT", {"version": created["version"], "scope": "Offline index and note. No release."})
    # Existing offline planning helper: real Kernel gates, synthetic seats/plan/owner.
    reviewed(p)
    confirmations = []
    verified(patch, lambda *_: confirmations.append(True))
    decision = {"action": "approve", "digest": view(p)["digest"]}
    assert http(port, path + "/owner", "POST", decision) == http(port, path + "/owner", "POST", decision)
    assert len(confirmations) == 1
    assigned = http(port, path)["board"]["orders"]
    p.first, p.last = [item["task_id"] for item in assigned]
    assert len({item["receiver"] for item in assigned}) == 2
    p.claims = {}
    report = {"project_id": p.pid, "verifier_fixture_calls": len(confirmations),
              "approval_digest": decision["digest"], "checkpoints": [], "event_receipts": [],
              "real_owner_acceptance": "NOT_RUN", "host_sessions": "NOT_RUN"}
    # Store partial observations even when a later step fails.
    record("kernel-observation", report)

    def checkpoint(task, phase):
        board = http(port, path)["board"]
        row, = [o for o in board["orders"] if o["task_id"] == task]
        observation = {"task_id": task, "expected_phase": phase, "observed_phase": row["phase"],
                       "attempt_id": row["attempt_id"], "artifact_ids": row["deliveries"], "review_id": row["review_id"]}
        report["checkpoints"].append(observation)
        assert row["phase"] == phase
        if task in p.claims:
            assert row["attempt_id"] == p.claims[task]
        if browser and task == p.first and phase in ("CLAIMED", "RUNNING", "SUBMITTED", "DONE"):
            observation["chromium"] = inspect_browser(port, p.pid, task, phase)
        # The public Kernel now provides this projection: a missing endpoint field is a regression.
        trail = board["receipt_trail"]
        if phase != "DEPENDENCY":
            observation["receipt_trail"] = check_projection(trail, p.pid, row)
        return row

    checkpoint(p.first, "DISPATCHED")
    checkpoint(p.last, "DEPENDENCY")
    for idx, (role, task) in enumerate((("developer", p.first), ("worker", p.last))):
        original = spec["artifacts"][idx]
        target = run(p, role, "claim", task, key="claim")
        assert run(p, role, "claim", task, key="claim") == target
        checkpoint(task, "CLAIMED")
        run(p, role, "start", task)
        checkpoint(task, "RUNNING")
        payload = dict(key="submit", summary="Deliver original", artifacts=[
            {"name": "learning.md", "content": original, "statement": "One frozen item"}])
        sent = run(p, role, "submit", task, **payload)
        assert run(p, role, "submit", task, **payload) == sent
        queued = checkpoint(task, "SUBMITTED")
        assert queued["deliveries"] == sent["artifact_ids"] and not queued["review_id"]
        source = run(p, "judge", "inspect", task)
        artifact, = source["artifacts"]
        assert artifact["content"] == original and artifact["sha256"] == hashlib.sha256(original.encode()).hexdigest()
        accepted = run(p, "judge", "review", task, key="review", conclusion="PASSED",
                       reason="Read exact original learning item", digest=source["digest"])
        assert accepted["conclusion"] == "PASSED" and checkpoint(task, "DONE")["review_id"] == accepted["review_id"]
    # A historical pass is not a current pass after evidence changes, even with the same IDs.
    # Inject only in this disposable scenario after both original reviews and restore in finally.
    evidence_id, = sent["evidence_ids"]
    original_evidence = p.db.get("evidence", evidence_id)
    try:
        p.db.update("evidence", evidence_id, {"statement": "synthetic post-review change"})
        snapshot = http(port, path)["board"]
        altered, = [o for o in snapshot["receipt_trail"]["orders"] if o["task_id"] == task]
        assert altered["attempt_id"] == sent["attempt_id"] and altered["historical_review_ref"] == accepted["review_id"]
        assert altered["first_gap"] == "submission"
        for step in ("submission", "independent_review"):
            assert altered["steps"][step] == {"status": "CONFLICT", "ref": None, "reason": "REVIEWED_EVIDENCE_CHANGED"}
        report["evidence_drift"] = {"observed_gap": altered["first_gap"], "retained_review": altered["historical_review_ref"],
                                    "current_review_status": altered["steps"]["independent_review"]["status"]}
    finally:
        p.db.put("evidence", original_evidence)
    restored = http(port, path)["board"]["receipt_trail"]
    final, = [o for o in restored["orders"] if o["task_id"] == task]
    assert final["first_gap"] is None and final["steps"]["independent_review"]["ref"] == accepted["review_id"]
    assert final["steps"]["independent_review"]["status"] == "RECORDED"
    report["evidence_drift"]["restored_review"] = final["steps"]["independent_review"]["ref"]
    event_page = http(port, f"/api/v1/projects/{p.pid}/events?limit=1000")
    assert event_page["next_cursor"] == event_page["latest_cursor"]
    for tid, aid in p.claims.items():
        bound = [e for e in event_page["items"] if e["payload"].get("attempt_id") == aid]
        for name in ("HOST_ATTEMPT_CLAIMED", "WORKBENCH_UPDATED", "HOST_RESULT_SUBMITTED", "HOST_REVIEW_SUBMITTED"):
            entry, = [e for e in bound if e["event_type"] == name and
                      (name != "WORKBENCH_UPDATED" or e["payload"].get("operation") == "start")]
            if name == "HOST_REVIEW_SUBMITTED":
                assert entry["payload"]["independent"] is True and entry["payload"]["accepted"] is True
            report["event_receipts"].append({"task_id": tid, "attempt_id": aid, "type": name,
                                           "ref": entry["event_id"], "at": entry["created_at"]})
    assert len(p.claims) == len(set(p.claims.values())) == 2
    assert len({e["ref"] for e in report["event_receipts"]}) == 8
    marks = report["checkpoints"]
    beginnings = [e for e in event_page["items"] if e["event_type"] == "WORKBENCH_UPDATED"
                  and e["payload"].get("stage") == "SCOPING" and e["payload"].get("version") == created["version"]]
    assert len(beginnings) == 1
    started = next(e for e in report["event_receipts"] if e["type"] == "WORKBENCH_UPDATED")
    elapsed = datetime.fromisoformat(started["at"]) - datetime.fromisoformat(beginnings[0]["created_at"])
    report["isolated_technical_metrics"] = {
        "registration_event": beginnings[0]["event_id"], "first_start_event": started["ref"],
        "kernel_register_to_start_seconds": elapsed.total_seconds() if elapsed.total_seconds() >= 0 else None,
        "http_matched": sum(m["observed_phase"] == m["expected_phase"] for m in marks),
        "http_compared": len(marks),
        "browser_compared": sum("chromium" in m for m in marks) if browser else None,
        "distinct_executors": len({o["receiver"] for o in assigned}),
    }
    assert http(port, path)["board"]["project_status"] == "COMPLETED"


def test_real_loopback(pilot, tmp_path, monkeypatch, record_property):
    scenario(pilot, tmp_path, monkeypatch, record_property, False)


def test_compiled_workbench(pilot, tmp_path, monkeypatch, record_property):
    scenario(pilot, tmp_path, monkeypatch, record_property, True)


@pytest.mark.parametrize("stages, expected", [
    ({}, "NOT_VERIFIED"), ({"call": "passed"}, "NOT_VERIFIED"),
    ({"setup": "passed", "call": "passed", "teardown": "failed"}, "FAIL"),
    ({"setup": "passed", "call": "skipped", "teardown": "passed"}, "NOT_VERIFIED"),
    ({"setup": "passed", "call": "passed", "teardown": "passed"}, "PASS")])
def test_no_missing_or_skipped_green(stages, expected):
    assert outcome(stages) == expected

def test_mutated_public_freeze_refused(tmp_path):
    candidate = tmp_path / "protocol.json"
    candidate.write_bytes((HERE / "protocol-v1.json").read_bytes() + b" ")
    with pytest.raises(ValueError, match="freeze changed"):
        read_frozen(candidate)


def test_independent_custody_keeps_failures_and_refuses_changed_candidate(tmp_path, monkeypatch):
    from evaluation.kernel_acceptance import holdout
    import evaluation.kernel_acceptance.run as runner
    git = tmp_path / "candidate"
    git.mkdir()
    for args in (["init", "-q"], ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                 "commit", "-qm", "initial", "--allow-empty"]):
        subprocess.run(["git", *args], cwd=git, check=True)
    monkeypatch.setattr(runner, "ROOT", git)
    monkeypatch.setattr(holdout, "ROOT", git)
    commit = runner.revision("rev-parse", "HEAD")
    parts = [f"{k}={commit}" for k in "ABCDE"]
    a, b = tmp_path / "inputs", tmp_path / "rubric"
    a.write_text("public fixture only")
    b.write_text("different rubric fixture")
    directory = tmp_path / "custody"
    pin = holdout.seal(directory, a, b)
    with pytest.raises(FileExistsError):
        holdout.seal(directory, a, b)
    with pytest.raises(ValueError, match="digest"):
        holdout.lock(directory, "0"*64, parts)
    with pytest.raises(ValueError, match="Missing"):
        holdout.lock(directory, pin, parts[:2])
    lock = holdout.lock(directory, pin, parts)
    (git / "dirty").touch()
    with pytest.raises(ValueError, match="changed"):
        holdout.reveal(directory, pin, lock, a, b)
    (git / "dirty").unlink()
    a.write_text("different from seal")
    with pytest.raises(ValueError, match="failure retained"):
        holdout.reveal(directory, pin, lock, a, b)
    a.write_text("public fixture only")
    with pytest.raises(FileExistsError):
        holdout.reveal(directory, pin, lock, a, b)
    failed = json.loads((directory / "reveal.json").read_bytes())
    assert failed["status"] == "REVEAL_MISMATCH" and failed["scored"] is False
    other = tmp_path / "independent-fixture"
    pin = holdout.seal(other, a, b)
    lock = holdout.lock(other, pin, parts)
    assert len(holdout.reveal(other, pin, lock, a, b)) == 64
    stored = (other / "reveal.json").read_text()
    assert "DIGEST_MATCHED_NOT_SCORED" in stored and "public fixture only" not in stored and str(a) not in stored

def test_frozen_browser_and_http_inventory_and_duplicate_reports():
    from types import SimpleNamespace
    from evaluation.kernel_acceptance.run import inventory, summarize, Capture, STALE_KEYS
    assert len(STALE_KEYS) == 6
    for browser, denominator in ((True, 17), (False, 16)):
        _, groups = inventory(browser)
        capture = Capture()
        rows, counts = summarize(groups, capture)
        assert counts["expected_count"] == len(counts["missing_reports"]) == denominator
        assert list(rows["stale_evidence"]["cases"].values()) == ["NOT_VERIFIED"] * 6
        assert rows["chromium"]["status"] == ("NOT_VERIFIED" if browser else "NOT_RUN")
        for node in [n for nodes in groups.values() for n in nodes]:
            capture.collected.append(node)
            for phase in ("setup", "call", "teardown"):
                capture.pytest_runtest_logreport(SimpleNamespace(
                    nodeid=node, when=phase, outcome="passed", user_properties=[]))
        first = groups["stale_evidence"][0]
        capture.pytest_runtest_logreport(SimpleNamespace(nodeid=first, when="call",
                                                       outcome="passed", user_properties=[]))
        capture.collected.extend(["never-in-v1", first])
        rows, counts = summarize(groups, capture)
        assert counts["unexpected"] == ["never-in-v1"] and counts["duplicates"] == [first]
        assert rows["stale_evidence"]["cases"][first] == "NOT_VERIFIED"
        for repeated in ("failed", "passed"):
            capture.pytest_runtest_logreport(SimpleNamespace(nodeid=first, when="call",
                                                           outcome=repeated, user_properties=[]))
        assert summarize(groups, capture)[0]["stale_evidence"]["cases"][first] == "FAIL"


@pytest.mark.parametrize("mode", ["one-deselected", "none-collected", "one-skipped"])
def test_cli_retains_all_expected_cases_on_deselection_or_skip(tmp_path, mode):
    import sys
    from evaluation.kernel_acceptance.run import CASES
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTEST_CURRENT_TEST", None)
    if mode == "one-deselected":
        env["PYTEST_ADDOPTS"] = '-k "not turn_charge"'
    elif mode == "none-collected":
        env["PYTEST_ADDOPTS"] = "-k no_such_frozen_kernel_case"
    else:
        # Normal pytest skip, no test override and no model or production process.
        plugin = tmp_path / "skip_one.py"
        plugin.write_text("import pytest\ndef pytest_collection_modifyitems(items):\n"
                          "    for item in items:\n"
                          "        if item.nodeid.endswith('[turn_charge]'):\n"
                          "            item.add_marker(pytest.mark.skip(reason='injected skip'))\n", encoding="utf-8")
        env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), env.get("PYTHONPATH", "")])
        env["PYTEST_ADDOPTS"] = "-p skip_one"
    output = tmp_path / "report.json"
    completed = subprocess.run([sys.executable, "-B", "-m", "evaluation.kernel_acceptance.run", "--out", str(output)],
                               cwd=ROOT, env=env, capture_output=True, timeout=100)
    assert completed.returncode == 1, completed.stdout[-512:]
    report = json.loads(output.read_bytes())
    info = report["inventory"]
    assert report["status"] == "NOT_VERIFIED" and info["expected_count"] == 16
    assert report["checks"]["chromium"]["status"] == "NOT_RUN"
    stale = report["checks"]["stale_evidence"]
    dropped = CASES["stale_evidence"] + "[turn_charge]"
    assert stale["status"] == "NOT_VERIFIED" and len(stale["cases"]) == 6
    assert stale["cases"][dropped] == "NOT_VERIFIED"
    if mode == "one-deselected":
        assert info["deselected"] == info["missing_reports"] == [dropped]
    elif mode == "none-collected":
        assert len(info["missing_reports"]) == 16 and info["collected_count"] == 0
    else:
        assert info["collected_count"] == info["reported_count"] == 16 and not info["missing_reports"]
