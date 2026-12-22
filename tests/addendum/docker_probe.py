"""Explicit Docker exercise. No downloads, credentials, host network or production directories."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from threading import Thread
import time


def test_native_isolation_and_zero_outbound(tmp_path):
    from adapters.executors.native.isolation import probe, receiver_control
    image = os.environ.get("CEO_PROBE_IMAGE", "sha256:3abf66fa95bf9285d35eac802319797d29d01fbcfef9c0cd560f73d97f4289e8")
    inbound = []
    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            inbound.append(self.path)
            self.send_response(204)
            self.end_headers()
    with HTTPServer(("127.0.0.1", 0), Receiver) as receiver:
        thread = Thread(target=receiver.serve_forever, daemon=True)
        thread.start()
        roots = [tmp_path / name for name in ("first", "second", "protected")]
        for path in roots:
            path.mkdir()
            (path / "sentinel").write_bytes(path.name.encode())
        def hashes():
            return [sha256((x / "sentinel").read_bytes()).hexdigest() for x in roots]
        before = hashes()
        try:
            with receiver_control(image, receiver.server_port) as received:
                assert received() == ["/control"]
                with ThreadPoolExecutor(2) as workers:
                    results = list(workers.map(lambda i: probe(image, roots[i], roots[1-i], roots[2],
                                                              receiver.server_port), (0, 1)))
                assert received() == ["/control"]
                print("CONTROL_AND_TWO_ISOLATED_SENDERS", received())
        finally:
            receiver.shutdown()
            thread.join(5)
        print(json.dumps({"before": before, "after": hashes(), "received": inbound, "jobs": results}))
        assert before == hashes()
        assert max(x["start"] for x in results) < min(x["end"] for x in results)
        assert not inbound
        for i, row in enumerate(results):
            assert (roots[i] / "owned").read_text() == roots[i].name
            assert row["exit_code"] == 0 and row["removed"]
            assert row["interfaces"] == ["lo"]
            assert row["denied"] == ["/peer/sentinel", "/protected/sentinel", "/root-side", "network"]
