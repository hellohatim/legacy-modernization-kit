"""Notifications (docs/15): needs-human events and human actions, written locally and optionally posted to a webhook."""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path

from .util import now_iso


def prefs_path(ws) -> Path:
    return ws.lmk / "notify.json"


def load_prefs(ws) -> dict:
    p = prefs_path(ws)
    if not p.exists():
        return {"webhook": True, "digest": "off"}
    return json.loads(p.read_text(encoding="utf-8"))


def save_prefs(ws, prefs: dict) -> dict:
    prefs_path(ws).write_text(json.dumps(prefs, indent=2) + "\n", encoding="utf-8")
    return prefs


def emit(eng, summary: str, **fields) -> None:
    prefs = load_prefs(eng.ws)
    record = {"ts": now_iso(), "engagement": eng.engagement, "summary": summary, **fields}
    log = eng.ws.lmk / "notifications.jsonl"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    url = eng.cfg.get("notifications.webhook")
    if url and prefs.get("webhook", True):
        try:
            req = urllib.request.Request(url, data=json.dumps(record).encode(), method="POST",
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).read()
        except Exception:
            pass
