"""P3 - Design: target architecture, legacy->target mapping and ADRs for the modernization slice (critique loop)."""
from __future__ import annotations

import re
import shutil

from ..critique import CritiqueLoop
from ..engine import AgentSpec, Engine
from ..prompts import design_task
from ..util import read_yaml
from .common import P3, features_for, slice_endpoints
from .p1b import endpoint_lines

ARCH, MAPPING, ADR_DIR = "design/architecture.md", "design/mapping.yaml", "design/adr/"
ADR_SECTIONS = ("## Context", "## Decision", "## Default", "## Open questions", "## Evidence")


def env_contract(eng: Engine) -> str:
    t = eng.cfg.get("modernization.target", {}) or {}
    env = ", ".join(f"`{k}`" for k in (t.get("env") or {}))
    return (f"the kit runs `{' '.join(t.get('build', ['cargo', 'build']))}` in `{t.get('dir')}`, then starts `{' '.join(t.get('run', []))}` "
            f"from that directory with environment variables {env} set (PORT is the port to listen on, on 127.0.0.1), waits until "
            f"`{t.get('health', '/')}` answers, and sends the golden scenarios to it. The server must not need any other configuration."
            + (f" {t['contract_notes'].strip()}" if t.get("contract_notes") else ""))


def entities_of(eps: list[dict]) -> list[str]:
    return sorted({x for e in eps for x in e.get("entities_read", []) + e.get("entities_written", [])})


def validate(eng: Engine, eps: list[dict]) -> list[str]:
    errs = []
    if not (eng.ws.root / ARCH).is_file() or len((eng.ws.root / ARCH).read_text(encoding="utf-8")) < 800:
        errs.append(f"{ARCH} is missing or too short to be an architecture description")
    data = read_yaml(eng.ws.root / MAPPING, None)
    if not isinstance(data, dict):
        return errs + [f"{MAPPING} must be a YAML mapping"]
    for key in ("modules", "endpoints", "entities", "cross_cutting"):
        if not isinstance(data.get(key), list) or not data[key]:
            errs.append(f"{MAPPING}: `{key}` must be a non-empty list")
    adrs = sorted((eng.ws.root / ADR_DIR).glob("ADR-*.md")) if (eng.ws.root / ADR_DIR).exists() else []
    if len(adrs) < 3:
        errs.append(f"expected at least 3 ADRs in {ADR_DIR} (ADR-<nnn>-<slug>.md)")
    return errs


def det(eng: Engine, eps: list[dict]) -> list[dict]:
    out = []
    data = read_yaml(eng.ws.root / MAPPING, {}) or {}
    mapped = {str(e.get("entry_point")) for e in data.get("endpoints") or [] if isinstance(e, dict)}
    modules = {str(m.get("id")) for m in data.get("modules") or [] if isinstance(m, dict)}
    for e in eps:
        if e["id"] not in mapped:
            out.append({"criterion": "A1", "target": [e["id"]], "statement": f"Endpoint {e['route']} is not mapped to a target component.",
                        "evidence": [{"ref": "check:mapping-coverage", "summary": MAPPING}], "suggested_fix": "Add it under `endpoints`."})
    ents = {str(x.get("entity")) for x in data.get("entities") or [] if isinstance(x, dict)}
    for ent in entities_of(eps):
        if ent not in ents:
            out.append({"criterion": "A1", "target": [ent], "statement": f"Entity {ent} is not mapped to a table/module.",
                        "evidence": [{"ref": "check:mapping-coverage", "summary": MAPPING}], "suggested_fix": "Add it under `entities`."})
    concerns = " ".join(str(c.get("concern", "")).lower() for c in data.get("cross_cutting") or [] if isinstance(c, dict))
    for need in ("authentication", "authorization", "error", "config", "serializ"):
        if need not in concerns:
            out.append({"criterion": "A1", "target": [f"cross_cutting:{need}"], "statement": f"No cross-cutting entry covers '{need}'.",
                        "evidence": [{"ref": "check:cross-cutting", "summary": concerns[:120]}], "suggested_fix": "Add the concern and its module."})
    for x in (data.get("endpoints") or []) + (data.get("entities") or []) + (data.get("cross_cutting") or []):
        if isinstance(x, dict) and x.get("module") and str(x["module"]) not in modules:
            out.append({"criterion": "A1", "target": [str(x.get("entry_point") or x.get("entity") or x.get("concern"))],
                        "statement": f"References unknown module {x['module']}.", "evidence": [{"ref": "check:module-refs", "summary": MAPPING}],
                        "suggested_fix": "Declare the module under `modules` or fix the reference."})
    for adr in sorted((eng.ws.root / ADR_DIR).glob("ADR-*.md")) if (eng.ws.root / ADR_DIR).exists() else []:
        text = adr.read_text(encoding="utf-8")
        missing = [s for s in ADR_SECTIONS if not re.search(rf"^{re.escape(s)}\b", text, re.M | re.I)]
        if missing:
            out.append({"criterion": "A7", "target": [eng.ws.rel(adr)], "statement": f"ADR lacks sections: {', '.join(missing)}.",
                        "evidence": [{"ref": "check:adr-sections", "summary": adr.name}], "suggested_fix": "Add the missing sections."})
    return out


def run(eng: Engine) -> None:
    eps = slice_endpoints(eng)
    feats = features_for(eng, {e["id"] for e in eps})
    t = eng.cfg.get("modernization.target", {}) or {}
    if eng.state.unit(P3, "design").get("status") == "done":
        return
    eng.unit_started(P3, "design")
    previous = ((read_yaml(eng.ws.root / MAPPING, {}) or {}).get("target") or {}).get("name")
    if previous and previous != t.get("name"):  # a new target: keep the old design for reference, design afresh
        archive = eng.ws.root / "design-archive" / str(previous)
        archive.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(archive, ignore_errors=True)
        shutil.move(str(eng.ws.root / "design"), str(archive))
    v = lambda: validate(eng, eps)  # noqa: E731
    if v():
        res = eng.run_agent(AgentSpec(role="solution-architect", kind="producer", phase=P3, unit="design", outputs=[ARCH, MAPPING, ADR_DIR],
                                      required=[ARCH, MAPPING], validate=v,
                                      prompt=design_task(t.get("stack", "unspecified"), t.get("name", "target"), endpoint_lines(eps),
                                                         entities_of(eps), [f"model/features/{f['id']}.yaml" for f in feats],
                                                         ARCH, MAPPING, ADR_DIR, env_contract(eng),
                                                         has_ui=any(e["kind"] in ("ui_route", "server_action") for e in eps))))
        if not res.ok:
            raise RuntimeError("solution architect failed: " + "; ".join(res.errors)[:300])
    loop = CritiqueLoop(eng, P3, "P3-design", "design", [ARCH, MAPPING, ADR_DIR], "solution-architect", ["A1", "A2", "A3", "A5", "A7"],
                        det_check=lambda: det(eng, eps), validate_artifact=v,
                        extra_context=f"\nTarget stack: {t.get('stack')}. In-scope endpoints:\n{endpoint_lines(eps)}\nRuntime contract: {env_contract(eng)}\n")
    r = loop.run()
    eng.unit_done(P3, "design", critique=r.status, rounds=r.rounds, open_findings=len(r.open_findings),
                  summary=f"architecture, mapping and {len(list((eng.ws.root / ADR_DIR).glob('ADR-*.md')))} ADRs; critique {r.status} after {r.rounds} round(s)")
    eng.checkpoint("P3 design: target architecture, mapping, ADRs")
