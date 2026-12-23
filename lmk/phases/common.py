"""Helpers shared by the phase implementations."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from ..engine import Engine
from ..evidence import classify_path, parse_ref
from ..util import read_json, read_yaml
from ..workspace import Workspace

P0, P1, P4 = "P0-intake", "P1-discovery", "P4-question-pack"
INVENTORY = "model/feature-inventory.yaml"
SME_WEIGHT_DEFAULT = 0.9


def repo_ids(eng: Engine) -> list[str]:
    return [r["id"] for r in eng.cfg.repos]


def graph_path(ws: Workspace, repo: str) -> Path:
    return ws.graph_dir / repo


def load_eps(ws: Workspace, repos: list[str]) -> list[dict]:
    out: list[dict] = []
    for r in repos:
        out += read_json(graph_path(ws, r) / "entry_points.json", []) or []
    return out


def load_entities(ws: Workspace, repos: list[str]) -> tuple[list[dict], list[dict]]:
    ents, enums = [], []
    for r in repos:
        data = read_json(graph_path(ws, r) / "entities.json", {}) or {}
        ents += data.get("entities", [])
        enums += data.get("enums", [])
    return ents, enums


def load_inventory(ws: Workspace) -> dict:
    return read_yaml(ws.root / INVENTORY, {}) or {}


def feature_rel(feat_id: str) -> str:
    return f"model/features/{feat_id}.yaml"


def load_feature(ws: Workspace, feat_id: str) -> dict | None:
    return read_yaml(ws.root / feature_rel(feat_id), None)


def computed_confidence(eng: Engine, refs: list[str]) -> float:
    """1 - prod(1 - w*q) over the *distinct independent source types* among resolvable evidence (docs/03 section 3)."""
    weights = eng.cfg.get("discovery.source_weights", {}) or {}
    q = float(eng.cfg.get("discovery.extraction_quality", 0.85))
    kinds: set[str] = set()
    for r in refs:
        if r.startswith("Q-"):
            kinds.add("sme")
            continue
        p = parse_ref(r)
        if p and eng.resolver.check(r) is None:
            kinds.add(classify_path(p.path))
    prod = 1.0
    for k in kinds:
        w = float(weights.get(k, SME_WEIGHT_DEFAULT if k == "sme" else 0.5))
        prod *= 1 - w * q
    return round(1 - prod, 2) if kinds else 0.0


def answered_questions(ws: Workspace) -> list[dict]:
    data = read_yaml(ws.questions / "questions.yaml", {}) or {}
    return [q for q in data.get("questions", []) if q.get("answer")]


def log2p1(n: int) -> float:
    return math.log2(1 + n)


def short(text: Any, n: int = 80) -> str:
    s = " ".join(str(text).split())
    return s if len(s) <= n else s[: n - 1] + "…"
