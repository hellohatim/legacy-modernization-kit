"""Tasks and the WorkerDispatcher (docs/14 §7, §11.3): where a unit of work runs, and how its changes reach the workspace.

A task (an agent run today; checks follow with the test environment interface) gets a working copy, does its work there,
and only changes inside its allowed paths are kept. What happens to the rest depends on the dispatcher.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .backend import BackendError
from .gitops import WorkspaceGit
from .scope import changed, is_allowed, tree_stat
from .workspace import Workspace

PROTECTED = ("evidence/raw/", "kit.config.yaml", ".gitignore")
KNOWN_TOP = {"model", "critique", "questions", "evidence", "reports", "parity", "design", "plan", "target"}


@dataclass
class Task:
    id: str                         # the run id, e.g. RUN-0042
    phase: str
    unit: str
    allowed: list[str]              # paths the task may write: files, or directories ending with '/'
    kind: str = "agent"
    payload: dict | None = None     # serialised worker inputs (k8s-job)


@dataclass
class TaskResult:
    value: Any = None               # what the work function returned
    base: str = ""                  # workspace commit the task started from (worktree dispatcher)
    commit: str = ""                # commit holding the task's changes (worktree dispatcher)
    applied: list[str] = field(default_factory=list)    # changed paths now in the workspace
    reverted: list[str] = field(default_factory=list)   # protected paths the task changed; not kept
    unrestored: list[str] = field(default_factory=list) # protected paths that could not be put back
    dropped: list[str] = field(default_factory=list)    # other changes outside the allowed paths; not kept


class WorkerDispatcher(ABC):
    name = "dispatcher"

    @abstractmethod
    def run(self, task: Task, work: Callable[[Path], Any]) -> TaskResult:
        """Call `work(working_copy)` for the task and bring its allowed changes into the workspace."""

    def run_env(self) -> tuple[dict[str, str], list[Path]]:
        """Extra environment and writable directories for agent runs (a shared build cache)."""
        return {}, []


class InlineDispatcher(WorkerDispatcher):
    """Work directly in the workspace, as local mode always has, with a before/after scan of the tree.

    Units run in parallel and the engine writes other units' files meanwhile, so this guards only what a task must never
    touch (the read-only source snapshot and the config) and removes stray files in unknown places.
    """

    name = "inline"

    def __init__(self, ws: Workspace, git: WorkspaceGit):
        self.ws, self.git = ws, git

    def run(self, task: Task, work: Callable[[Path], Any]) -> TaskResult:
        before = tree_stat(self.ws.root)
        value = work(self.ws.root)
        modified, deleted, added = changed(before, tree_stat(self.ws.root))
        reverted = [p for p in modified + deleted if p.startswith(PROTECTED) and not is_allowed(p, task.allowed)]
        dropped = [p for p in added if not is_allowed(p, task.allowed)
                   and (p.startswith(PROTECTED) or "/" not in p or p.split("/", 1)[0] not in KNOWN_TOP)]
        unrestored = self.git.restore(reverted) if reverted else []
        for p in dropped:
            try:
                (self.ws.root / p).unlink()
            except OSError:
                pass
        applied = [p for p in modified + deleted + added if p not in reverted and p not in dropped]
        return TaskResult(value=value, applied=applied, reverted=reverted, unrestored=unrestored, dropped=dropped)


class WorktreeDispatcher(WorkerDispatcher):
    """Each task works in its own git worktree under `.lmk/worktrees/`, started from a snapshot of the workspace.

    Its changes are committed on `tasks/<id>`; only the allowed paths are copied into the workspace, so nothing outside
    them can ever land there. Git-ignored files (build output, local environment files) do not come back.
    """

    name = "local-worktree"

    def __init__(self, ws: Workspace, git: WorkspaceGit):
        if not git.enabled:
            raise BackendError("deployment.worker_dispatcher: local-worktree needs the workspace to be a git repository")
        self.ws, self.git = ws, git
        self.cache = ws.lmk / "cache"

    def run_env(self) -> tuple[dict[str, str], list[Path]]:
        cargo = self.cache / "cargo-target"
        cargo.mkdir(parents=True, exist_ok=True)
        return {"CARGO_TARGET_DIR": str(cargo)}, [self.cache]

    def run(self, task: Task, work: Callable[[Path], Any]) -> TaskResult:
        base = self.git.snapshot(f"lmk task {task.id} base ({task.phase}/{task.unit})")
        path, branch = self.ws.lmk / "worktrees" / task.id, f"tasks/{task.id}"
        self.git.add_worktree(path, branch, base)
        try:
            value = work(path)
            commit = self.git.commit_worktree(path, f"lmk task {task.id} ({task.phase}/{task.unit})")
            result = TaskResult(value=value, base=base, commit=commit)
            for status, rel in self.git.changed_paths(base, commit):
                if is_allowed(rel, task.allowed):
                    self._apply(commit, status, rel)
                    result.applied.append(rel)
                elif rel.startswith(PROTECTED):
                    result.reverted.append(rel)
                else:
                    result.dropped.append(rel)
            return result
        finally:
            self.git.remove_worktree(path, branch)

    def _apply(self, commit: str, status: str, rel: str) -> None:
        dest = self.ws.root / rel
        if status == "D":
            dest.unlink(missing_ok=True)
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.git.blob(commit, rel))


def make_dispatcher(cfg, ws: Workspace, git: WorkspaceGit) -> WorkerDispatcher:
    kind = cfg.get("deployment.worker_dispatcher", "inline")
    if kind == "inline":
        return InlineDispatcher(ws, git)
    if kind == "local-worktree":
        return WorktreeDispatcher(ws, git)
    if kind == "k8s-job":
        from .k8s import K8sJobDispatcher
        return K8sJobDispatcher(ws, git, cfg)
    if kind == "runner-queue":
        raise BackendError("deployment.worker_dispatcher: runner-queue is the SaaS runner (not used in self-hosted); use k8s-job")
    raise BackendError(f"unknown deployment.worker_dispatcher '{kind}' (inline | local-worktree | k8s-job | runner-queue)")
