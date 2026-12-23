"""Deterministic harvest for Next.js App Router + Server Actions + Prisma code.

Produces entry points (pages, route handlers, server actions, middleware/proxy, MCP tools), guards,
Prisma usage, import graph and test links. No LLM is involved; every fact carries a file:line locator.
"""
from __future__ import annotations

import re
from collections import deque
from typing import Any

HTTP = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
READ_OPS = {"findMany", "findFirst", "findFirstOrThrow", "findUnique", "findUniqueOrThrow", "count", "aggregate", "groupBy"}
WRITE_OPS = {"create", "createMany", "update", "updateMany", "upsert", "delete", "deleteMany"}
PRISMA_CALL = re.compile(r"\b(?:prisma|db|tx|client)\.([a-z]\w*)\.(" + "|".join(sorted(READ_OPS | WRITE_OPS)) + r")\(")
RAW_SQL = re.compile(r"\$(?:queryRaw|executeRaw|queryRawUnsafe|executeRawUnsafe)")
IMPORT_RE = re.compile(r"""(?:import|export)\s+(?:type\s+)?(?:[^'"\n;]*?\sfrom\s+)?['"]([^'"]+)['"]|import\(\s*['"]([^'"]+)['"]\s*\)""")
MOCK_RE = re.compile(r"""vi\.(?:mock|doMock)\(\s*['"]([^'"]+)['"]""")
EXPORT_FN = re.compile(r"^export\s+(?:default\s+)?(?:async\s+)?function\s+(\w+)", re.M)
EXPORT_CONST = re.compile(r"^export\s+const\s+(\w+)\b", re.M)
EXPORT_DESTRUCT = re.compile(r"^export\s+const\s+\{([^}]+)\}", re.M)
REGISTER_TOOL = re.compile(r"""\b(?:registerTool|tool)\(\s*['"]([\w.\-]+)['"]""")
GUARD_DEF = re.compile(r"^export\s+(?:async\s+)?function\s+((?:require[A-Z]\w*)|(?:authenticate\w*)|(?:apiRoute\w*))|^export\s+const\s+((?:require[A-Z]\w*)|(?:apiRoute\w*)|(?:authenticate\w*))\b", re.M)
EXTENSIONS = ["", ".ts", ".tsx", ".js", ".jsx", ".mjs", "/index.ts", "/index.tsx", "/index.js"]
METADATA_FILES = {"manifest", "robots", "sitemap", "icon", "opengraph-image", "apple-icon"}


def is_test(path: str) -> bool:
    return bool(re.search(r"(\.test\.|\.spec\.|/__tests__/|^src/test/|(^|/)tests?/)", path))


def _first_code_lines(text: str, n: int = 6) -> list[str]:
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith(("//", "/*", "*", "*/")):
            continue
        out.append(s)
        if len(out) >= n:
            break
    return out


def has_use_server(text: str) -> bool:
    return any(re.match(r"""^["']use server["'];?$""", s) for s in _first_code_lines(text, 3))


def block_end(lines: list[str], start: int, limit: int = 600) -> int:
    """Index of the last line of the statement/function starting at `start` (0-based). Heuristic scanner that
    understands strings, template literals and comments, and brace/paren balance."""
    depth = 0
    seen_open = False
    brace_open = False
    in_block_comment = False
    quote = ""
    last = min(len(lines), start + limit)
    for idx in range(start, last):
        line = lines[idx]
        i = 0
        while i < len(line):
            ch = line[i]
            nxt = line[i + 1] if i + 1 < len(line) else ""
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 1
            elif quote:
                if ch == "\\":
                    i += 1
                elif ch == quote:
                    quote = ""
            else:
                if ch == "/" and nxt == "/":
                    break
                if ch == "/" and nxt == "*":
                    in_block_comment = True
                    i += 1
                elif ch in "'\"`":
                    quote = ch
                elif ch in "({[":
                    depth += 1
                    seen_open = True
                    if ch == "{":
                        brace_open = True
                elif ch in ")}]":
                    depth -= 1
            i += 1
        if quote in ("'", '"'):
            quote = ""  # unterminated simple string (e.g. apostrophe in JSX text): recover per line
        if seen_open and depth <= 0 and (brace_open or line.rstrip().endswith(";")):
            return idx
    return min(len(lines) - 1, start + 60)


