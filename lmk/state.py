"""Durable orchestrator state (.lmk/state/state.json). Every mutation is persisted atomically."""
from __future__ import annotations

import threading
from typing import Any

from .util import now_iso, read_json, write_json
from .workspace import Workspace

PHASE_STATUSES = ("pending", "running", "done", "waiting", "failed", "halted", "skipped")
UNIT_STATUSES = ("pending", "running", "done", "parked", "stale", "waiting", "failed")


class State:
    def __init__(self, ws: Workspace):
        self.ws = ws
        self._lock = threading.RLock()
        self.data: dict[str, Any] = read_json(ws.state_file, None) or {
            "version": 1, "created": now_iso(), "phases": {}, "units": {}, "counters": {"crt": 0, "q": 0, "runs": 0},
        }
        self.data.setdefault("counters", {"crt": 0, "q": 0, "runs": 0})

    def save(self) -> None:
        with self._lock:
            self.data["updated"] = now_iso()
            write_json(self.ws.state_file, self.data)

    def reload(self) -> None:
        with self._lock:
            fresh = read_json(self.ws.state_file, None)
            if fresh:
                self.data = fresh

    # ----- phases -----------------------------------------------------------------
    def phase(self, phase_id: str) -> dict:
        with self._lock:
            return self.data["phases"].setdefault(phase_id, {"status": "pending"})

    def set_phase(self, phase_id: str, status: str, **extra: Any) -> None:
        with self._lock:
            p = self.phase(phase_id)
            p["status"] = status
            for stale in ("error", "reason"):  # describe the current status only
                if stale not in extra:
                    p.pop(stale, None)
            p.update(extra)
            if status == "running":
                p["started"] = now_iso()
            if status in ("done", "waiting", "failed", "halted", "skipped"):
                p["finished"] = now_iso()
            self.save()

    # ----- units ------------------------------------------------------------------
    def unit(self, phase_id: str, unit_id: str) -> dict:
        with self._lock:
            return self.data["units"].setdefault(phase_id, {}).setdefault(unit_id, {"status": "pending"})

    def set_unit(self, phase_id: str, unit_id: str, status: str | None = None, **extra: Any) -> None:
        with self._lock:
            u = self.unit(phase_id, unit_id)
            if status:
                u["status"] = status
            u.update(extra)
            u["updated"] = now_iso()
            self.save()

    def units(self, phase_id: str) -> dict[str, dict]:
        with self._lock:
            return dict(self.data["units"].get(phase_id, {}))

    # ----- counters ---------------------------------------------------------------
    def next_id(self, counter: str) -> int:
        with self._lock:
            self.data["counters"][counter] = self.data["counters"].get(counter, 0) + 1
            n = self.data["counters"][counter]
            self.save()
            return n
