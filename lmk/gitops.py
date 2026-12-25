"""Workspace git repository: every completed unit is a checkpoint commit (state machine + audit trail)."""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .util import no_console_kwargs

GITIGNORE = """# LMK workspace
.lmk/runs/
.lmk/run.pid
.lmk/run.log
.lmk/STOP
.lmk/locks/
.lmk/worktrees/
.lmk/cache/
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
# never committed; listed in .git/info/exclude for workspaces whose .gitignore predates them
LOCAL_ONLY = (".lmk/locks/", ".lmk/worktrees/", ".lmk/cache/")


class WorkspaceGit:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.Lock()

    def _git(self, *args: str, check: bool = False, cwd: Path | None = None, env: dict | None = None,
             binary: bool = False) -> subprocess.CompletedProcess:
        r = subprocess.run(["git", "-C", str(cwd or self.root), *_BASE, *args], capture_output=True,
                           **({} if binary else {"text": True, "encoding": "utf-8", "errors": "replace"}),
                           env={**os.environ, **env} if env else None, **no_console_kwargs())
        if check and r.returncode != 0:
            err = r.stderr.decode("utf-8", "replace") if binary else r.stderr
            raise RuntimeError(f"git {' '.join(args)} failed: {err.strip()}")
        return r

    @property
    def enabled(self) -> bool:
        return (self.root / ".git").exists()

    def _ensure_excluded(self) -> None:
        f = self.root / ".git" / "info" / "exclude"
        text = f.read_text(encoding="utf-8") if f.exists() else ""
        missing = [p for p in LOCAL_ONLY if p not in text.splitlines()]
        if missing:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text + ("" if not text or text.endswith("\n") else "\n") + "\n".join(missing) + "\n", encoding="utf-8")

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
            self._ensure_excluded()
            self._git("add", "-A")
            if not self._git("status", "--porcelain").stdout.strip():
                return None
            self._git("commit", "-q", "-m", message)
            return self._git("rev-parse", "--short", "HEAD").stdout.strip()

    def dirty(self, prefixes: list[str]) -> list[str]:
        """Paths under `prefixes` that differ from HEAD (modified, added or deleted)."""
        if not self.enabled:
            return []
        out = self._git("status", "--porcelain", "--untracked-files=all", "--", *prefixes).stdout
        return [line[3:].strip().strip('"') for line in out.splitlines() if line.strip()]

    # ----- tasks (docs/14 §11.3) ---------------------------------------------------------
    def snapshot(self, message: str) -> str:
        """Commit the working tree as it is now - without moving HEAD or touching the index - and return the commit."""
        index = self.root / ".lmk" / "worktrees" / f".index-{uuid.uuid4().hex}"
        index.parent.mkdir(parents=True, exist_ok=True)
        env = {"GIT_INDEX_FILE": str(index)}
        try:
            with self._lock:
                self._ensure_excluded()
                self._git("read-tree", "HEAD", env=env, check=True)
                self._git("add", "-A", env=env, check=True)
                tree = self._git("write-tree", env=env, check=True).stdout.strip()
            return self._git("commit-tree", tree, "-p", "HEAD", "-m", message, check=True).stdout.strip()
        finally:
            index.unlink(missing_ok=True)

    def add_worktree(self, path: Path, branch: str, commit: str) -> None:
        with self._lock:
            self._git("worktree", "add", "-q", "-b", branch, str(path), commit, check=True)

    def commit_worktree(self, path: Path, message: str) -> str:
        """Commit everything changed in a task worktree; returns the new HEAD (unchanged when nothing changed)."""
        self._git("add", "-A", cwd=path, check=True)
        if self._git("status", "--porcelain", cwd=path).stdout.strip():
            self._git("commit", "-q", "--no-verify", "-m", message, cwd=path, check=True)
        return self._git("rev-parse", "HEAD", cwd=path, check=True).stdout.strip()

    def changed_paths(self, base: str, commit: str) -> list[tuple[str, str]]:
        """(status, path) for each path that differs between two commits; status is A, M or D (renames split)."""
        out = self._git("diff", "--name-status", "--no-renames", "-z", base, commit, check=True).stdout
        parts = out.split("\0")
        return [(parts[i][0], parts[i + 1]) for i in range(0, len(parts) - 1, 2) if parts[i]]

    def blob(self, commit: str, path: str) -> bytes:
        return self._git("cat-file", "blob", f"{commit}:{path}", binary=True, check=True).stdout

    def remove_worktree(self, path: Path, branch: str) -> None:
        """Best effort: on Windows a process that just exited can hold files open for a moment."""
        for attempt in range(5):
            with self._lock:
                if self._git("worktree", "remove", "--force", str(path)).returncode == 0 or not path.exists():
                    break
            time.sleep(0.5 * (attempt + 1))
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
        with self._lock:
            self._git("worktree", "prune")
            self._git("branch", "-D", branch)

    def ensure_remote(self, url: str, name: str = "origin") -> None:
        with self._lock:
            current = self._git("remote", "get-url", name).stdout.strip()
            if not current:
                self._git("remote", "add", name, url, check=True)
            elif current != url:
                self._git("remote", "set-url", name, url, check=True)

    def push(self, url: str, ref: str = "HEAD:main") -> None:
        """Push the workspace branch to `url`. The URL may carry a token; it is not stored as a remote."""
        with self._lock:
            r = self._git("push", url, ref)
            if r.returncode != 0:
                raise RuntimeError(f"git push failed: {r.stderr.strip()}")

    def pull(self, url: str, ref: str = "main") -> None:
        with self._lock:
            r = self._git("pull", "--ff-only", url, ref)
            if r.returncode != 0:
                raise RuntimeError(f"git pull failed: {r.stderr.strip()}")

    def restore(self, paths: list[str]) -> list[str]:
        """Restore tracked files to HEAD; returns the paths that could not be restored."""
        failed = []
        with self._lock:
            for p in paths:
                r = self._git("checkout", "--", p)
                if r.returncode != 0:
                    failed.append(p)
        return failed
