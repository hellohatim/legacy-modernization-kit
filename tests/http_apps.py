"""Tiny HTTP servers that stand in for the legacy Struts JSON API and the NestJS target during e2e parity."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


LOANS = [{"id": 1, "amount": 1200, "status": "OPEN"}, {"id": 2, "amount": 800, "status": "CLOSED"}]


def _handler(source: str):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/health", "/api/health"):
                body = {"ok": True, "source": source}
            elif path in ("/api/v1/loans", "/loans"):
                body = {"loans": LOANS, "source": source}
            else:
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return H


class HttpApp:
    def __init__(self, source: str):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(source))
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address
        return f"http://{host}:{port}"

    def start(self) -> "HttpApp":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
