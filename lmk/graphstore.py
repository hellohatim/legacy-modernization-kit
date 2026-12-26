"""Query the per-repo SQLite evidence graphs and fold connector output into an estate graph."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .util import read_json, write_json
from .workspace import Workspace


def _open(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def list_nodes(ws: Workspace, kind: str | None = None) -> list[dict]:
    out = []
    for db_path in sorted(ws.graph_dir.glob("*/graph.sqlite")):
        db = _open(db_path)
        if not db:
            continue
        sql = "SELECT id, kind, label, props FROM nodes" + (" WHERE kind=?" if kind else "")
        rows = db.execute(sql, (kind,) if kind else ()).fetchall()
        repo = db_path.parent.name
        out += [{"repo": repo, "id": r["id"], "kind": r["kind"], "label": r["label"],
                 "props": json.loads(r["props"] or "{}")} for r in rows]
        db.close()
    return out


def neighbors(ws: Workspace, node_id: str) -> dict[str, Any]:
    hits = []
    for db_path in sorted(ws.graph_dir.glob("*/graph.sqlite")):
        db = _open(db_path)
        if not db:
            continue
        node = db.execute("SELECT id, kind, label, props FROM nodes WHERE id=?", (node_id,)).fetchone()
        if node:
            outs = db.execute("SELECT dst, kind FROM edges WHERE src=?", (node_id,)).fetchall()
            ins = db.execute("SELECT src, kind FROM edges WHERE dst=?", (node_id,)).fetchall()
            hits.append({"repo": db_path.parent.name, "node": dict(node),
                         "out": [{"id": r["dst"], "kind": r["kind"]} for r in outs],
                         "in": [{"id": r["src"], "kind": r["kind"]} for r in ins]})
        db.close()
    return {"id": node_id, "hits": hits}


def summary(ws: Workspace) -> dict[str, Any]:
    repos = []
    for path in sorted(ws.graph_dir.glob("*/summary.json")):
        repos.append(read_json(path, {}))
    estate = read_json(ws.graph_dir / "_estate" / "summary.json", {})
    return {"repos": repos, "estate": estate, "nodes": len(list_nodes(ws))}


def attach_datadog(ws: Workspace) -> dict[str, Any]:
    """Add Datadog services, monitors and traces as estate nodes and link them to matching routes."""
    raw = ws.evidence / "raw" / "datadog"
    if not raw.exists():
        return {"attached": False, "reason": "no Datadog harvest under evidence/raw/datadog"}
    services = read_json(raw / "services.json", []) or []
    monitors = read_json(raw / "monitors.json", []) or []
    traces = read_json(raw / "traces.json", []) or []
    if isinstance(services, dict):
        services = services.get("host_list") or services.get("data") or []
    dest = ws.graph_dir / "_estate"
    dest.mkdir(parents=True, exist_ok=True)
    db_path = dest / "graph.sqlite"
    if db_path.exists():
        db_path.unlink()
    db = sqlite3.connect(db_path)
    db.executescript("""
        CREATE TABLE nodes(id TEXT PRIMARY KEY, kind TEXT NOT NULL, label TEXT, props TEXT);
        CREATE TABLE edges(src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(src, dst, kind));
    """)

    def node(i, kind, label, props=None):
        db.execute("INSERT OR REPLACE INTO nodes VALUES (?,?,?,?)", (i, kind, label, json.dumps(props or {})))

    def edge(a, b, kind):
        db.execute("INSERT OR IGNORE INTO edges VALUES (?,?,?)", (a, b, kind))

    for s in services if isinstance(services, list) else []:
        name = str(s.get("name") or s.get("host_name") or s.get("id") or "service")
        node(f"SVC-{name}", "service", name, s if isinstance(s, dict) else {"raw": s})
    for m in monitors if isinstance(monitors, list) else []:
        mid = str(m.get("id") or m.get("name") or "monitor")
        node(f"MON-{mid}", "monitor", str(m.get("name") or mid), m if isinstance(m, dict) else {})
        for tag in m.get("tags") or []:
            if str(tag).startswith("service:"):
                edge(f"MON-{mid}", f"SVC-{str(tag).split(':', 1)[1]}", "watches")
    routes = {e.get("route"): e["id"] for g in ws.graph_dir.glob("*/entry_points.json")
              for e in (read_json(g, []) or []) if e.get("route")}
    for i, t in enumerate(traces if isinstance(traces, list) else []):
        tid = str(t.get("trace_id") or t.get("id") or i)
        route = t.get("route") or t.get("resource") or t.get("path")
        node(f"TRC-{tid}", "trace", str(route or tid), t if isinstance(t, dict) else {})
        if route and route in routes:
            edge(routes[route], f"TRC-{tid}", "observed_in")
        svc = t.get("service")
        if svc:
            edge(f"TRC-{tid}", f"SVC-{svc}", "emitted_by")
    db.commit()
    counts = {"services": db.execute("SELECT count(*) FROM nodes WHERE kind='service'").fetchone()[0],
              "monitors": db.execute("SELECT count(*) FROM nodes WHERE kind='monitor'").fetchone()[0],
              "traces": db.execute("SELECT count(*) FROM nodes WHERE kind='trace'").fetchone()[0]}
    db.close()
    write_json(dest / "summary.json", {"attached": True, **counts})
    return {"attached": True, **counts}
