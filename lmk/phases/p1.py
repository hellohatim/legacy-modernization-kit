"""P1 - Discovery: deterministic harvest -> feature inventory (+critique) -> per-feature as-is specs (+critique) -> rollup."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..critique import CritiqueLoop
from ..engine import AgentSpec, Engine
from ..evidence import parse_ref
from ..harvest.graph import build_graph
from ..prompts import cartographer_task, synthesizer_task
from ..schemas import validate
from ..util import atomic_write_text, read_json, read_yaml, write_yaml
from .common import (INVENTORY, P1, answered_questions, computed_confidence, feature_rel, graph_path, load_entities, load_eps,
                     load_feature, load_inventory, repo_ids, short)

KIND_ORDER = ["ui_route", "http_endpoint", "server_action", "mcp_tool", "middleware", "metadata_route"]
DIGEST = "evidence/reports/entry-point-digest.md"


class PhaseFailed(RuntimeError):
    pass


def unit_status(eng: Engine, unit: str) -> str:
    return eng.state.unit(P1, unit).get("status", "pending")


def can_resume(eng: Engine, phase: str, unit: str, out_rel: str, validate_fn) -> bool:
    """A unit that was interrupted (killed, crashed, rebooted) keeps its valid artifact and continues at the critique loop."""
    st = eng.state.unit(phase, unit).get("status")
    return st in ("running", "interrupted") and (eng.ws.root / out_rel).is_file() and not validate_fn()


# ============================================================================================ digest and packs
def _locator(ep: dict) -> str:
    return ep.get("route") and f"{ep.get('method', '')} {ep['route']}".strip() or ep.get("function") or ep.get("tool") or ep["file"]


def _ep_block(ep: dict, full: bool = False) -> list[str]:
    inh = "; ".join(f"{g['from']}: {', '.join(g['guards'])}" for g in ep["guards_inherited"]) or "none"
    via = "; ".join(f"{g} via {', '.join(f)}" for g, f in ep["guards_via_helpers"].items()) or "none"
    lines = [f"### {ep['id']}  ({ep['kind']})",
             f"- locator: {_locator(ep)}",
             f"- file: {ep['file']}:{ep['start']}-{ep['end']}",
             f"- guards: direct [{', '.join(ep['guards_direct'])}]; inherited from layouts: {inh}; via same-file helpers: {via}; session lookups [{', '.join(ep['session_lookups'])}]",
             f"- data touched (call slice): reads [{', '.join(ep['slice_models']['read'])}]; writes [{', '.join(ep['slice_models']['write'])}]"
             + ("; raw SQL used" if ep.get("raw_sql") else ""),
             f"- directly in this entry point: reads [{', '.join(ep['models_direct']['read'])}]; writes [{', '.join(ep['models_direct']['write'])}]"]
    if ep.get("actions_reachable"):
        lines.append(f"- invokes server actions: {', '.join(ep['actions_reachable'])}")
    lines.append(f"- tests importing this file: {len(ep['tests'])}" + (f" ({', '.join(ep['tests'][:4])})" if ep["tests"] else ""))
    if full:
        lines.append(f"- call slice files: {', '.join(ep['slice_files'][:25])}")
    return lines


def write_digest(eng: Engine, repos: list[str]) -> None:
    eps = load_eps(eng.ws, repos)
    out = ["# Entry point digest", "",
           "Deterministic harvest (parser-derived, no model involved). Guards: `direct` = called inside the entry point; `inherited` = in a "
           "parent layout; `via helpers` = reached through same-file helper functions; `session lookups` = identity is read but a guard "
           "may be implemented inline - read the code.", ""]
    for kind in KIND_ORDER:
        group = [e for e in eps if e["kind"] == kind]
        if not group:
            continue
        out += [f"## {kind} ({len(group)})", ""]
        for ep in sorted(group, key=lambda e: e["id"]):
            out += _ep_block(ep) + [""]
    atomic_write_text(eng.ws.root / DIGEST, "\n".join(out))


def write_pack(eng: Engine, feat: dict, repos: list[str]) -> str:
    ws = eng.ws
    eps = {e["id"]: e for e in load_eps(ws, repos)}
    entities, enums = load_entities(ws, repos)
    ent_by_id = {e["id"]: e for e in entities}
    enum_by_id = {e["id"]: e for e in enums}
    feat_eps = [eps[i] for i in feat["entry_points"] if i in eps]
    ent_ids = list(dict.fromkeys([*feat.get("entities", []), *[x for e in feat_eps for x in e["entities_read"] + e["entities_written"]]]))
    out = [f"# Evidence pack - {feat['id']}: {feat['name']}", "", feat["description"], "",
           f"Actors (from inventory): {', '.join(feat.get('actors', [])) or 'n/a'}", "", "## Entry points", ""]
    for ep in feat_eps:
        out += _ep_block(ep, full=True) + [""]
    out += ["## Entities involved", ""]
    used_enums: list[str] = []
    for eid in ent_ids:
        e = ent_by_id.get(eid)
        if not e:
            continue
        used_enums += e["enums"]
        out.append(f"### {eid} (table {e['table']}) - evidence `{e['evidence']}`")
        out.append("fields: " + "; ".join(f"{f['name']}: {f['type']}{'[]' if f['list'] else ''}{'?' if f['optional'] else ''}"
                                          + (f" {f['attributes']}" if f["attributes"] else "") for f in e["fields"]))
        if e["relations"]:
            out.append("relations: " + "; ".join(f"{r['field']} -> {r['target']}{'[]' if r['list'] else ''}" for r in e["relations"]))
        out.append("")
    for en in dict.fromkeys(used_enums):
        e = enum_by_id.get(en)
        if e:
            out.append(f"- enum {e['name']}: {', '.join(e['values'])} - evidence `{e['evidence']}`")
    guards = []
    for r in repos:
        guards += read_json(graph_path(ws, r) / "guards.json", []) or []
    out += ["", "## Guard catalogue (where each guard is defined)", ""]
    out += [f"- `{g['name']}` - {g['defined_in']}" for g in guards]
    role_values = [v for en in enums if en["name"].lower() in ("role", "roles") for v in en["values"]]
    out += ["", "## Role vocabulary hints", "",
            "Roles known from the schema enum: " + (", ".join(role_values) or "n/a") + ". Guard names imply further roles (for example "
            "`requireSuperAdmin`, `requireTenant`, `requireBuilding`). Use consistent business role names across all rules and permissions.", ""]
    rel = f"evidence/packs/{feat['id']}.md"
    atomic_write_text(ws.root / rel, "\n".join(out))
    return rel


# ============================================================================================ step 1: harvest
def step_harvest(eng: Engine, repos: list[str]) -> None:
    if unit_status(eng, "harvest") == "done":
        return
    eng.unit_started(P1, "harvest")
    summaries = [build_graph(r, eng.ws.source_dir(r), graph_path(eng.ws, r)) for r in repos]
    from ..graphstore import attach_datadog
    from ..csm import seed_inventory
    obs = attach_datadog(eng.ws)
    seed_inventory(eng.ws, repos)
    write_digest(eng, repos)
    n = sum(s["entry_points"] for s in summaries)
    extra = f"; Datadog graph attached ({obs.get('traces', 0)} traces)" if obs.get("attached") else ""
    eng.unit_done(P1, "harvest", summary=f"{n} entry points, {sum(s['entities'] for s in summaries)} entities harvested deterministically{extra}",
                  entry_points=n)
    eng.checkpoint("P1 harvest: entry points, entities, guards, import graph")


# ============================================================================================ step 2: inventory
def validate_inventory(eng: Engine, repos: list[str]) -> list[str]:
    data = read_yaml(eng.ws.root / INVENTORY, None)
    if not isinstance(data, dict):
        return [f"{INVENTORY} is not a YAML mapping"]
    errs = validate(data, "feature-inventory.schema.json")[:10]
    known = {e["id"] for e in load_eps(eng.ws, repos)}
    for f in data.get("features", []) if isinstance(data.get("features"), list) else []:
        for ep in f.get("entry_points", []) if isinstance(f, dict) else []:
            if ep not in known:
                errs.append(f"{f.get('id')}: unknown entry point id {ep}")
    ids = [f.get("id") for f in data.get("features", []) if isinstance(f, dict)]
    if len(ids) != len(set(ids)):
        errs.append("duplicate feature ids")
    return errs[:15]


def inventory_findings(eng: Engine, repos: list[str]) -> list[dict]:
    inv = load_inventory(eng.ws)
    eps = load_eps(eng.ws, repos)
    ids = {e["id"] for e in eps}
    count: dict[str, list[str]] = {}
    for f in inv.get("features", []):
        for ep in f.get("entry_points", []):
            count.setdefault(ep, []).append(f["id"])
    shared = {s["entry_point"] for s in inv.get("shared", [])}
    unassigned = {u["entry_point"] for u in inv.get("unassigned", [])}
    findings: list[dict] = []
    missing = sorted(ids - set(count) - unassigned)
    coverage = 1 - len(missing) / max(1, len(ids))
    need = float(eng.cfg.get("discovery.entry_point_coverage", 0.95))
    if missing:
        findings.append({"criterion": "D4", "target": ["coverage"], "severity": "major" if coverage < need else "minor",
                         "statement": f"{len(missing)} entry point(s) belong to no feature and are not listed under `unassigned` "
                                      f"(coverage {coverage:.0%}, required {need:.0%}). Missing: " + ", ".join(missing[:30]),
                         "evidence": [{"ref": "check:entry-point-coverage", "summary": f"{len(missing)} of {len(ids)} entry points unassigned"}],
                         "suggested_fix": "Assign each to a feature or list it under `unassigned` with a reason."})
    for ep, feats in count.items():
        if len(feats) > 1 and ep not in shared:
            findings.append({"criterion": "D4", "target": [ep],
                             "statement": f"Entry point is listed in several features ({', '.join(feats)}) but not declared under `shared`.",
                             "evidence": [{"ref": "check:exactly-once", "summary": ", ".join(feats)}],
                             "suggested_fix": "Keep it in one owning feature and declare the others under `shared.also_in`, or remove duplicates."})
    limit = int(eng.cfg.get("discovery.max_entry_points_per_feature", 15))
    for f in inv.get("features", []):
        if len(f.get("entry_points", [])) > limit:
            findings.append({"criterion": "D4", "target": [f["id"]], "statement": f"{f['id']} has {len(f['entry_points'])} entry points (limit {limit}).",
                             "evidence": [{"ref": "check:feature-size", "summary": f"{len(f['entry_points'])} > {limit}"}],
                             "suggested_fix": "Split the feature along business lines."})
    return findings


def step_inventory(eng: Engine, repos: list[str]) -> None:
    if unit_status(eng, "inventory") == "done":
        return
    unit = "inventory"
    validate_fn = lambda: validate_inventory(eng, repos)  # noqa: E731
    resume = can_resume(eng, P1, unit, INVENTORY, validate_fn)
    eng.unit_started(P1, unit)
    if resume:
        eng.ledger.emit("decision", phase=P1, unit=unit, summary="resuming: valid inventory artifact kept, continuing at critique")
    else:
        res = eng.run_agent(AgentSpec(
            role="feature-cartographer", kind="producer", phase=P1, unit=unit, outputs=[INVENTORY], validate=validate_fn,
            prompt=cartographer_task(repos, DIGEST, int(eng.cfg.get("discovery.max_entry_points_per_feature", 15)),
                                     float(eng.cfg.get("discovery.entry_point_coverage", 0.95)))))
        if not res.ok:
            eng.state.set_unit(P1, unit, "failed", error="; ".join(res.errors)[:300])
            raise PhaseFailed(f"feature inventory could not be produced: {'; '.join(res.errors)[:200]}")
    loop = CritiqueLoop(eng, P1, "P1-discovery", unit, [INVENTORY], "feature-cartographer", ["D4", "D9", "D11"],
                        det_check=lambda: inventory_findings(eng, repos), validate_artifact=validate_fn,
                        extra_context=f"\nContext: the full entry-point digest is `{DIGEST}`; the inventory must cover every entry point in it.\n")
    r = loop.run()
    n = len(load_inventory(eng.ws).get("features", []))
    eng.unit_done(P1, unit, critique=r.status, rounds=r.rounds, open_findings=len(r.open_findings), features=n,
                  summary=f"{n} features; critique {r.status} after {r.rounds} round(s)")
    eng.checkpoint("P1 feature inventory")


# ============================================================================================ step 3: features
def validate_feature(eng: Engine, feat: dict, repos: list[str]) -> list[str]:
    spec = read_yaml(eng.ws.root / feature_rel(feat["id"]), None)
    if not isinstance(spec, dict):
        return [f"{feature_rel(feat['id'])} is not a YAML mapping"]
    errs = validate(spec, "spec-model.schema.json")[:10]
    if spec.get("id") != feat["id"]:
        errs.append(f"`id` must be {feat['id']}")
    want, got = set(feat["entry_points"]), set(spec.get("entry_points") or [])
    if want != got:
        errs.append(f"`entry_points` must equal the pack's list exactly (missing: {sorted(want - got)[:5]}, extra: {sorted(got - want)[:5]})")
    known_ent = {e["id"] for e in load_entities(eng.ws, repos)[0]}
    for d in spec.get("data_effects") or []:
        if isinstance(d, dict) and d.get("entity") not in known_ent:
            errs.append(f"data_effects entity {d.get('entity')} is not a known ENT-* id")
    for key in ("rules", "ambiguities"):
        ids = [x.get("id") for x in spec.get(key) or [] if isinstance(x, dict)]
        if len(ids) != len(set(ids)):
            errs.append(f"duplicate ids in {key}")
    if not spec.get("rules"):
        errs.append("`rules` must not be empty")
    return errs[:15]


def normalize_feature(eng: Engine, feat_id: str) -> dict | None:
    path = eng.ws.root / feature_rel(feat_id)
    spec = read_yaml(path, None)
    if not isinstance(spec, dict):
        return None
    confs = []
    for r in spec.get("rules") or []:
        if "confidence_stated" not in r and "confidence" in r:
            r["confidence_stated"] = r["confidence"]
        r["confidence"] = computed_confidence(eng, [str(x) for x in r.get("evidence") or []])
        confs.append(r["confidence"])
    if "confidence_stated" not in spec and "confidence" in spec:
        spec["confidence_stated"] = spec["confidence"]
    spec["confidence"] = round(sum(confs) / len(confs), 2) if confs else 0.0
    write_yaml(path, spec)
    return spec


def _elements(spec: dict):
    for r in spec.get("rules") or []:
        yield str(r.get("id")), r.get("evidence") or []
    for i, p in enumerate(spec.get("permissions") or []):
        yield f"permissions[{i}]", p.get("evidence") or []
    for i, d in enumerate(spec.get("data_effects") or []):
        yield f"data_effects[{i}]", d.get("evidence") or []
    for a in spec.get("ambiguities") or []:
        yield str(a.get("id")), a.get("evidence") or []


def feature_findings(eng: Engine, feat: dict, repos: list[str]) -> list[dict]:
    spec = normalize_feature(eng, feat["id"])
    if spec is None:
        return []
    answered = {q["id"] for q in answered_questions(eng.ws)}
    findings: list[dict] = []
    ref_paths: set[str] = set()
    for el_id, refs in _elements(spec):
        bad = []
        for ref in refs:
            ref = str(ref)
            if ref.startswith("Q-"):
                if ref not in answered:
                    bad.append((ref, "question is not answered"))
                continue
            p = parse_ref(ref)
            if p:
                ref_paths.add(p.path)
            reason = eng.resolver.check(ref)
            if reason:
                bad.append((ref, reason))
        if bad:
            findings.append({"criterion": "D1", "target": [el_id],
                             "statement": f"{len(bad)} evidence reference(s) of {el_id} do not resolve against the source snapshot.",
                             "evidence": [{"ref": r, "summary": why} for r, why in bad[:6]],
                             "suggested_fix": "Look up the real file and line numbers and cite the exact lines (max 80) that prove the statement."})
    eps = {e["id"]: e for e in load_eps(eng.ws, repos)}
    for ep_id in feat["entry_points"]:
        ep = eps.get(ep_id)
        if not ep or ep["kind"] == "metadata_route":
            continue
        needed = {ep["file"]}
        if ep["kind"] == "ui_route":
            needed |= {eps[a]["file"] for a in ep.get("actions_reachable", []) if a in eps}
        if not (needed & ref_paths):
            findings.append({"criterion": "D10", "target": [ep_id],
                             "statement": f"Entry point {ep_id} ({ep['file']}) is not represented by any rule, permission or data effect that cites its code.",
                             "evidence": [{"ref": "check:entry-point-coverage", "summary": f"no evidence path in {sorted(needed)}"}],
                             "suggested_fix": "Add the rules/permissions/data effects this entry point implements (guard, validation, persistence, side effects)."})
    return findings


def process_feature(eng: Engine, feat: dict, repos: list[str]) -> None:
    fid = feat["id"]
    validate_fn = lambda: validate_feature(eng, feat, repos)  # noqa: E731
    resume = can_resume(eng, P1, fid, feature_rel(fid), validate_fn)
    eng.unit_started(P1, fid)
    answered = [q for q in answered_questions(eng.ws) if fid in (q.get("blast_radius") or {}).get("features", [])]
    ans_text = ""
    if answered:
        ans_text = ("\n### SME answers already given for this feature (authoritative; cite as evidence using the id, e.g. `Q-3`)\n"
                    + "\n".join(f"- {q['id']}: {q['question']} -> chosen option {q['answer'].get('option')}"
                                + (f" ({q['answer'].get('comment')})" if q["answer"].get("comment") else "") for q in answered) + "\n")
    pack = write_pack(eng, feat, repos)
    out = feature_rel(fid)
    if resume:
        eng.ledger.emit("decision", phase=P1, unit=fid, summary="resuming: valid spec kept, continuing at critique")
    else:
        res = eng.run_agent(AgentSpec(role="spec-synthesizer", kind="producer", phase=P1, unit=fid, outputs=[out], validate=validate_fn,
                                      prompt=synthesizer_task(fid, pack, repos, ans_text)))
        if not res.ok:
            eng.state.set_unit(P1, fid, "failed", error="; ".join(res.errors)[:300])
            return
    normalize_feature(eng, fid)
    loop = CritiqueLoop(eng, P1, "P1-discovery", fid, [out], "spec-synthesizer", ["D1", "D2", "D3", "D6", "D9", "D10"],
                        det_check=lambda: feature_findings(eng, feat, repos), validate_artifact=validate_fn,
                        extra_context=f"\nThe evidence pack the producer worked from is `{pack}`.\n")
    r = loop.run()
    spec = normalize_feature(eng, fid) or {}
    eng.unit_done(P1, fid, critique=r.status, rounds=r.rounds, open_findings=len(r.open_findings), confidence=spec.get("confidence"),
                  rules=len(spec.get("rules") or []), ambiguities=len(spec.get("ambiguities") or []),
                  summary=f"{len(spec.get('rules') or [])} rules, confidence {spec.get('confidence')}, critique {r.status} ({r.rounds} round(s))")
    eng.checkpoint(f"P1 {fid}: as-is spec")


def step_features(eng: Engine, repos: list[str]) -> None:
    inv = load_inventory(eng.ws)
    todo = [f for f in inv.get("features", []) if unit_status(eng, f["id"]) != "done"]
    if not todo:
        return
    results = eng.parallel(todo, lambda f: process_feature(eng, f, repos))
    failed = [f["id"] for f in inv["features"] if unit_status(eng, f["id"]) == "failed"]
    errors = [f"{item['id']}: {exc}" for item, _, exc in results if exc]
    for item, _, exc in results:
        if exc:
            eng.state.set_unit(P1, item["id"], "failed", error=str(exc)[:300])
    if failed or errors:
        raise PhaseFailed("feature(s) failed: " + ", ".join(sorted(set(failed + [e.split(':')[0] for e in errors]))))


# ============================================================================================ step 4: rollup
def step_rollup(eng: Engine, repos: list[str]) -> None:
    from ..report import build_app_model, render_as_is_spec, write_entities

    eng.unit_started(P1, "rollup")
    write_entities(eng, repos)
    app = build_app_model(eng, repos)
    write_yaml(eng.ws.model / "app.yaml", app)
    atomic_write_text(eng.ws.root / "reports" / "as-is-spec.md", render_as_is_spec(eng, repos, app))
    eng.unit_done(P1, "rollup", summary=f"app model and as-is spec written ({app['stats']['features']} features, {app['stats']['rules']} rules)")
    eng.checkpoint("P1 rollup: app model, entities, as-is spec report")


def run(eng: Engine) -> None:
    repos = repo_ids(eng)
    step_harvest(eng, repos)
    step_inventory(eng, repos)
    step_features(eng, repos)
    step_rollup(eng, repos)
