"""Opt-in Chromium acceptance against the built frontend and actual isolated Kernel HTTP routes.

Build apps/web with VITE_KERNEL_BUILD set to 40 lowercase a characters,
then run with CEO_DISPLAY_BROWSER_TEST=1. This never targets a
production service, native provider, or user database.
"""
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

import pytest


@pytest.mark.skipif(os.environ.get("CEO_DISPLAY_BROWSER_TEST") != "1",
                    reason="requires built UI and installed Chromium; explicit local acceptance")
def test_display_against_isolated_kernel(lab):
    import uvicorn
    from services.control_plane.main import create_app
    from services.control_plane.local_workbench import identify, install

    repo = Path(__file__).resolve().parents[2]
    web = repo / "apps" / "web"
    assert (web / "dist" / "index.html").is_file()
    project = lab.project(dict(key="Browser acceptance worker"))
    task = project.tasks["Browser acceptance worker"]
    actor = lab.cap("browser-test-worker")
    claim = lab.claim(task, actor)

    app = create_app()
    install(app, web / "dist", "a" * 40, identify(lab.db))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                              lifespan="off", log_level="error"))
        # Keep the socket reserved through server start.
        thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
        thread.start()
        try:
            end = time.monotonic() + 10
            while not server.started and time.monotonic() < end:
                time.sleep(.05)
            assert server.started
            before = len(lab.db.list("tasks"))
            safe_env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'TEMP', 'TMP', 'LOCALAPPDATA', 'USERPROFILE', 'PLAYWRIGHT_BROWSERS_PATH') if key in os.environ}
            env = dict(safe_env, CEO_DISPLAY_REAL_URL=f"http://127.0.0.1:{port}",
                       CEO_DISPLAY_REAL_PROJECT=project.id, CEO_DISPLAY_REAL_TASK=task)
            subprocess.run(["node", "e2e/display-real-backend.mjs"],
                           cwd=web, env=env, timeout=45, check=True)
            assert len(lab.db.list("tasks")) == before
            # The real attempts GET may preserve RUNNING after this test lease expires.
            # The visualization must not count that historical row as currently active.
            lab.db.update("attempts", claim["attempt_id"], {"lease_expires_at":"2000-01-01T00:00:00+00:00"})
            assert lab.db.get("attempts", claim["attempt_id"])["status"] == "RUNNING"
            subprocess.run(["node", "e2e/display-real-backend.mjs"], cwd=web,
                           env=dict(env, CEO_DISPLAY_REAL_EXPECT_ACTIVE="0"), timeout=45, check=True)
            assert len(lab.db.list("tasks")) == before
        finally:
            server.should_exit = True
            thread.join(timeout=10)
