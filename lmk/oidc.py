"""OIDC helpers: discover an issuer, validate an access token, run the device-code grant."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import jwt
from jwt import PyJWKClient

_discovery: dict[str, dict] = {}
_jwks: dict[str, PyJWKClient] = {}


class AuthError(RuntimeError):
    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


def _get(url: str) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise AuthError(f"cannot reach the identity provider ({exc})") from exc


def discover(issuer: str) -> dict:
    issuer = issuer.rstrip("/")
    if issuer not in _discovery:
        _discovery[issuer] = _get(issuer + "/.well-known/openid-configuration")
    return _discovery[issuer]


def _client(issuer: str) -> PyJWKClient:
    if issuer not in _jwks:
        jwks = discover(issuer).get("jwks_uri")
        if not jwks:
            raise AuthError("the identity provider discovery document has no jwks_uri")
        _jwks[issuer] = PyJWKClient(jwks)
    return _jwks[issuer]


def validate(token: str, issuer: str, audience: str | None = None) -> dict:
    issuer = issuer.rstrip("/")
    try:
        key = _client(issuer).get_signing_key_from_jwt(token)
        options = {"require": ["exp", "iat", "sub"]}
        claims = jwt.decode(token, key.key, algorithms=["RS256", "ES256"], audience=audience,
                            issuer=issuer, options=options if audience else {**options, "verify_aud": False})
    except jwt.PyJWTError as exc:
        raise AuthError(f"invalid token: {exc}") from exc
    return claims


def groups_of(claims: dict) -> list[str]:
    raw = claims.get("groups") or claims.get("roles") or []
    if isinstance(raw, str):
        return [raw]
    return [str(g) for g in raw]


def device_start(issuer: str, client_id: str, scope: str = "openid profile email") -> dict:
    meta = discover(issuer)
    endpoint = meta.get("device_authorization_endpoint")
    if not endpoint:
        raise AuthError("this identity provider does not advertise a device authorization endpoint")
    data = urllib.parse.urlencode({"client_id": client_id, "scope": scope}).encode()
    req = urllib.request.Request(endpoint, data=data, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def device_poll(issuer: str, client_id: str, device_code: str, interval: int = 5, timeout_s: int = 300) -> dict:
    token_url = discover(issuer)["token_endpoint"]
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        data = urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": device_code, "client_id": client_id,
        }).encode()
        req = urllib.request.Request(token_url, data=data, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = json.loads(exc.read().decode("utf-8") or "{}")
            err = body.get("error")
            if err in ("authorization_pending", "slow_down"):
                time.sleep(interval + (2 if err == "slow_down" else 0))
                continue
            raise AuthError(body.get("error_description") or err or str(exc)) from exc
    raise AuthError("sign-in timed out")


def issue_test_token(private_pem: bytes, issuer: str, sub: str, groups: list[str], audience: str = "lmk",
                     email: str | None = None, ttl_s: int = 3600) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {"iss": issuer.rstrip("/"), "sub": sub, "aud": audience, "iat": now, "exp": now + ttl_s,
                              "groups": groups, "email": email or f"{sub}@example.test"}
    return jwt.encode(claims, private_pem, algorithm="RS256", headers={"kid": "test"})
