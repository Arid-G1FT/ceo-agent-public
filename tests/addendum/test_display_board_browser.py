"""Opt-in real isolated engineering-board phases in both display themes."""
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

from services.control_plane.main import create_app
from services.control_plane.local_workbench import install
from tests.addendum.test_reviewed_dispatch import BUILD, pilot
from tests.addendum.test_role_workbench import team, run, send_result, review, board


@pytest.mark.skipif(os.environ.get("CEO_DISPLAY_BROWSER_TEST") != "1",
                    reason="requires built UI and installed Chromium; explicit local acceptance")
def test_display_matches_real_board_phases(team, tmp_path):
    p = team
    assert Path(os.environ["CEO_AGENT_DB"]).resolve() == (tmp_path / "kernel.db").resolve()
    web = Path(__file__).resolve().parents[2] / "apps" / "web"
    app = create_app()
    install(app, web / "dist", BUILD, p.instance)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(64)
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                              lifespan="off", log_level="error"))
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and time.monotonic() < deadline:
                time.sleep(.05)
            assert server.started

            def check(stage):
                orders = board(p)["orders"]
                assert next(t for t in orders if t["task_id"] == p.first)["phase"] == stage
                before = {k:len(p.db.list(k)) for k in ("tasks", "attempts", "reviews", "artifacts")}
                env = {k:v for k,v in os.environ.items() if k in
                       ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LOCALAPPDATA", "USERPROFILE", "PLAYWRIGHT_BROWSERS_PATH")}
                env.update(QA_ORIGIN=f"http://127.0.0.1:{port}", QA_PID=p.pid, QA_TASK=p.first, QA_STAGE=stage)
                subprocess.run(["node", "e2e/display-board-live.mjs"], cwd=web,
                               env=env, timeout=45, check=True)
                assert {k:len(p.db.list(k)) for k in before} == before

            claim = run(p, "developer", "claim", key="board-display-claim")
            assert run(p, "developer", "claim", key="board-display-claim") == claim
            check("CLAIMED")
            run(p, "developer", "start")
            check("RUNNING")
            result = send_result(p)
            assert send_result(p) == result
            check("SUBMITTED")
            assert review(p)["conclusion"] == "PASSED"
            check("DONE")
        finally:
            server.should_exit = True
            thread.join(timeout=10)
