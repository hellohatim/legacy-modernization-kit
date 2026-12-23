"""ScopeGuard: detect (and undo) writes an agent made outside the files it was assigned."""
from __future__ import annotations

import os
from pathlib import Path

IGNORED_TOP = {".lmk", ".git", ".copilot", ".codex", ".claude", ".cursor", ".vscode", ".github", "__pycache__"}


def tree_stat(root: Path) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    root = Path(root)
    stack = [root]
    while stack:
        cur = stack.pop()
        try:
            it = list(os.scandir(cur))
        except OSError:
            continue
        for e in it:
            rel = os.path.relpath(e.path, root).replace("\\", "/")
            if cur == root and e.name in IGNORED_TOP:
                continue
            if e.is_dir(follow_symlinks=False):
                stack.append(Path(e.path))
            elif e.is_file(follow_symlinks=False):
                st = e.stat()
                out[rel] = (st.st_size, st.st_mtime_ns)
    return out


def changed(before: dict, after: dict) -> tuple[list[str], list[str], list[str]]:
    modified = [p for p in after if p in before and after[p] != before[p]]
    deleted = [p for p in before if p not in after]
    added = [p for p in after if p not in before]
    return sorted(modified), sorted(deleted), sorted(added)


def is_allowed(path: str, allowed: list[str]) -> bool:
    for a in allowed:
        if a.endswith("/"):
            if path.startswith(a):
                return True
        elif path == a:
            return True
    return False
