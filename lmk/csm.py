"""Canonical Spec Model (CSM): seed a complete, schema-valid inventory and feature files from the harvest.

Agents still refine the inventory and specs in P1. The seed is a deterministic starting point so an
engagement can inspect the CSM, render Spec Kit files, and run e2e checks before any model call.
"""
from __future__ import annotations

import re
from typing import Any

from .phases.common import INVENTORY, feature_rel, graph_path, load_entities, load_eps, repo_ids
from .schemas import validate
from .util import read_yaml, write_yaml
from .workspace import Workspace


def _slug(kind: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", kind.lower()).strip("-") or "feature"


def seed_inventory(ws: Workspace, repos: list[str] | None = None) -> dict[str, Any]:
    repos = repos or [p.name for p in ws.graph_dir.iterdir() if (p / "entry_points.json").exists()]
    eps = load_eps(ws, repos)
    by_kind: dict[str, list[dict]] = {}
    for ep in eps:
        by_kind.setdefault(ep["kind"], []).append(ep)
    features = []
    for kind, group in sorted(by_kind.items()):
        # cap per-feature size so the inventory stays within discovery.max_entry_points_per_feature later
        chunk = 12
        for i in range(0, len(group), chunk):
            part = group[i:i + chunk]
            suffix = "" if i == 0 else f"-{i // chunk + 1}"
            features.append({
                "id": f"FEAT-{_slug(kind)}{suffix}",
                "name": f"{kind.replace('_', ' ').title()}{'' if not suffix else ' ' + suffix.strip('-')}",
                "description": f"Entry points of kind {kind} harvested from the legacy system.",
                "capability": kind.replace("_", " ").title(),
                "actors": ["Operator"],
                "entry_points": [e["id"] for e in part],
                "entities": sorted({en for e in part for en in e.get("entities_read", []) + e.get("entities_written", [])}),
                "read_only": kind == "ui_route",
            })
    inv = {"features": features, "shared": [], "unassigned": []}
    write_yaml(ws.root / "model" / "csm-seed.yaml", inv)
    return inv


def _evidence_for(ep: dict, repo: str) -> str:
    start = int(ep.get("start") or 1)
    end = int(ep.get("end") or start)
    if end < start:
        end = start
    if end - start + 1 > 80:
        end = start + 79
    return f"EVD-{repo}:{ep['file']}:{start}-{end}"


def seed_features(ws: Workspace, inventory: dict[str, Any] | None = None, repos: list[str] | None = None) -> list[str]:
    repos = repos or [p.name for p in ws.graph_dir.iterdir() if (p / "entry_points.json").exists()]
    inv = inventory or read_yaml(ws.root / INVENTORY, None) or seed_inventory(ws, repos)
    eps = {e["id"]: e for e in load_eps(ws, repos)}
    written = []
    for feat in inv.get("features") or []:
        feat_eps = [eps[i] for i in feat.get("entry_points", []) if i in eps]
        if not feat_eps:
            continue
        slug = feat["id"].removeprefix("FEAT-")
        rules = []
        for i, ep in enumerate(feat_eps, 1):
            repo = ep.get("repo") or (ep["id"].split(":")[0].removeprefix("EP-"))
            ref = _evidence_for(ep, repo)
            locator = ep.get("route") or ep.get("function") or ep["file"]
            rules.append({
                "id": f"BR-{slug}-{i}",
                "kind": "authorization" if ep.get("guards_direct") else "workflow",
                "statement": f"WHEN {locator} is used THEN the system behaves as implemented at {ep['file']}:{ep['start']}",
                "confidence": 0.7,
                "evidence": [ref],
            })
        spec = {
            "id": feat["id"], "name": feat.get("name") or feat["id"], "description": feat.get("description") or "",
            "capability": feat.get("capability") or "Unassigned", "status": "as-is", "confidence": 0.7,
            "actors": feat.get("actors") or ["Operator"], "entry_points": feat.get("entry_points") or [],
            "entities": feat.get("entities") or [], "rules": rules,
            "acceptance": [{"id": f"AC-{slug}-1", "given": "the legacy system is running",
                            "when": f"the {feat.get('name')} entry points are exercised",
                            "then": "the observed behaviour matches the cited evidence"}],
            "ambiguities": [],
        }
        errs = validate(spec, "spec-model.schema.json")
        if errs:
            raise ValueError(f"{feat['id']}: " + "; ".join(errs[:5]))
        rel = feature_rel(feat["id"])
        write_yaml(ws.root / rel, spec)
        written.append(rel)
    ents, _ = load_entities(ws, repos)
    for e in ents:
        write_yaml(ws.entities_dir / f"{e['name']}.yaml", e)
    return written


def build(ws: Workspace, repos: list[str] | None = None) -> dict[str, Any]:
    inv = seed_inventory(ws, repos)
    if not (ws.root / INVENTORY).exists():
        write_yaml(ws.root / INVENTORY, inv)
    written = seed_features(ws, inv, repos)
    return {"inventory": "model/csm-seed.yaml", "features": written, "count": len(written)}
