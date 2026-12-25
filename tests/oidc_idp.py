"""A tiny OIDC provider for tests: discovery, JWKS, and the device-code grant (auto-approved)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from lmk.oidc import issue_test_token


class TestIdP:
    def __init__(self, groups_by_code: dict[str, list[str]] | None = None):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.private_pem = self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption())
        self.public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        self.public_jwk["kid"] = "test"
        self.public_jwk["use"] = "sig"
        self.groups_by_code = groups_by_code or {"dev": ["lmk-delivery"]}
        self.httpd: ThreadingHTTPServer | None = None
        self.issuer = ""

    def token(self, sub: str, groups: list[str], audience: str = "lmk") -> str:
        return issue_test_token(self.private_pem, self.issuer, sub, groups, audience)

    def start(self) -> str:
        idp = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _send(self, code: int, body: dict):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.endswith("/.well-known/openid-configuration"):
                    self._send(200, {"issuer": idp.issuer, "jwks_uri": idp.issuer + "/jwks",
                                     "device_authorization_endpoint": idp.issuer + "/device",
                                     "token_endpoint": idp.issuer + "/token"})
                elif self.path.endswith("/jwks"):
                    self._send(200, {"keys": [idp.public_jwk]})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(length).decode())
                if self.path.endswith("/device"):
                    self._send(200, {"device_code": "dev", "user_code": "ABCD", "verification_uri": idp.issuer + "/verify",
                                     "interval": 0, "expires_in": 60})
                elif self.path.endswith("/token"):
                    code = (form.get("device_code") or ["dev"])[0]
                    groups = idp.groups_by_code.get(code, ["lmk-delivery"])
                    self._send(200, {"access_token": idp.token("device-user", groups), "token_type": "Bearer", "expires_in": 3600})
                else:
                    self._send(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host, port = self.httpd.server_address
        self.issuer = f"http://{host}:{port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        return self.issuer

    def stop(self) -> None:
        if self.httpd:
            self.httpd.shutdown()
