import json
import threading
import unittest
from urllib.request import urlopen

from app import create_server


class SmokeTest(unittest.TestCase):
    def test_health_returns_no_business_data(self):
        server = create_server(0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urlopen(f"http://127.0.0.1:{server.server_port}/health", timeout=2) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.load(response), {
                    "status": "ok",
                    "service": "ceo-agent-example",
                    "business_data": False,
                })
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
