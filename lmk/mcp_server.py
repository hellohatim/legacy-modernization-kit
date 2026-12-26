"""Minimal MCP server (stdio JSON-RPC): graph lookup and spec search for interactive agents."""
from __future__ import annotations

import json
import sys

from .vectors import search
from .workspace import Workspace


def _reply(msg_id, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}) + "\n")
    sys.stdout.flush()


def handle(ws: Workspace, msg: dict) -> None:
    mid, method = msg.get("id"), msg.get("method")
    if method == "initialize":
        _reply(mid, {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
                     "serverInfo": {"name": "lmk", "version": "0.1.0"}})
    elif method == "tools/list":
        _reply(mid, {"tools": [
            {"name": "lmk_search", "description": "Search specs and evidence",
             "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}},
            {"name": "lmk_status", "description": "Engagement phase status",
             "inputSchema": {"type": "object", "properties": {}}},
            {"name": "lmk_graph", "description": "Evidence graph summary or one node",
             "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}}},
        ]})
    elif method == "tools/call":
        name = (msg.get("params") or {}).get("name")
        args = (msg.get("params") or {}).get("arguments") or {}
        if name == "lmk_search":
            text = json.dumps(search(ws, args.get("query") or "", 8))
        elif name == "lmk_status":
            from . import ops
            st = ops.status(ws)
            text = json.dumps({"engagement": st["engagement"], "phases": [{"id": p["id"], "status": p["status"]} for p in st["phases"]]})
        elif name == "lmk_graph":
            from .graphstore import neighbors, summary
            text = json.dumps(neighbors(ws, args["id"]) if args.get("id") else summary(ws))
        else:
            text = f"unknown tool {name}"
        _reply(mid, {"content": [{"type": "text", "text": text}]})
    elif method == "notifications/initialized":
        return
    elif mid is not None:
        _reply(mid, {})


def main() -> int:
    ws = Workspace.find()
    for line in sys.stdin:
        line = line.strip()
        if line:
            handle(ws, json.loads(line))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
