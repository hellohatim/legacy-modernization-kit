"""P1 deterministic harvest: snapshot -> entry points, entities, guards, import graph (JSON + SQLite)."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from ..util import write_json
from .angular import harvest_angular
from .nextjs import harvest as harvest_nextjs
from .prisma import parse_prisma
from .struts import harvest_struts

CODE_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs")
HARVEST_EXT = CODE_EXT + (".java", ".xml", ".jsp", ".jspx", ".html", ".json", ".properties", ".sql", ".prisma", ".yml", ".yaml")
ENV_RE = re.compile(r"\bprocess\.env\.([A-Z][A-Z0-9_]*)")


def load_files(src_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in src_dir.rglob("*"):
        if p.is_file() and (p.suffix.lower() in HARVEST_EXT or p.name in ("package.json", "angular.json", "web.xml", "struts.xml")):
            out[p.relative_to(src_dir).as_posix()] = p.read_text(encoding="utf-8", errors="replace")
    return out


def detect_packs(files: dict[str, str]) -> list[str]:
    names = set(files)
    packs = []
    pkg = files.get("package.json", "")
    if any(p.endswith(("page.tsx", "page.ts", "page.jsx", "route.ts", "route.js")) for p in names) or '"next"' in pkg:
        packs.append("nextjs")
    if any(n.endswith("struts-config.xml") or n.endswith("struts.xml") or n.endswith("web.xml") for n in names) or any(
            n.endswith(".java") for n in names):
        packs.append("java-struts")
    if "angular.json" in names or "@angular/core" in pkg or any("angular.module" in t for t in files.values()):
        packs.append("angular")
    if not packs and any(p.endswith(CODE_EXT) for p in names):
        packs.append("nextjs")
    return packs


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
                               ("@modelcontextprotocol/sdk", "MCP"), ("vitest", "Vitest"), ("jest", "Jest"), ("zod", "Zod"),
                               ("@angular/core", "Angular"), ("angular", "AngularJS")):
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
    packs = detect_packs(files)
    code_files = {p: t for p, t in files.items() if p.endswith(CODE_EXT)}
    h = harvest_nextjs(repo_id, code_files, model_names) if "nextjs" in packs or not packs else {
        "entry_points": [], "files": {}, "guards": [], "tested_by": {}}
    eps = list(h["entry_points"])
    guards = list(h["guards"])
    file_info = dict(h["files"])
    tested_by = dict(h["tested_by"])
    extra_fw: list[str] = []
    if "java-struts" in packs:
        s = harvest_struts(repo_id, files)
        eps += s["entry_points"]
        guards += s["guards"]
        file_info.update(s["files"])
        entities += s["entities"]
        extra_fw += s["frameworks"]
    if "angular" in packs:
        a = harvest_angular(repo_id, files)
        eps += a["entry_points"]
        guards += a["guards"]
        file_info.update(a["files"])
        extra_fw += a["frameworks"]
    # de-dupe entry points by id; later packs win when the same id appears twice
    uniq = {ep["id"]: ep for ep in eps}
    eps = list(uniq.values())
    prof = profile_from(files)
    for fw in extra_fw:
        if fw not in prof["frameworks"]:
            prof["frameworks"].append(fw)
    prof["tech_packs"] = packs

    ent_ids = {e["name"]: e["id"] for e in entities}
    for ep in eps:
        ep["repo"] = repo_id
        ep.setdefault("slice_models", {"read": [], "write": []})
        ep.setdefault("guards_direct", [])
        ep.setdefault("guards_inherited", [])
        ep.setdefault("guards_via_helpers", {})
        ep.setdefault("session_lookups", [])
        ep.setdefault("models_direct", {"read": [], "write": []})
        ep.setdefault("slice_files", [ep["file"]])
        ep.setdefault("actions_reachable", [])
        ep.setdefault("tests", [])
        ep["entities_read"] = [ent_ids[m] for m in ep["slice_models"]["read"] if m in ent_ids]
        ep["entities_written"] = [ent_ids[m] for m in ep["slice_models"]["write"] if m in ent_ids]
        # map table names harvested from Java SQL onto entity ids
        for m in ep["slice_models"]["read"] + ep["slice_models"]["write"]:
            for e in entities:
                if m.lower() in (e["name"].lower(), e["table"].lower()) and e["id"] not in ep["entities_read"] + ep["entities_written"]:
                    (ep["entities_read"] if m in ep["slice_models"]["read"] else ep["entities_written"]).append(e["id"])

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
    seen_g = set()
    for g in guards:
        if g["name"] in seen_g:
            continue
        seen_g.add(g["name"])
        node(f"GUARD-{g['name']}", "guard", g["name"], g)
    for p, info in file_info.items():
        node(f"FILE-{p}", "test" if info.get("is_test") else "file", p, {"lines": info.get("lines")})
        for d in info.get("imports") or []:
            edge(f"FILE-{p}", f"FILE-{d}", "imports")
    for src, tests in tested_by.items():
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
    write_json(graph_dir / "files.json", file_info)
    write_json(graph_dir / "guards.json", guards)
    write_json(graph_dir / "profile.json", prof)
    summary = {
        "repo": repo_id, "entry_points": len(eps), "by_kind": by_kind, "entities": len(entities), "enums": len(enums),
        "guards": sorted({g["name"] for g in guards}), "files": len(file_info),
        "tests": sum(1 for i in file_info.values() if i.get("is_test")), "frameworks": prof["frameworks"],
        "tech_packs": packs,
    }
    write_json(graph_dir / "summary.json", summary)
    return summary
