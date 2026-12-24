"""Workspace git repository: every completed unit is a checkpoint commit (state machine + audit trail)."""
from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from .util import no_console_kwargs

GITIGNORE = """# LMK workspace
.lmk/runs/
.lmk/run.pid
.lmk/run.log
.lmk/STOP
.lmk/locks/
.lmk/state/*.tmp
.tmp-*
__pycache__/
.lmk/env/
env/
target/*/target/
parity/results/screenshots/
"""

_BASE = ["-c", "user.name=lmk", "-c", "user.email=lmk@localhost", "-c", "commit.gpgsign=false",
         "-c", "core.autocrlf=false", "-c", "core.safecrlf=false"]


class WorkspaceGit:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.Lock()

    def _git(self, *args: str, check: bool = False) -> subprocess.CompletedProcess:
        r = subprocess.run(["git", "-C", str(self.root), *_BASE, *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", **no_console_kwargs())
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
        return r

    @property
    def enabled(self) -> bool:
        return (self.root / ".git").exists()

    def init(self) -> None:
        with self._lock:
            if not self.enabled:
                self._git("init", "-b", "main", check=True)
            gi = self.root / ".gitignore"
            if not gi.exists():
                gi.write_text(GITIGNORE, encoding="utf-8", newline="\n")
            self._git("add", "-A")
            self._git("commit", "-m", "lmk: initialise workspace", "--allow-empty")

    def checkpoint(self, message: str) -> str | None:
        if not self.enabled:
            return None
        with self._lock:
            self._git("add", "-A", "--", ".", ":(exclude).lmk/locks")  # also for workspaces whose .gitignore predates the locks
            if not self._git("status", "--porcelain", "--", ".", ":(exclude).lmk/locks").stdout.strip():
                return None
            self._git("commit", "-q", "-m", message)
            return self._git("rev-parse", "--short", "HEAD").stdout.strip()

    def dirty(self, prefixes: list[str]) -> list[str]:
        """Paths under `prefixes` that differ from HEAD (modified, added or deleted)."""
        if not self.enabled:
            return []
        out = self._git("status", "--porcelain", "--untracked-files=all", "--", *prefixes).stdout
        return [line[3:].strip().strip('"') for line in out.splitlines() if line.strip()]

    def restore(self, paths: list[str]) -> list[str]:
        """Restore tracked files to HEAD; returns the paths that could not be restored."""
        failed = []
        with self._lock:
            for p in paths:
                r = self._git("checkout", "--", p)
                if r.returncode != 0:
                    failed.append(p)
        return failed
