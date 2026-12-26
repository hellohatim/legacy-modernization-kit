"""Optional vector/keyword index over specs and evidence reports. SQLite FTS5, no extra service."""
from __future__ import annotations

import sqlite3
from pathlib import Path


def index_path(ws) -> Path:
    return ws.lmk / "vectors.sqlite"


def rebuild(ws) -> int:
    path = index_path(ws)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = sqlite3.connect(path)
    con.execute("CREATE VIRTUAL TABLE docs USING fts5(path, body)")
    n = 0
    for folder in (ws.model, ws.root / "specs", ws.reports_dir, ws.root / "design"):
        if not folder.exists():
            continue
        for f in folder.rglob("*"):
            if f.is_file() and f.suffix.lower() in {".md", ".yaml", ".yml", ".json", ".txt"}:
                con.execute("INSERT INTO docs(path, body) VALUES (?, ?)",
                            (f.relative_to(ws.root).as_posix(), f.read_text(encoding="utf-8", errors="replace")[:20000]))
                n += 1
    con.commit()
    con.close()
    return n


def search(ws, query: str, limit: int = 10) -> list[dict]:
    path = index_path(ws)
    if not path.exists():
        rebuild(ws)
    con = sqlite3.connect(path)
    safe = '"' + (query or "").replace('"', '""') + '"'
    rows = con.execute("SELECT path, snippet(docs, 1, '', '', '…', 12) FROM docs WHERE docs MATCH ? LIMIT ?",
                       (safe, limit)).fetchall()
    con.close()
    return [{"path": p, "snippet": s} for p, s in rows]
