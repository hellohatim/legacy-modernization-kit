"""P0 - Intake: pinned, filtered, redacted read-only snapshot of every repository (deterministic, no model calls)."""
from __future__ import annotations

from ..engine import Engine
from ..harvest.source import estate_sizing_markdown, snapshot_repo
from ..util import atomic_write_text, write_json
from .common import P0


def run(eng: Engine) -> None:
    ws, cfg = eng.ws, eng.cfg
    repos = cfg.repos
    if not repos:
        raise RuntimeError("no repositories configured: add them under sources.repos in kit.config.yaml")
    provider_names = {cfg.get("agent_runtime.provider"), cfg.get("agent_runtime.critic_provider")}
    if cfg.get("sources.llm_data_policy.code", "allowed") != "allowed" and provider_names != {"manual"}:
        raise RuntimeError("sources.llm_data_policy.code is not 'allowed' but model-backed runtimes are configured; "
                           "set the runtimes to 'manual' or change the data policy")
    manifests = []
    for repo in repos:
        unit = repo["id"]
        eng.unit_started(P0, unit)
        mode = cfg.get("discovery.snapshot", "head")
        m = snapshot_repo(repo, ws.source_dir(unit), mode, list(cfg.get("scope.exclude_paths", []) or []))
        write_json(ws.reports_dir / f"source-manifest-{unit}.json", m)
        manifests.append(m)
        t = m["totals"]
        eng.unit_done(P0, unit, summary=f"{t['files']} files / {t['lines']:,} lines snapshotted, {t['excluded']} excluded, {t['redactions']} redactions",
                      commit=m.get("commit"), mode=m["mode"], files=t["files"], lines=t["lines"])
    atomic_write_text(ws.reports_dir / "estate-sizing.md", estate_sizing_markdown(manifests))
    eng.checkpoint("P0 intake: source snapshot")
