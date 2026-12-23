"""Append-only event log (.lmk/ledger.jsonl), shaped per schemas/run-event.schema.json."""
from __future__ import annotations

import json
import threading
from typing import Any, Iterator

from .util import now_iso
from .workspace import Workspace


class Ledger:
    def __init__(self, ws: Workspace, engagement: str):
        self.ws = ws
        self.engagement = engagement
        self._lock = threading.Lock()

    def emit(self, type: str, **fields: Any) -> dict:
        event = {"ts": now_iso(), "engagement": self.engagement, "type": type}
        event.update({k: v for k, v in fields.items() if v is not None})
        line = json.dumps(event, ensure_ascii=False)
        with self._lock:
            self.ws.ledger_file.parent.mkdir(parents=True, exist_ok=True)
            with self.ws.ledger_file.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")
        return event

    def read(self) -> Iterator[dict]:
        path = self.ws.ledger_file
        if not path.exists():
            return
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue

    def tail(self, n: int = 40, unit: str | None = None, phase: str | None = None) -> list[dict]:
        events = [e for e in self.read()
                  if (unit is None or e.get("unit") == unit) and (phase is None or e.get("phase") == phase)]
        return events[-n:]
