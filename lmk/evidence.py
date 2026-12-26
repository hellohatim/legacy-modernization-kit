"""Evidence IDs are self-describing locators: EVD-<repo>:<repo-relative-path>:<start>-<end>.

They resolve against the read-only source snapshot, so every citation in a spec can be verified mechanically.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .workspace import Workspace

EVD_RE = re.compile(r"^EVD-(?P<repo>[^:]+):(?P<path>.+):(?P<a>\d+)-(?P<b>\d+)$")
_TEST_RE = re.compile(r"(\.test\.|\.spec\.|/__tests__/|(^|/)tests?/)")


@dataclass
class EvidenceRef:
    repo: str
    path: str
    start: int
    end: int

    @property
    def id(self) -> str:
        return f"EVD-{self.repo}:{self.path}:{self.start}-{self.end}"


def parse_ref(ref: str) -> EvidenceRef | None:
    m = EVD_RE.match(ref or "")
    if not m:
        return None
    return EvidenceRef(m["repo"], m["path"], int(m["a"]), int(m["b"]))


def classify_path(path: str) -> str:
    """Independent source type of a file, used for corroboration (docs/03 §3)."""
    p = path.replace("\\", "/")
    if _TEST_RE.search(p):
        return "test"
    if p.endswith((".prisma", ".sql", ".xml")) or "/migrations/" in p or p.endswith("web.xml"):
        return "schema"
    if p.lower().endswith((".md", ".mdx", ".txt", ".rst")) or p.startswith("docs/"):
        return "doc"
    return "code"


class EvidenceResolver:
    """Resolves evidence refs against the workspace's source snapshots (cached line counts)."""

    def __init__(self, ws: Workspace, max_range_lines: int = 80):
        self.ws = ws
        self.max_range = max_range_lines
        self._lines: dict[tuple[str, str], list[str] | None] = {}

    def lines(self, repo: str, path: str) -> list[str] | None:
        key = (repo, path)
        if key not in self._lines:
            f = (self.ws.source_dir(repo) / path)
            try:
                resolved = f.resolve()
                resolved.relative_to(self.ws.source_dir(repo).resolve())
                self._lines[key] = resolved.read_text(encoding="utf-8", errors="replace").splitlines() if resolved.is_file() else None
            except (ValueError, OSError):
                self._lines[key] = None
        return self._lines[key]

    def check(self, ref: str) -> str | None:
        """Return None if the reference resolves precisely, otherwise a reason string."""
        parsed = parse_ref(ref)
        if not parsed:
            return "malformed evidence id (expected EVD-<repo>:<path>:<start>-<end>)"
        lines = self.lines(parsed.repo, parsed.path)
        if lines is None:
            return f"file not found in snapshot: {parsed.repo}:{parsed.path}"
        if parsed.start < 1 or parsed.end < parsed.start:
            return "invalid line range"
        if parsed.end > len(lines):
            return f"line range {parsed.start}-{parsed.end} exceeds file length {len(lines)}"
        if parsed.end - parsed.start + 1 > self.max_range:
            return f"range of {parsed.end - parsed.start + 1} lines is too broad (max {self.max_range}); cite the specific lines"
        text = "\n".join(lines[parsed.start - 1: parsed.end]).strip()
        if not text:
            return "cited lines are blank"
        return None

    def excerpt(self, ref: str, max_lines: int = 12) -> str:
        parsed = parse_ref(ref)
        if not parsed:
            return ""
        lines = self.lines(parsed.repo, parsed.path) or []
        seg = lines[parsed.start - 1: min(parsed.end, parsed.start - 1 + max_lines)]
        return "\n".join(seg)
