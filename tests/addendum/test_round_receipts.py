"""Test the same HTTP read path as the project brief; no real owner or model is invoked."""
from copy import deepcopy
import json

from tests.addendum.test_outcome_observations import live

from services.control_plane.round_receipts import approval, order_trail, project_trail
from tests.addendum.test_owner_session import install, tab
from tests.addendum.test_role_workbench import pilot, review, run, send_result, team


def test_round_receipts_follow_the_actual_work_order_without_dispatching(team, tmp_path):
    p = team
    http = install(tmp_path, p.instance)
    url = "/api/v1/workbench/projects/" + p.pid
    def read():
        before = p.db.events(p.pid)["latest_cursor"]
        r = http.get(url, headers=tab())
        assert r.status_code == 200, r.text
        trail = r.json()["board"]["receipt_trail"]
        assert before == p.db.events(p.pid)["latest_cursor"]
        assert trail["project_id"] == p.pid and trail["intent"]["status"] == "RECORDED"
        assert trail["approval"]["status"] == "RECORDED"
        assert trail["owner_acceptance"]["status"] == "UNVERIFIED"
        assert not any(token in json.dumps(trail) for token in ("lease_id", "fencing_token", "provider_session_id", "storage_path"))
        return next(o for o in trail["orders"] if o["task_id"] == p.first)
    assert read()["first_gap"] == "claim"
    run(p, "developer", "claim", key="current-claim")
    assert read()["first_gap"] == "start"
    run(p, "developer", "start")
    assert read()["first_gap"] == "submission"
    send_result(p)
    assert read()["first_gap"] == "independent_review"
    review(p)
    assert read()["first_gap"] is None
    assert read()["steps"]["independent_review"]["reason"] == "INDEPENDENT_PASS"


def test_old_scope_and_cross_attempt_evidence_do_not_pass(team, tmp_path):
    p = team
    run(p, "developer", "claim", key="current-claim")
    run(p, "developer", "start")
    send_result(p)
    review(p)
    from services.control_plane import workbench_roles
    state = p.db.get("planning_cases", p.pid)
    old = deepcopy(state)
    old["engineering"]["receipt"]["iteration"] = {"id": "previous"}
    assert approval(old, {"implementation":{"status":"COMPLETED"}}, p.instance)["status"] == "CONFLICT"
    row = next(o for o in workbench_roles.board(p.db,p.pid,workbench_roles.OWNER)["orders"] if o["task_id"] == p.first)
    binding = state["bindings"][p.first]
    assert order_trail(p.db,p.pid,state["engineering"],row,{"handoff":{"version":-1}})["steps"]["claim"]["status"] == "CONFLICT"
    assert order_trail(p.db,p.pid,state["engineering"],dict(row,review_id="other-review"),binding)["steps"]["independent_review"]["status"] == "CONFLICT"
    changed = dict(row, deliveries=["foreign-artifact"])
    result = order_trail(p.db, p.pid, state["engineering"], changed, binding)
    assert result["steps"]["submission"]["status"] == "CONFLICT"
    assert result["steps"]["independent_review"]["status"] != "RECORDED"
    missing_start = {**state["engineering"], "started":{}}
    assert order_trail(p.db,p.pid,missing_start,row,binding)["first_gap"] == "start"
    assert order_trail(p.db,"another-project",state["engineering"],row,binding)["steps"]["dispatch"]["status"] == "CONFLICT"


