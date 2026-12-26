"""Shared harvest helpers: every tech pack emits the same entry-point shape."""
from __future__ import annotations

from typing import Any


def empty_ep(ep_id: str, kind: str, file: str, start: int, end: int, **extra: Any) -> dict[str, Any]:
    ep = {
        "id": ep_id, "kind": kind, "file": file, "start": start, "end": end,
        "guards_direct": [], "guards_via_helpers": {}, "guards_inherited": [],
        "session_lookups": [], "models_direct": {"read": [], "write": []},
        "slice_models": {"read": [], "write": []}, "slice_files": [file],
        "actions_reachable": [], "tests": [], "raw_sql": False,
    }
    ep.update(extra)
    return ep


def line_of(text: str, index: int) -> int:
    return text[:index].count("\n") + 1
