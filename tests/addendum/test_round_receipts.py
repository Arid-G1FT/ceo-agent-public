"""Test the same HTTP read path as the project brief; no real owner or model is invoked."""
from copy import deepcopy
import json

from services.control_plane.round_receipts import approval, order_trail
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
        finally:
            server.should_exit = True
            thread.join(8)
