"""Orchestrator progress state: phases, units and counters, stored by the engagement's WorkflowBackend (docs/14 §11)."""
from __future__ import annotations

from typing import Any

from .backend import WorkflowBackend
from .util import now_iso

PHASE_STATUSES = ("pending", "running", "done", "waiting", "failed", "halted", "skipped")
UNIT_STATUSES = ("pending", "running", "done", "parked", "stale", "waiting", "failed")


class State:
    """Read and change progress state. Reads return copies; every change is written through to the backend at once."""

    def __init__(self, backend: WorkflowBackend):
        self.backend = backend

    @property
    def data(self) -> dict[str, Any]:
        """Snapshot of the whole state document."""
        return self.backend.read_state()

    # ----- phases -----------------------------------------------------------------
    def phase(self, phase_id: str) -> dict:
        return self.data["phases"].get(phase_id, {"status": "pending"})

    def set_phase(self, phase_id: str, status: str, **extra: Any) -> None:
        fields: dict[str, Any] = {"status": status, **extra}
        if status == "running":
            fields["started"] = now_iso()
        if status in ("done", "waiting", "failed", "halted", "skipped"):
            fields["finished"] = now_iso()
        drop = tuple(k for k in ("error", "reason") if k not in extra)  # describe the current status only
        self.backend.update_phase(phase_id, fields, drop=drop)

    # ----- units ------------------------------------------------------------------
    def unit(self, phase_id: str, unit_id: str) -> dict:
        return self.data["units"].get(phase_id, {}).get(unit_id, {"status": "pending"})

    def set_unit(self, phase_id: str, unit_id: str, status: str | None = None, drop: tuple[str, ...] = (), **extra: Any) -> None:
        fields: dict[str, Any] = {**extra, "updated": now_iso()}
        if status:
            fields["status"] = status
        self.backend.update_unit(phase_id, unit_id, fields, drop=drop)

    def reset_unit(self, phase_id: str, unit_id: str) -> None:
        """Forget everything about a unit's previous attempt."""
        self.backend.update_unit(phase_id, unit_id, {"status": "pending", "updated": now_iso()}, replace=True)

    def units(self, phase_id: str) -> dict[str, dict]:
        return self.data["units"].get(phase_id, {})

    # ----- counters ---------------------------------------------------------------
    def counter(self, name: str) -> int:
        return self.data["counters"].get(name, 0)

    def next_id(self, counter: str) -> int:
        return self.backend.next_id(counter)
