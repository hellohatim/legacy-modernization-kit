"""Append-only event log, shaped per schemas/run-event.schema.json and stored by the WorkflowBackend."""
from __future__ import annotations

from typing import Any, Iterator

from .backend import WorkflowBackend
from .util import now_iso


class Ledger:
    def __init__(self, backend: WorkflowBackend, engagement: str):
        self.backend = backend
        self.engagement = engagement

    def emit(self, type: str, **fields: Any) -> dict:
        event = {"ts": now_iso(), "engagement": self.engagement, "type": type}
        event.update({k: v for k, v in fields.items() if v is not None})
        self.backend.append_event(event)
        return event

    def read(self, start: int = 0) -> Iterator[dict]:
        yield from self.backend.read_events(start)

    def tail(self, n: int = 40, unit: str | None = None, phase: str | None = None) -> list[dict]:
        events = [e for e in self.read()
                  if (unit is None or e.get("unit") == unit) and (phase is None or e.get("phase") == phase)]
        return events[-n:]
