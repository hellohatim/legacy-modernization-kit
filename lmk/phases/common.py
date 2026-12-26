"""Helpers shared by the phase implementations."""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from ..engine import Engine
from ..evidence import classify_path, parse_ref
from ..util import read_json, read_yaml
from ..workspace import Workspace

P0, P1, P4 = "P0-intake", "P1-discovery", "P4-question-pack"
P1B, P2, P3, P5 = "P1b-readiness", "P2-characterization", "P3-design", "P5-plan"
P2E = "P2e-flows"
P6, P7, P8, P9, P11 = "P6-foundation", "P7-build", "P8-parity", "P9-release", "P11-retrospective"
P10 = "P10-operate"
INVENTORY = "model/feature-inventory.yaml"
SME_WEIGHT_DEFAULT = 0.9


def slice_endpoints(eng: Engine) -> list[dict]:
    """In-scope entry points of the modernization slice: configured kinds, routed ones filtered by `include_routes` prefixes."""
    prefixes = eng.cfg.get("modernization.slice.include_routes", []) or []
    kinds = set(eng.cfg.get("modernization.slice.kinds", ["http_endpoint"]) or [])
    eps = [e for e in load_eps(eng.ws, repo_ids(eng)) if e["kind"] in kinds and (e.get("route") or e["kind"] == "server_action")]
    return [e for e in eps if not prefixes or not e.get("route") or any(e["route"].startswith(p) for p in prefixes)]


def scenario_endpoints(eng: Engine, eps: list[dict]) -> list[dict]:
    """Entry points the GET scenario runner can characterize (P2): HTTP GET endpoints under `modernization.scenarios.include_routes`."""
    prefixes = eng.cfg.get("modernization.scenarios.include_routes", ["/api/v1/"]) or []
    return [e for e in eps if e["kind"] == "http_endpoint" and e.get("method", "GET") == "GET" and e.get("route")
            and any(e["route"].startswith(p) for p in prefixes)]


def flow_endpoints(eps: list[dict]) -> list[dict]:
    """Entry points covered by end-to-end browser flows (P2e): pages and server actions."""
    return [e for e in eps if e["kind"] in ("ui_route", "server_action")]


def _group_rule(rule) -> tuple[list[str], set[str]]:
    """A group is a list of route prefixes, or {routes: [...], features: [FEAT-...]}."""
    if isinstance(rule, dict):
        return list(rule.get("routes") or []), set(rule.get("features") or [])
    return list(rule or []), set()


def slice_groups(eng: Engine) -> dict[str, list[dict]]:
    """Endpoint groups = units of P2/P7/P8. Configured as {group: [route prefixes] | {routes, features}}; otherwise by the first
    path segment. Routes are matched first; remaining entry points go to the first group that lists their feature."""
    eps = slice_endpoints(eng)
    cfg = eng.cfg.get("modernization.slice.groups", {}) or {}
    groups: dict[str, list[dict]] = {}
    if cfg:
        owner = {ep: f["id"] for f in load_inventory(eng.ws).get("features", []) for ep in f.get("entry_points", [])}
        rules = {g: _group_rule(r) for g, r in cfg.items()}
        for e in eps:
            route = e.get("route") or ""
            hit = next((g for g, (prefixes, _) in rules.items()
                        if route and any(route == p or route.startswith(p.rstrip("/") + "/") for p in prefixes)), None)
            hit = hit or next((g for g, (_, feats) in rules.items() if owner.get(e["id"]) in feats), None)
            groups.setdefault(hit or "other", []).append(e)
        return {g: groups[g] for g in list(cfg) + ["other"] if g in groups}
    base = [p.rstrip("/") for p in eng.cfg.get("modernization.slice.include_routes", []) or []]
    for e in eps:
        rest = e.get("route") or e["id"].rsplit(":", 1)[-1]
        for b in base:
            if rest.startswith(b):
                rest = rest[len(b):]
        seg = rest.strip("/").split("/")[0] or "root"
        groups.setdefault(re.sub(r"[^a-z0-9]+", "-", seg.lower()).strip("-") or "root", []).append(e)
    return groups


def features_for(eng: Engine, ep_ids: set[str]) -> list[dict]:
    out = []
    for f in load_inventory(eng.ws).get("features", []):
        if ep_ids & set(f.get("entry_points", [])):
            spec = load_feature(eng.ws, f["id"])
            if spec:
                out.append(spec)
    return out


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
