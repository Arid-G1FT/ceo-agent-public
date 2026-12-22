import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_error(404)
            return
        body = json.dumps({
            "status": "ok",
            "service": "ceo-agent-example",
            "business_data": False,
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def create_server(port):
    return HTTPServer(("0.0.0.0", port), Handler)


if __name__ == "__main__":
    create_server(int(os.environ.get("PORT", "8080"))).serve_forever()