def test_unattributed_approval_is_not_a_first_round_receipt(live):
    p, client, url, headers = live
    original = p.db.get("planning_cases", p.pid)
    assert "iteration" not in original["engineering"]
    cursor = p.db.events(p.pid)["latest_cursor"]

    def read():
        response = client.get(url, headers=headers)
        assert response.status_code == 200
        return response.json()["board"]["receipt_trail"]

    assert read()["approval"]["status"] == "RECORDED"
    try:
        changed = deepcopy(original)
        for value in ({"workspace": "rounds/previous"}, {}, None, {"id": " "}, {"id": 7}, "previous"):
            changed["engineering"]["receipt"]["iteration"] = value
            p.db.put("planning_cases", changed)
            trail = read()
            assert trail["iteration_id"] is None and trail["intent"]["status"] == "RECORDED"
            assert trail["approval"] == {"status": "UNVERIFIED", "reason": "ROUND_ID_UNAVAILABLE", "ref": None}
            assert read() == trail and p.db.get("planning_cases", p.pid) == changed
    finally:
        p.db.put("planning_cases", original)
    assert read()["approval"]["status"] == "RECORDED"
    assert p.db.events(p.pid)["latest_cursor"] == cursor


def test_round_binding_needs_an_identifiable_unchanged_iteration(team):
    p = team
    state = p.db.get("planning_cases", p.pid)
    work = state["engineering"]
    result = {"implementation": {"status": "ACTIVE"}}
    work["iteration"] = work["receipt"]["iteration"] = {"workspace": "rounds/current"}
    trail = project_trail(p.db, state, result, {"orders": []}, p.instance)
    for key in ("intent", "approval"):
        assert trail[key] == {"status": "UNVERIFIED", "reason": "ROUND_ID_UNAVAILABLE", "ref": None}
    work["iteration"] = {"id": "current", "workspace": "rounds/current"}
    work["receipt"]["iteration"] = dict(work["iteration"])
    assert approval(state, result, p.instance)["status"] == "RECORDED"
    work["receipt"]["iteration"]["workspace"] = "rounds/other"
    assert approval(state, result, p.instance)["status"] == "CONFLICT"


def test_compiled_workbench_over_loopback(team):
    """Opt-in browser gate: no external model, real Kernel socket and compiled UI."""
    import os
    import socket
    import subprocess
    import threading
    import time
    from pathlib import Path
    import pytest
    import uvicorn
    from services.control_plane import local_workbench
    from services.control_plane.main import create_app
    from tests.addendum.test_reviewed_dispatch import BUILD

    if os.environ.get("KERNEL_ROUND_BROWSER") != "1":
        pytest.skip("set KERNEL_ROUND_BROWSER=1 after building the UI and installing Playwright Chromium")
    p = team
    run(p, "developer", "claim", key="isolated-browser")
    baseline = p.db.events(p.pid)["latest_cursor"]
    web = Path(__file__).resolve().parents[2] / "apps" / "web"
    app = create_app()
    local_workbench.install(app, web / "dist", BUILD, p.instance)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=2))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            wait = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < wait:
                time.sleep(0.05)
            assert server.started
            url = f"http://127.0.0.1:{sock.getsockname()[1]}/briefing?project={p.pid}"
            subprocess.run(["node", "e2e/round-trail-smoke.mjs", url], cwd=web, check=True, timeout=30)
            assert p.db.events(p.pid)["latest_cursor"] == baseline
            run(p, "developer", "start")
            record = send_result(p)
            review(p)
            cursor = p.db.events(p.pid)["latest_cursor"]
            primary = Path(p.db.get("artifacts", record["artifact_ids"][0])["storage_path"])
            backup = primary.with_suffix(".offstage")
            primary.rename(backup)
            try:
                subprocess.run(["node", "e2e/round-trail-smoke.mjs", url, "missing"], cwd=web, check=True, timeout=30)
                primary.write_bytes(b"changed synthetic browser sample")
                subprocess.run(["node", "e2e/round-trail-smoke.mjs", url, "changed"], cwd=web, check=True, timeout=30)
                assert p.db.events(p.pid)["latest_cursor"] == cursor
            finally:
                backup.replace(primary)
        finally:
            server.should_exit = True
            thread.join(8)

