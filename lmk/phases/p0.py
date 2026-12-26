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
    _observability(eng)
    eng.checkpoint("P0 intake: source snapshot")


def _observability(eng: Engine) -> None:
    """Pull configured observability sources (Datadog today) into evidence/raw so P1 can attach them to the graph."""
    items = eng.cfg.get("sources.observability", []) or []
    for item in items:
        if not isinstance(item, dict) or item.get("kind") != "datadog":
            continue
        unit = "datadog"
        if eng.state.unit(P0, unit).get("status") == "done":
            continue
        eng.unit_started(P0, unit)
        from pathlib import Path
        from ..connectors.datadog import harvest_datadog
        dest = eng.ws.evidence / "raw" / "datadog"
        item = dict(item)
        fx = item.get("fixture")
        if fx and not Path(str(fx)).is_absolute():
            cand = eng.ws.root / str(fx)
            item["fixture"] = str(cand if cand.exists() else Path(str(fx)))
        try:
            info = harvest_datadog(item, dest)
        except Exception as exc:
            eng.unit_done(P0, unit, summary=f"Datadog harvest skipped: {exc}")
            continue
        write_json(eng.ws.reports_dir / "datadog-harvest.json", info)
        eng.unit_done(P0, unit, summary=f"Datadog: {info['services']} services, {info['monitors']} monitors, {info['traces']} traces",
                      **{k: info[k] for k in ("services", "monitors", "traces")})
