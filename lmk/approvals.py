"""Gate decisions: files under approvals/ (git is the source of truth) and, on Postgres, the approvals table."""
from __future__ import annotations

from pathlib import Path

from .engine import Engine
from .util import now_iso, read_yaml, write_yaml

GATES = {
    "REL-wave-1": {"kind": "release", "role": "approver:release", "title": "Release wave 1"},
    "GATE-P3-design": {"kind": "architecture", "role": "approver:architecture", "title": "Architecture review of P3 design"},
}


def approvals_dir(eng: Engine) -> Path:
    d = eng.ws.root / "approvals"
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_approvals(eng: Engine) -> list[dict]:
    if getattr(eng.backend, "list_approvals", None):
        stored = eng.backend.list_approvals()
        if stored:
            return stored
    out = []
    for f in sorted(approvals_dir(eng).glob("*.yaml")):
        rec = read_yaml(f, {}) or {}
        if rec.get("id"):
            out.append(rec)
    return out


def get_approval(eng: Engine, gate_id: str) -> dict | None:
    if getattr(eng.backend, "get_approval", None):
        rec = eng.backend.get_approval(gate_id)
        if rec:
            return rec
    path = approvals_dir(eng) / f"{gate_id}.yaml"
    rec = read_yaml(path, None) if path.exists() else None
    return rec if rec and rec.get("id") else None


def put_approval(eng: Engine, rec: dict) -> dict:
    write_yaml(approvals_dir(eng) / f"{rec['id']}.yaml", rec)
    if getattr(eng.backend, "put_approval", None):
        eng.backend.put_approval(rec["id"], rec)
    return rec


def open_gate(eng: Engine, gate_id: str, requested_by: str = "orchestrator") -> dict:
    """Create a pending approval if this gate is not already decided."""
    existing = get_approval(eng, gate_id)
    if existing and existing.get("status") in ("pending", "approved", "rejected"):
        return existing
    meta = GATES.get(gate_id, {"kind": "release", "role": "approver:release", "title": gate_id})
    rec = {"id": gate_id, "kind": meta["kind"], "role": meta["role"], "title": meta["title"],
           "status": "pending", "requested_by": requested_by, "requested_at": now_iso()}
    put_approval(eng, rec)
    eng.checkpoint(f"approval requested: {gate_id}")
    return rec
