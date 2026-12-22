"""Real local stdio MCP + private HTTP + Kernel. The clients are fixtures, not product accounts."""
import json
import os
from pathlib import Path
import socket
import subprocess
from threading import Thread
import time

import uvicorn

from services.coordinator import relay
from test_relay import relaycase


def test_two_independent_mcp_bindings_and_cold_reconnect(lab, relaycase):
    c = relaycase
    c["co"].patch_profile({"proactive_mode": "assist"})
    pid = c["p"].id
    initial = len(lab.db.list("projects"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(relay.app, access_log=False, log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            def connect(kind):
                env = {k: v for k, v in os.environ.items() if k.upper() in
                       ("SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "TEMP", "TMP", "SYSTEMDRIVE")}
                env.update(CEO_RELAY_ORIGIN=f"http://127.0.0.1:{port}", CEO_RELAY_ENTRY=kind,
                           CEO_RELAY_PROJECT=pid, CEO_RELAY_CREDENTIAL=c["bindings"][kind][0])
                script = Path("plugins/ceo-agent/test/relay-smoke.mjs").resolve()
                run = subprocess.run(["node", str(script)], cwd=lab.tmp, env=env, timeout=30, capture_output=True)
                assert not any(k.encode() in run.stdout + run.stderr for k, _ in c["bindings"].values())
                assert run.returncode == 0, run.stderr.decode(errors="replace")[-900:]
                return json.loads(run.stdout)
            epoch = c["transfer"]("dot", c["epoch"])
            one = connect("dot")
            again = connect("dot")
            assert again["decision"] == one["decision"] and not again["payload"]
            assert one["payload"] and one["delivery"] == again["delivery"]
            epoch = c["transfer"]("self", epoch)
            epoch = c["transfer"]("muse", epoch)
            two = connect("muse")
            assert not two["payload"] and two["delivery"] == one["delivery"]
            assert two["decision"] == one["decision"] and two["artifact"] == one["artifact"]
            assert not connect("dot")["primary"]
            c["transfer"]("self", epoch)
            assert c["call"]("self")["primary"]
            assert len(lab.db.list("projects")) == initial
            assert len(lab.db.list("decisions", "project_id", pid)) == 2
            assert lab.db.get("attempts", c["active"]["attempt_id"])["status"] == "RUNNING"
            print(json.dumps({"transport": "local MCP/stdio + private HTTP", "receipts": [one, again, two]}))
        finally:
            server.should_exit = True
            thread.join(5)