def derive_route(path: str) -> tuple[str, str] | None:
    """(route, kind) for app-router files, else None."""
    m = re.match(r"^(?:src/)?app/(.*)$", path)
    if not m:
        return None
    parts = m.group(1).split("/")
    name = parts[-1]
    stem = name.rsplit(".", 1)[0]
    segs = []
    for seg in parts[:-1]:
        if re.fullmatch(r"\(.*\)", seg):          # route group
            continue
        if seg.startswith("@"):                    # parallel route slot
            continue
        d = re.fullmatch(r"\[\.\.\.(\w+)\]", seg)
        o = re.fullmatch(r"\[\[\.\.\.(\w+)\]\]", seg)
        s = re.fullmatch(r"\[(\w+)\]", seg)
        segs.append(f":{d.group(1)}..." if d else f":{o.group(1)}..." if o else f":{s.group(1)}" if s else seg)
    route = "/" + "/".join(segs)
    if stem == "page":
        return route, "ui_route"
    if stem == "route":
        return route, "http_endpoint"
    if stem in METADATA_FILES and name.endswith((".ts", ".tsx")):
        return (route.rstrip("/") + "/" + stem).replace("//", "/"), "metadata_route"
    return None


def _models_in(text: str, model_by_lower: dict[str, str]) -> tuple[set[str], set[str], bool]:
    reads, writes = set(), set()
    for m in PRISMA_CALL.finditer(text):
        model = model_by_lower.get(m.group(1).lower())
        if not model:
            continue
        (reads if m.group(2) in READ_OPS else writes).add(model)
    return reads, writes, bool(RAW_SQL.search(text))


def _guards_in(text: str, guard_names: set[str]) -> list[str]:
    found = []
    for g in sorted(guard_names):
        if re.search(rf"\b{re.escape(g)}\s*\(", text):
            found.append(g)
    if re.search(r"\bauth\s*\(\s*\)", text):
        found.append("auth")
    return found


LOCAL_FN = re.compile(r"^(?:export\s+)?(?:async\s+)?function\s+(\w+)|^(?:export\s+)?const\s+(\w+)\s*=\s*(?:cache\()?(?:async\s*)?(?:\(|function)", re.M)
SESSION_DEF = re.compile(r"^export\s+(?:const|async function|function)\s+(get\w*(?:User|Identity|Session)\w*)", re.M)


def _local_guard_map(text: str, lines: list[str], guard_names: set[str], session_names: set[str]) -> dict[str, dict]:
    """Per-file map: function -> guards/session lookups it reaches, following same-file helper calls transitively."""
    funcs: dict[str, str] = {}
    for m in LOCAL_FN.finditer(text):
        name = m.group(1) or m.group(2)
        idx = text[: m.start()].count("\n")
        funcs[name] = "\n".join(lines[idx: block_end(lines, idx) + 1])
    info = {n: {"guards": set(_guards_in(b, guard_names)), "session": set(_session_in(b, session_names)), "calls": {c for c in funcs if c != n and re.search(rf"\b{re.escape(c)}\s*\(", b)}}
            for n, b in funcs.items()}
    for _ in range(3):
        for n, i in info.items():
            for c in list(i["calls"]):
                i["guards"] |= info[c]["guards"]
                i["session"] |= info[c]["session"]
                i["calls"] |= info[c]["calls"] - {n}
    return info


def _session_in(text: str, session_names: set[str]) -> list[str]:
    return sorted(n for n in session_names if re.search(rf"\b{re.escape(n)}\s*\(", text))


def resolve_import(spec: str, from_path: str, files: dict[str, str]) -> str | None:
    if spec.startswith("@/"):
        base = "src/" + spec[2:]
    elif spec.startswith("."):
        parts = from_path.split("/")[:-1]
        for seg in spec.split("/"):
            if seg == "..":
                if parts:
                    parts.pop()
            elif seg != ".":
                parts.append(seg)
        base = "/".join(parts)
    else:
        return None
    for ext in EXTENSIONS:
        cand = base + ext
        if cand in files:
            return cand
    return None


