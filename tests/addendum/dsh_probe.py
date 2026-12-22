"""Optional installed DSH smoke. Execute explicitly on a Windows machine with the desktop build."""
from datetime import timedelta
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread
import time

import uvicorn

from packages.contracts.schemas import now
from services.control_plane.main import create_app
from services.control_plane.routing import authorize


def test_installed_dsh_streams(lab):
    exe = Path(os.environ.get("DSH_DESKTOP_EXE", ""))
    assert exe.is_file(), "This probe requires the installed DSH desktop runtime"
    routes = [{"provider": "alpha", "model": "small"}, {"provider": "beta", "model": "large"},
              {"provider": "beta", "model": "fast"}]
    policy = {"routes": routes, "max_call_tokens": 500}
    p = lab.project({"key": "a", "routing_policy": policy}, {"key": "b", "routing_policy": policy})
    authorize(lab.db, p.id, routes, requests=5, tokens=2000, expires=now()+timedelta(minutes=2), offline=True)
    env = {k: v for k, v in os.environ.items() if k.upper() in
           ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TMP", "TEMP", "COMSPEC", "SYSTEMDRIVE")}
    home = str(lab.tmp)
    env.update(USERPROFILE=home, HOME=home, APPDATA=home, LOCALAPPDATA=home, ELECTRON_RUN_AS_NODE="1",
               CEO_AGENT_HOME=str(Path.cwd()), CEO_AGENT_PYTHON=sys.executable, PYTHONDONTWRITEBYTECODE="1",
               CEO_AGENT_DSH_HOST_PROOF=lab.proof)
    script = Path(__file__).with_name("dsh-runtime.mjs").resolve()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        env["CEO_AGENT_BASE_URL"] = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level="error", access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            proc = subprocess.run([str(exe), "--expose-internals", str(script), p.tasks["a"], p.tasks["b"]],
                                  cwd=home, env=env, capture_output=True, timeout=40)
            print(proc.stderr.decode("utf8", errors="replace")[-1400:])
            assert proc.returncode == 0
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    evidence = json.loads((lab.tmp / "dispatch.json").read_text(encoding="utf-8"))
    print(json.dumps(evidence, ensure_ascii=False))
    orders = lab.db.list("host_work_orders")
    assert len(orders) == 2
    for order in orders:
        sid = order["order"]["identity"]["provider_session_id"]
        observed = [r for r in evidence["dispatch"] if r["sessionId"] == sid]
        changed = order["task_id"] == p.tasks["a"]
        assert len(order["calls"]) == len(observed) == (3 if changed else 1)
        for index, (receipt, request) in enumerate(zip(order["calls"], observed)):
            assert receipt["actual"] == receipt["route"] == {k: request[k] for k in ("provider", "model")}
            if changed and index == 0:
                assert receipt["status"] == "FAILED" and receipt["usage"] == {"status": "UNAVAILABLE"}
                assert receipt["step"] == order["calls"][1]["step"] and receipt["turn"] == order["calls"][1]["turn"]
            else:
                assert receipt["usage"]["input_tokens"] == 14 and receipt["usage"]["output_tokens"] == 1
                assert receipt["status"] == "SUCCESS"
            assert receipt["session_id"] == sid and receipt["mode"] == "OFFLINE"
            assert receipt["observation"] == "DSH_ADAPTER"
            assert receipt["cost_status"] == "PENDING"
            print(json.dumps(receipt))