def test_reviewed_evidence_is_reverified_on_each_http_read(live, monkeypatch):
    from pathlib import Path
    p, client, url, headers = live
    run(p, "developer", "claim", key="reviewed-version")
    run(p, "developer", "start")
    sent = send_result(p)
    result = review(p)
    aid, eid = sent["artifact_ids"][0], sent["evidence_ids"][0]
    original_evidence = p.db.get("evidence", eid)
    original = Path(p.db.get("artifacts", aid)["storage_path"])
    receipt = p.db.get("host_reviews", result["review_id"])
    original_events = p.db.events(p.pid)["latest_cursor"]

    def read(extra=""):
        response = client.get(url + extra, headers=headers)
        assert response.status_code == 200
        trail = response.json()["board"]["receipt_trail"]
        row = next(o for o in trail["orders"] if o["task_id"] == p.first)
        assert str(original) not in response.text and "storage_path" not in json.dumps(trail)
        assert row["historical_review_ref"] == result["review_id"]
        assert p.db.get("host_reviews", result["review_id"]) == receipt
        assert original_events == p.db.events(p.pid)["latest_cursor"]
        return row

    assert read()["first_gap"] is None
    # Identical IDs; only the statement changes after independent review.
    p.db.update("evidence", eid, {"statement": "changed since the independent review"})
    stale = read()
    assert stale["first_gap"] == "submission"
    for stage in ("submission", "independent_review"):
        assert stale["steps"][stage] == {"status":"CONFLICT", "reason":"REVIEWED_EVIDENCE_CHANGED", "ref":None}
    p.db.put("evidence", original_evidence)
    assert read()["steps"]["independent_review"]["status"] == "RECORDED"

    def blocked(status, reason):
        for suffix in ("", "?verify_order=" + p.first):
            row = read(suffix)
            assert row["first_gap"] == "submission"
            for stage in ("submission", "independent_review"):
                assert row["steps"][stage] == {"status": status, "reason": reason, "ref": None}

    content = original.read_bytes()
    original.write_bytes(b"same receipt; different content")
    try:
        blocked("CONFLICT", "ORIGINAL_DIGEST_MISMATCH")
    finally:
        original.write_bytes(content)
    moved = original.with_suffix(".held-for-test")
    original.rename(moved)
    try:
        blocked("UNVERIFIED", "ORIGINAL_MISSING")
    finally:
        moved.rename(original)
    # Filesystem can deny an open, or the original can vanish after stat.
    for error, reason in ((PermissionError, "ORIGINAL_UNAVAILABLE"), (FileNotFoundError, "ORIGINAL_MISSING")):
        with monkeypatch.context() as patch:
            opener = Path.open
            def unavailable(path, *args, **kwargs):
                if path == original:
                    raise error(str(original))
                return opener(path, *args, **kwargs)
            patch.setattr(Path, "open", unavailable)
            blocked("UNVERIFIED", reason)
    restored = read()
    assert restored["first_gap"] is None
    assert restored["steps"]["submission"]["ref"] == aid
    assert restored["steps"]["independent_review"]["ref"] == result["review_id"]
    assert client.get(url + "?verify_order=not-a-bound-order", headers=headers).status_code == 404


def test_budget_is_unknown_and_focused_read_uses_the_same_gate(team, tmp_path, monkeypatch):
    from services.control_plane import round_receipts
    p = team
    run(p, "developer", "claim", key="bounded")
    run(p, "developer", "start")
    send_result(p)
    review(p)
    client = install(tmp_path, p.instance)
    url = "/api/v1/workbench/projects/" + p.pid
    def read(extra=""):
        return client.get(url + extra, headers=tab()).json()["board"]["receipt_trail"]["orders"][0]
    monkeypatch.setattr(round_receipts,"read_budget",lambda focused=False: {"bytes": 1024 if focused else 1,"files":1})
    assert read()["steps"]["independent_review"] == {"status":"UNVERIFIED","reason":"VERIFICATION_BUDGET","ref":None}
    assert read("?verify_order=" + p.first)["steps"]["independent_review"]["status"] == "RECORDED"