def harvest(repo: str, files: dict[str, str], model_names: list[str]) -> dict[str, Any]:
    texts = {p: t for p, t in files.items() if p.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs"))}
    lines_of = {p: t.splitlines() for p, t in texts.items()}
    model_by_lower = {m.lower(): m for m in model_names}

    # ----- guard catalog ------------------------------------------------------------------------
    guard_defs: dict[str, str] = {}
    for p, t in texts.items():
        if is_test(p):
            continue
        for m in GUARD_DEF.finditer(t):
            name = m.group(1) or m.group(2)
            guard_defs.setdefault(name, p)
    guard_names = set(guard_defs)
    session_names: set[str] = {"auth"}
    for p, t in texts.items():
        if not is_test(p):
            session_names.update(SESSION_DEF.findall(t))
    local_maps = {p: _local_guard_map(t, lines_of[p], guard_names, session_names) for p, t in texts.items() if not is_test(p)}

    # ----- imports, models, tests per file ------------------------------------------------------
    imports: dict[str, list[str]] = {}
    externals: dict[str, set[str]] = {}
    file_info: dict[str, dict] = {}
    for p, t in texts.items():
        specs = [a or b for a, b in IMPORT_RE.findall(t)] + MOCK_RE.findall(t)
        local, ext = [], set()
        for s in specs:
            r = resolve_import(s, p, texts)
            if r:
                if r != p and r not in local:
                    local.append(r)
            elif not s.startswith((".", "@/")):
                ext.add(s.split("/")[0] if not s.startswith("@") else "/".join(s.split("/")[:2]))
        imports[p] = local
        externals[p] = ext
        reads, writes, raw = _models_in(t, model_by_lower)
        file_info[p] = {"path": p, "lines": len(lines_of[p]), "is_test": is_test(p), "use_server": has_use_server(t),
                        "models_read": sorted(reads), "models_write": sorted(writes), "raw_sql": raw,
                        "guards": _guards_in(t, guard_names), "imports": local, "externals": sorted(ext)}
    tested_by: dict[str, list[str]] = {}
    for p, deps in imports.items():
        if is_test(p):
            for d in deps:
                tested_by.setdefault(d, []).append(p)

    # ----- entry points ------------------------------------------------------------------------
    eps: list[dict] = []
    actions_by_file: dict[str, list[str]] = {}

    def add_ep(ep_id: str, kind: str, path: str, start: int, end: int, **extra: Any) -> dict:
        body = "\n".join(lines_of[path][start - 1: end])
        reads, writes, raw = _models_in(body, model_by_lower)
        direct = _guards_in(body, guard_names)
        session = set(_session_in(body, session_names))
        via: dict[str, list[str]] = {}
        for fn, i in local_maps.get(path, {}).items():
            if re.search(rf"\b{re.escape(fn)}\s*\(", body) and fn != extra.get("function"):
                for g in sorted(i["guards"] - set(direct)):
                    via.setdefault(g, []).append(fn)
                session |= i["session"]
        ep = {"id": ep_id, "kind": kind, "file": path, "start": start, "end": end,
              "guards_direct": direct, "guards_via_helpers": {g: sorted(set(v)) for g, v in via.items()},
              "session_lookups": sorted(session), "models_direct": {"read": sorted(reads), "write": sorted(writes)},
              "raw_sql": raw, **extra}
        eps.append(ep)
        return ep

    for p in sorted(texts):
        if is_test(p):
            continue
        t, ls = texts[p], lines_of[p]
        dr = derive_route(p)
        if dr and p.endswith(("page.tsx", "page.ts", "page.jsx", "page.js")) and dr[1] == "ui_route":
            add_ep(f"EP-{repo}:page:{dr[0]}", "ui_route", p, 1, len(ls), route=dr[0])
        elif dr and dr[1] == "http_endpoint":
            names: list[tuple[str, int]] = []
            for m in EXPORT_FN.finditer(t):
                if m.group(1) in HTTP:
                    names.append((m.group(1), t[: m.start()].count("\n")))
            for m in EXPORT_CONST.finditer(t):
                if m.group(1) in HTTP:
                    names.append((m.group(1), t[: m.start()].count("\n")))
            for m in EXPORT_DESTRUCT.finditer(t):
                for n in (x.strip() for x in m.group(1).split(",")):
                    if n in HTTP:
                        names.append((n, t[: m.start()].count("\n")))
            for method, idx in sorted(set(names), key=lambda x: x[1]):
                end = block_end(ls, idx)
                add_ep(f"EP-{repo}:api:{method}:{dr[0]}", "http_endpoint", p, idx + 1, end + 1, route=dr[0], method=method)
        elif dr and dr[1] == "metadata_route":
            add_ep(f"EP-{repo}:meta:{dr[0]}", "metadata_route", p, 1, len(ls), route=dr[0])
        elif re.search(r"(^|/)(proxy|middleware)\.(ts|js)$", p) and p.count("/") <= 1:
            add_ep(f"EP-{repo}:middleware:{p}", "middleware", p, 1, len(ls))
        if file_info[p]["use_server"]:
            for m in EXPORT_FN.finditer(t):
                idx = t[: m.start()].count("\n")
                end = block_end(ls, idx)
                ep = add_ep(f"EP-{repo}:action:{p}:{m.group(1)}", "server_action", p, idx + 1, end + 1, function=m.group(1))
                actions_by_file.setdefault(p, []).append(ep["id"])
        for m in REGISTER_TOOL.finditer(t):
            idx = t[: m.start()].count("\n")
            end = block_end(ls, idx)
            add_ep(f"EP-{repo}:mcp:{m.group(1)}", "mcp_tool", p, idx + 1, end + 1, tool=m.group(1))

    # ----- per-entry-point slicing ---------------------------------------------------------------
    action_eps = {ep["id"]: ep for ep in eps if ep["kind"] == "server_action"}

    def inherited_guards(path: str) -> list[dict]:
        out = []
        m = re.match(r"^((?:src/)?app)/(.*)$", path)
        if not m:
            return out
        parts = m.group(2).split("/")[:-1]
        for depth in range(len(parts), -1, -1):
            lay = "/".join([m.group(1), *parts[:depth], "layout.tsx"])
            if lay in file_info and file_info[lay]["guards"]:
                out.append({"from": lay, "guards": file_info[lay]["guards"]})
        return out

    for ep in eps:
        p = ep["file"]
        seen = {p: 0}
        q = deque([p])
        while q and len(seen) < 45:
            cur = q.popleft()
            if seen[cur] >= 3:
                continue
            for d in imports.get(cur, []):
                if d not in seen and not is_test(d):
                    seen[d] = seen[cur] + 1
                    q.append(d)
        slice_files = sorted(seen, key=lambda x: (seen[x], x))
        sr, sw = set(), set()
        for f in slice_files:
            sr.update(file_info[f]["models_read"])
            sw.update(file_info[f]["models_write"])
        ep["slice_files"] = slice_files
        ep["slice_models"] = {"read": sorted(sr), "write": sorted(sw)}
        ep["guards_inherited"] = inherited_guards(p)
        ep["tests"] = sorted(set(tested_by.get(p, [])))
        reachable = []
        if ep["kind"] in ("ui_route", "metadata_route", "middleware"):
            others = [f for f in slice_files if f != p]
            for aid, aep in action_eps.items():
                afile, fn = aep["file"], aep["function"]
                if afile in slice_files and afile != p and any(re.search(rf"\b{re.escape(fn)}\b", texts[o]) for o in others if o != afile):
                    reachable.append(aid)
        ep["actions_reachable"] = reachable

    return {
        "entry_points": eps,
        "files": file_info,
        "guards": [{"name": n, "defined_in": f} for n, f in sorted(guard_defs.items())],
        "tested_by": {k: sorted(set(v)) for k, v in tested_by.items()},
    }
