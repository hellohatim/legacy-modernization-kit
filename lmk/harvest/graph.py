"""P1 deterministic harvest: snapshot -> entry points, entities, guards, import graph (JSON + SQLite)."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from ..util import write_json
from .nextjs import harvest as harvest_nextjs
from .prisma import parse_prisma

CODE_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs")
ENV_RE = re.compile(r"\bprocess\.env\.([A-Z][A-Z0-9_]*)")


def load_files(src_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in src_dir.rglob("*"):
        if p.is_file() and (p.suffix.lower() in CODE_EXT or p.suffix == ".prisma" or p.name == "package.json"):
            out[p.relative_to(src_dir).as_posix()] = p.read_text(encoding="utf-8", errors="replace")
    return out


def profile_from(files: dict[str, str]) -> dict[str, Any]:
    prof: dict[str, Any] = {"frameworks": [], "dependencies": {}, "scripts": {}, "env_vars": {}}
    pkg = files.get("package.json")
    if pkg:
        try:
            data = json.loads(pkg)
            deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
            prof["name"] = data.get("name")
            prof["dependencies"] = deps
            prof["scripts"] = data.get("scripts", {})
            for key, label in (("next", "Next.js"), ("react", "React"), ("@prisma/client", "Prisma"), ("next-auth", "Auth.js"),
                               ("@modelcontextprotocol/sdk", "MCP"), ("vitest", "Vitest"), ("jest", "Jest"), ("zod", "Zod")):
                if key in deps:
                    prof["frameworks"].append(f"{label} {deps[key]}")
        except json.JSONDecodeError:
            pass
    for path, text in files.items():
        if path.endswith(CODE_EXT):
            for m in ENV_RE.finditer(text):
                prof["env_vars"].setdefault(m.group(1), []).append(path)
    prof["env_vars"] = {k: sorted(set(v))[:8] for k, v in sorted(prof["env_vars"].items())}
    return prof


def build_graph(repo_id: str, src_dir: Path, graph_dir: Path) -> dict[str, Any]:
    graph_dir.mkdir(parents=True, exist_ok=True)
    files = load_files(src_dir)
    prisma_files = [p for p in files if p.endswith(".prisma")]
    entities, enums = [], []
    for pf in prisma_files:
        parsed = parse_prisma(files[pf], repo_id, pf)
        entities += parsed["entities"]
        enums += parsed["enums"]
    model_names = [e["name"] for e in entities]
    code_files = {p: t for p, t in files.items() if p.endswith(CODE_EXT)}
    h = harvest_nextjs(repo_id, code_files, model_names)
    eps = h["entry_points"]
    prof = profile_from(files)

    ent_ids = {e["name"]: e["id"] for e in entities}
    for ep in eps:
        ep["repo"] = repo_id
        ep["entities_read"] = [ent_ids[m] for m in ep["slice_models"]["read"] if m in ent_ids]
        ep["entities_written"] = [ent_ids[m] for m in ep["slice_models"]["write"] if m in ent_ids]

    # SQLite graph (nodes/edges) -- queried by agents through the evidence reports and by `lmk graph`
    db_path = graph_dir / "graph.sqlite"
    if db_path.exists():
        db_path.unlink()
    db = sqlite3.connect(db_path)
    db.executescript("""
        CREATE TABLE nodes(id TEXT PRIMARY KEY, kind TEXT NOT NULL, label TEXT, props TEXT);
        CREATE TABLE edges(src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(src, dst, kind));
        CREATE INDEX edges_dst ON edges(dst, kind);
    """)

    def node(i: str, kind: str, label: str, props: dict | None = None) -> None:
        db.execute("INSERT OR REPLACE INTO nodes VALUES (?,?,?,?)", (i, kind, label, json.dumps(props or {})))

    def edge(a: str, b: str, kind: str) -> None:
        db.execute("INSERT OR IGNORE INTO edges VALUES (?,?,?)", (a, b, kind))

    for e in entities:
        node(e["id"], "entity", e["name"], {"table": e["table"]})
        for r in e["relations"]:
            edge(e["id"], r["target"], "relates_to")
    for g in h["guards"]:
        node(f"GUARD-{g['name']}", "guard", g["name"], g)
    for p, info in h["files"].items():
        node(f"FILE-{p}", "test" if info["is_test"] else "file", p, {"lines": info["lines"]})
        for d in info["imports"]:
            edge(f"FILE-{p}", f"FILE-{d}", "imports")
    for src, tests in h["tested_by"].items():
        for t in tests:
            edge(f"FILE-{t}", f"FILE-{src}", "covers")
    for ep in eps:
        node(ep["id"], ep["kind"], ep.get("route") or ep.get("function") or ep.get("tool") or ep["file"], {"file": ep["file"]})
        edge(ep["id"], f"FILE-{ep['file']}", "defined_in")
        for g in ep["guards_direct"]:
            edge(ep["id"], f"GUARD-{g}", "guarded_by")
        for inh in ep["guards_inherited"]:
            for g in inh["guards"]:
                edge(ep["id"], f"GUARD-{g}", "guarded_by_inherited")
        for en in ep["entities_read"]:
            edge(ep["id"], en, "reads")
        for en in ep["entities_written"]:
            edge(ep["id"], en, "writes")
        for a in ep["actions_reachable"]:
            edge(ep["id"], a, "invokes")
    db.commit()
    db.close()

    # classify unguarded endpoints (a deterministic fact the critic cares about)
    by_kind: dict[str, int] = {}
    for ep in eps:
        by_kind[ep["kind"]] = by_kind.get(ep["kind"], 0) + 1

    write_json(graph_dir / "entry_points.json", eps)
    write_json(graph_dir / "entities.json", {"entities": entities, "enums": enums})
    write_json(graph_dir / "files.json", h["files"])
    write_json(graph_dir / "guards.json", h["guards"])
    write_json(graph_dir / "profile.json", prof)
    summary = {
        "repo": repo_id, "entry_points": len(eps), "by_kind": by_kind, "entities": len(entities), "enums": len(enums),
        "guards": [g["name"] for g in h["guards"]], "files": len(h["files"]),
        "tests": sum(1 for i in h["files"].values() if i["is_test"]), "frameworks": prof["frameworks"],
    }
    write_json(graph_dir / "summary.json", summary)
    return summary
