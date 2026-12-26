"""Datadog connector: services, monitors and recent traces into evidence/raw/datadog.

Live mode uses DD_API_KEY and DD_APP_KEY (or vault refs in config). Offline / e2e mode reads a fixture
directory named by `sources.observability[].fixture` so the harvest can run without a Datadog account.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..secret_refs import resolve_secret
from ..util import write_json


def _headers(cfg_item: dict) -> dict[str, str]:
    from ..secret_refs import SecretError
    api = cfg_item.get("api_key") or "env://DD_API_KEY"
    app = cfg_item.get("app_key") or "env://DD_APP_KEY"
    try:
        api_v = resolve_secret(api) if isinstance(api, str) and api.startswith(("env://", "vault://")) else api
        app_v = resolve_secret(app) if isinstance(app, str) and app.startswith(("env://", "vault://")) else app
    except SecretError as exc:
        raise RuntimeError(str(exc)) from exc
    if not api_v or not app_v:
        raise RuntimeError("Datadog connector needs api_key and app_key (env://DD_API_KEY, env://DD_APP_KEY)")
    return {"DD-API-KEY": str(api_v), "DD-APPLICATION-KEY": str(app_v), "Accept": "application/json"}


def _get(url: str, headers: dict[str, str]) -> Any:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _from_fixture(folder: Path) -> dict[str, Any]:
    data = {}
    for name in ("services", "monitors", "traces", "metrics"):
        path = folder / f"{name}.json"
        data[name] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    return data


def harvest_datadog(item: dict, dest: Path) -> dict[str, Any]:
    dest.mkdir(parents=True, exist_ok=True)
    fixture = item.get("fixture")
    if fixture:
        payload = _from_fixture(Path(fixture))
    else:
        site = item.get("site") or os.environ.get("DD_SITE") or "datadoghq.com"
        base = f"https://api.{site}"
        headers = _headers(item)
        payload = {
            "services": _safe(lambda: _get(base + "/api/v1/hosts", headers)),
            "monitors": _safe(lambda: _get(base + "/api/v1/monitor", headers)),
            "traces": [],
            "metrics": _safe(lambda: _get(base + "/api/v1/metrics", headers)),
        }
    write_json(dest / "services.json", payload.get("services") or [])
    write_json(dest / "monitors.json", payload.get("monitors") or [])
    write_json(dest / "traces.json", payload.get("traces") or [])
    write_json(dest / "metrics.json", payload.get("metrics") or [])
    services = payload.get("services") or []
    if isinstance(services, dict):
        services = services.get("host_list") or services.get("data") or []
    monitors = payload.get("monitors") or []
    traces = payload.get("traces") or []
    return {"services": len(services) if isinstance(services, list) else 0,
            "monitors": len(monitors) if isinstance(monitors, list) else 0,
            "traces": len(traces) if isinstance(traces, list) else 0,
            "path": str(dest)}


def _safe(fn):
    try:
        return fn()
    except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
        return {"error": str(exc)}
