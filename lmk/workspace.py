"""Engagement workspace layout (docs/01 §6) and discovery of an existing workspace."""
from __future__ import annotations

import os
from pathlib import Path


class WorkspaceError(RuntimeError):
    pass


class Workspace:
    def __init__(self, root: Path | str):
        self.root = Path(root).resolve()

    # ----- well-known locations -------------------------------------------------
    @property
    def config_file(self) -> Path:
        return self.root / "kit.config.yaml"

    @property
    def lmk(self) -> Path:
        return self.root / ".lmk"

    @property
    def state_file(self) -> Path:
        return self.lmk / "state" / "state.json"

    @property
    def ledger_file(self) -> Path:
        return self.lmk / "ledger.jsonl"

    @property
    def runs_dir(self) -> Path:
        return self.lmk / "runs"

    @property
    def pid_file(self) -> Path:
        return self.lmk / "run.pid"

    @property
    def run_log(self) -> Path:
        return self.lmk / "run.log"

    @property
    def evidence(self) -> Path:
        return self.root / "evidence"

    @property
    def source_root(self) -> Path:
        return self.evidence / "raw" / "source"

    @property
    def graph_dir(self) -> Path:
        return self.evidence / "graph"

    @property
    def reports_dir(self) -> Path:
        return self.evidence / "reports"

    @property
    def model(self) -> Path:
        return self.root / "model"

    @property
    def features_dir(self) -> Path:
        return self.model / "features"

    @property
    def entities_dir(self) -> Path:
        return self.model / "entities"

    @property
    def questions(self) -> Path:
        return self.root / "questions"

    @property
    def critique(self) -> Path:
        return self.root / "critique"

    # ----- helpers --------------------------------------------------------------
    def rel(self, path: Path | str) -> str:
        p = Path(path)
        try:
            return p.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return p.as_posix()

    def ensure_layout(self) -> None:
        for d in (
            self.lmk / "state", self.runs_dir, self.source_root, self.graph_dir, self.reports_dir,
            self.features_dir, self.entities_dir, self.questions / "open", self.questions / "inbox",
            self.questions / "packs", self.questions / "answers", self.critique,
        ):
            d.mkdir(parents=True, exist_ok=True)

    def source_dir(self, repo_id: str) -> Path:
        return self.source_root / repo_id

    @staticmethod
    def find(start: Path | str | None = None) -> "Workspace":
        env = os.environ.get("LMK_WORKSPACE")
        if env:
            ws = Workspace(env)
            if ws.config_file.exists():
                return ws
            raise WorkspaceError(f"LMK_WORKSPACE={env} has no kit.config.yaml")
        cur = Path(start or Path.cwd()).resolve()
        for d in [cur, *cur.parents]:
            if (d / "kit.config.yaml").exists() and (d / ".lmk").exists():
                return Workspace(d)
        raise WorkspaceError(
            "No LMK workspace found. Run inside one, pass --workspace, set LMK_WORKSPACE, or create one with `lmk init`."
        )
