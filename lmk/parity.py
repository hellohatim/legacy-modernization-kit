"""Golden scenarios: loading, validation, replay over HTTP, normalization and comparison (P2, P7, P8).

A scenario is one HTTP exchange against the application under test. Scenarios are data written by the
characterization agent; the runner, the normalizer and the comparator are kit code (agents never judge parity).
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .util import read_yaml, sha256_text

SCENARIO_DIR = "parity/scenarios"
ORACLE_DIR = "parity/oracle"
FIXTURE_SQL = "parity/fixtures/data.sql"
FIXTURE_TOKENS = "parity/fixtures/tokens.yaml"
KEPT_HEADERS = ("content-type", "cache-control", "www-authenticate", "retry-after")
COMPARE_MODES = ("exact", "status", "shape")
# Fields a normalizer must never hide (C2 / PA2): money, status, permission and identity values.
SENSITIVE_FIELD = re.compile(r"(amount|total|balance|paid|rent|deposit|status|role|scope|occupied|active|current|error|code|count|invoices)", re.I)
TOKEN_HASH = re.compile(r"\{\{\s*token_hash:([A-Za-z0-9_-]+)\s*\}\}")


# --------------------------------------------------------------------------------------------- fixtures
def load_tokens(root: Path) -> dict[str, dict]:
    data = read_yaml(root / FIXTURE_TOKENS, {}) or {}
    out = {}
    for name, t in (data.get("tokens") or {}).items():
        out[str(name)] = t if isinstance(t, dict) else {"token": str(t)}
    return out


def render_fixture_sql(root: Path) -> str:
    tokens = load_tokens(root)
    sql = (root / FIXTURE_SQL).read_text(encoding="utf-8")

    def sub(m: re.Match) -> str:
        name = m.group(1)
        if name not in tokens:
            raise ValueError(f"{FIXTURE_SQL} references unknown token '{name}' (not in {FIXTURE_TOKENS})")
        return sha256_text(str(tokens[name]["token"]))
    return TOKEN_HASH.sub(sub, sql)


def validate_tokens(root: Path) -> list[str]:
    data = read_yaml(root / FIXTURE_TOKENS, None)
    if not isinstance(data, dict) or not isinstance(data.get("tokens"), dict) or not data["tokens"]:
        return [f"{FIXTURE_TOKENS} must be a mapping with a non-empty `tokens` mapping"]
    errs = []
    for name, t in data["tokens"].items():
        if not isinstance(t, dict) or not str(t.get("token", "")):
            errs.append(f"tokens.{name} needs a `token` value")
        elif not isinstance(t.get("expect_me"), int):
            errs.append(f"tokens.{name} needs `expect_me` (the HTTP status the identity endpoint should return for it)")
    return errs


# --------------------------------------------------------------------------------------------- scenarios
def scenario_file(group: str) -> str:
    return f"{SCENARIO_DIR}/{group}.yaml"


def load_scenarios(root: Path, group: str) -> list[dict]:
    data = read_yaml(root / scenario_file(group), {}) or {}
    return [s for s in data.get("scenarios") or [] if isinstance(s, dict)]


def route_matches(route: str, path: str) -> bool:
    """`/api/v1/tenants/:id` matches `/api/v1/tenants/ten_a1` (query string ignored)."""
    p = path.split("?", 1)[0].rstrip("/") or "/"
    pat = "^" + re.sub(r":[A-Za-z0-9_.]+", "[^/]+", re.escape(route).replace("\\:", ":")) + "$"
    return re.match(pat, p) is not None


def endpoint_for(eps: list[dict], sc: dict) -> dict | None:
    method = str(sc.get("request", {}).get("method", "GET")).upper()
    path = str(sc.get("request", {}).get("path", ""))
    eps = [e for e in eps if e.get("kind", "http_endpoint") == "http_endpoint" and e.get("route")]
    exact = [e for e in eps if e.get("method", "GET") == method and e["route"] == path.split("?", 1)[0]]
    if exact:
        return exact[0]
    return next((e for e in eps if e.get("method", "GET") == method and route_matches(e["route"], path)), None)


def validate_scenarios(root: Path, group: str, eps: list[dict], tokens: dict, rule_ids: set[str]) -> list[str]:
    data = read_yaml(root / scenario_file(group), None)
    if not isinstance(data, dict) or not isinstance(data.get("scenarios"), list) or not data["scenarios"]:
        return [f"{scenario_file(group)} must be a mapping with a non-empty `scenarios` list"]
    errs, ids = [], set()
    for i, sc in enumerate(data["scenarios"]):
        where = f"scenarios[{i}] ({sc.get('id', '?') if isinstance(sc, dict) else '?'})"
        if not isinstance(sc, dict):
            errs.append(f"{where} is not a mapping"); continue
        sid = str(sc.get("id", ""))
        if not sid.startswith(f"SCN-{group}-"):
            errs.append(f"{where}: id must start with SCN-{group}-")
        if sid in ids:
            errs.append(f"{where}: duplicate id")
        ids.add(sid)
        req = sc.get("request")
        if not isinstance(req, dict) or not str(req.get("path", "")).startswith("/"):
            errs.append(f"{where}: request.path is required and must start with /"); continue
        if str(req.get("method", "GET")).upper() != "GET":
            errs.append(f"{where}: only GET scenarios are supported by the local runner (the database is shared between scenarios)")
        if endpoint_for(eps, sc) is None:
            errs.append(f"{where}: {req.get('method', 'GET')} {req['path']} does not match any in-scope endpoint of group {group}")
        auth = req.get("auth", "none")
        if isinstance(auth, str) and auth != "none" and auth not in tokens:
            errs.append(f"{where}: request.auth '{auth}' is not a token name from {FIXTURE_TOKENS} (or 'none', or {{header: ...}})")
        if isinstance(auth, dict) and "header" not in auth:
            errs.append(f"{where}: request.auth as a mapping needs `header` (the raw Authorization header value)")
        if sc.get("compare", "exact") not in COMPARE_MODES:
            errs.append(f"{where}: compare must be one of {COMPARE_MODES}")
        if not isinstance(sc.get("expect", {}).get("status"), int):
            errs.append(f"{where}: expect.status (int) is required - the status you expect legacy to return")
        for r in sc.get("rules") or []:
            if rule_ids and r not in rule_ids:
                errs.append(f"{where}: unknown rule id {r}")
        if not isinstance(sc.get("ignore", []), list):
            errs.append(f"{where}: ignore must be a list of paths")
    return errs[:20]


# --------------------------------------------------------------------------------------------- runner
_throttle_lock = threading.Lock()
_windows: dict[tuple[str, str], list[float]] = {}


def _throttle(base_url: str, key: str, rpm: int) -> None:
    while True:
        with _throttle_lock:
            now = time.time()
            win = [t for t in _windows.get((base_url, key), []) if now - t < 60]
            if len(win) < rpm:
                win.append(now)
                _windows[(base_url, key)] = win
                return
            wait = 60 - (now - win[0]) + 0.05
        time.sleep(max(wait, 0.05))


def call(base_url: str, sc: dict, tokens: dict, rpm: int = 90, timeout: int = 60) -> dict:
    req = sc.get("request", {})
    headers = {"Accept": "application/json"}
    auth = req.get("auth", "none")
    key = "anon"
    if isinstance(auth, dict):
        headers["Authorization"] = str(auth["header"])
        key = "raw"
    elif auth != "none":
        headers["Authorization"] = f"Bearer {tokens[auth]['token']}"
        key = auth
    for k, v in (req.get("headers") or {}).items():
        headers[str(k)] = str(v)
    _throttle(base_url, key, rpm)
    r = urllib.request.Request(base_url + req["path"], method=str(req.get("method", "GET")).upper(), headers=headers)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            status, hdrs, raw = resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        status, hdrs, raw = e.code, e.headers, e.read()
    except OSError as e:
        return {"status": 0, "headers": {}, "body": {"_transport_error": str(e)}}
    kept = {}
    for h in KEPT_HEADERS:
        v = hdrs.get(h)
        if v is not None:
            kept[h] = v.split(";", 1)[0].strip().lower() if h == "content-type" else v
    text = raw.decode("utf-8", "replace")
    try:
        body: Any = json.loads(text) if text.strip() else None
    except ValueError:
        body = {"_text_sha256": sha256_text(text), "_text_prefix": text[:300]}
    return {"status": status, "headers": kept, "body": body}


# --------------------------------------------------------------------------------------------- normalize / compare
def _split(path: str) -> list[str]:
    return [p for p in re.split(r"\.|(?=\[)", path) if p]


def _mask(node: Any, parts: list[str]) -> Any:
    if not parts:
        return "<ignored>"
    head, rest = parts[0], parts[1:]
    if head == "[*]":
        return [_mask(x, rest) for x in node] if isinstance(node, list) else node
    m = re.fullmatch(r"\[(\d+)\]", head)
    if m:
        i = int(m.group(1))
        if isinstance(node, list) and i < len(node):
            node = list(node)
            node[i] = _mask(node[i], rest)
        return node
    if isinstance(node, dict) and head in node:
        node = dict(node)
        node[head] = _mask(node[head], rest)
    return node


def normalize(resp: dict, ignore: list[str]) -> dict:
    out = json.loads(json.dumps(resp))
    for path in ignore or []:
        out = _mask(out, _split(str(path)))
    return out


def _shape(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _shape(v) for k, v in sorted(node.items())}
    if isinstance(node, list):
        return [_shape(node[0])] if node else []
    return type(node).__name__


def view(resp: dict, mode: str) -> Any:
    if mode == "status":
        body = resp.get("body")
        code = body.get("error", {}).get("code") if isinstance(body, dict) and isinstance(body.get("error"), dict) else None
        return {"status": resp.get("status"), "error_code": code}
    if mode == "shape":
        return {"status": resp.get("status"), "body": _shape(resp.get("body"))}
    return resp


def diff(a: Any, b: Any, path: str = "$", out: list[str] | None = None, limit: int = 12) -> list[str]:
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in b:
                out.append(f"{path}.{k}: missing in actual (expected {json.dumps(a[k])[:80]})")
            elif k not in a:
                out.append(f"{path}.{k}: unexpected in actual ({json.dumps(b[k])[:80]})")
            else:
                diff(a[k], b[k], f"{path}.{k}", out, limit)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: expected {len(a)} item(s), got {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", out, limit)
    elif a != b:
        out.append(f"{path}: expected {json.dumps(a)[:100]}, got {json.dumps(b)[:100]}")
    return out


def compare(sc: dict, expected: dict, actual: dict) -> list[str]:
    mode = sc.get("compare", "exact")
    return diff(view(expected, mode), view(actual, mode))


def masked_sensitive(sc: dict) -> list[str]:
    return [p for p in sc.get("ignore") or [] if SENSITIVE_FIELD.search(_split(str(p))[-1] if _split(str(p)) else "")]


def record(base_url: str, scenarios: list[dict], tokens: dict) -> dict[str, dict]:
    return {sc["id"]: normalize(call(base_url, sc, tokens), sc.get("ignore") or []) for sc in scenarios}


def replay_against(legacy_url: str, target_url: str, scenarios: list[dict], tokens: dict | None = None) -> dict:
    """Record each scenario on legacy, replay it on the target, and return a parity report."""
    tokens = tokens or {}
    oracle = record(legacy_url, scenarios, tokens)
    results, passed = [], 0
    for sc in scenarios:
        actual = normalize(call(target_url, sc, tokens), sc.get("ignore") or [])
        diffs = compare(sc, oracle[sc["id"]], actual)
        passed += not diffs
        results.append({"id": sc["id"], "diffs": diffs, "legacy": oracle[sc["id"]], "target": actual})
    return {"scenarios": len(scenarios), "passed": passed, "failed": len(scenarios) - passed,
            "score": (passed / len(scenarios)) if scenarios else 1.0, "results": results}
