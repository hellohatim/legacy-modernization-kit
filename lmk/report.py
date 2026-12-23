"""Deterministic rollups: entity files, app model, and the human-readable as-is specification."""
from __future__ import annotations

from typing import Any

from .engine import Engine
from .evidence import parse_ref
from .phases.common import P1, feature_rel, graph_path, load_entities, load_eps, load_feature, load_inventory
from .util import now_iso, read_json, read_yaml, write_yaml


def _ev(ref: str) -> str:
    p = parse_ref(ref)
    return f"{p.path}:{p.start}-{p.end}" if p else ref


def _evs(refs: list[str], n: int = 3) -> str:
    return "<br>".join(f"`{_ev(str(r))}`" for r in (refs or [])[:n]) + (f"<br>+{len(refs) - n} more" if len(refs or []) > n else "")


def _cell(text: Any) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ")


def critique_summary(eng: Engine, unit: str) -> dict:
    findings = read_yaml(eng.ws.critique / P1 / unit / "findings.yaml", []) or []
    by_status: dict[str, int] = {}
    for f in findings:
        by_status[f["status"]] = by_status.get(f["status"], 0) + 1
    return {"total": len(findings), "by_status": by_status,
            "open": [f for f in findings if f["status"] in ("open", "escalated", "disputed", "fixed")]}


def write_entities(eng: Engine, repos: list[str]) -> None:
    ents, enums = load_entities(eng.ws, repos)
    eps = load_eps(eng.ws, repos)
    inv = load_inventory(eng.ws)
    owner: dict[str, str] = {}
    for f in inv.get("features", []):
        for ep in f.get("entry_points", []):
            owner[ep] = f["id"]
    for e in ents:
        reads = sorted({owner[ep["id"]] for ep in eps if e["id"] in ep["entities_read"] and ep["id"] in owner})
        writes = sorted({owner[ep["id"]] for ep in eps if e["id"] in ep["entities_written"] and ep["id"] in owner})
        write_yaml(eng.ws.entities_dir / f"{e['name']}.yaml", {**e, "source": "prisma-parser", "confidence": 1.0,
                                                               "used_by": {"read": reads, "written": writes}})
    write_yaml(eng.ws.entities_dir / "_enums.yaml", {"enums": enums})


def build_app_model(eng: Engine, repos: list[str]) -> dict:
    ws = eng.ws
    inv = load_inventory(ws)
    eps = load_eps(ws, repos)
    ents, _ = load_entities(ws, repos)
    feats, roles, rule_n, perm_n, confs = [], set(), 0, 0, []
    for f in inv.get("features", []):
        spec = load_feature(ws, f["id"]) or {}
        st = eng.state.unit(P1, f["id"])
        cs = critique_summary(eng, f["id"])
        for a in spec.get("actors") or f.get("actors") or []:
            roles.add(str(a))
        for p in spec.get("permissions") or []:
            roles.add(str(p.get("role")))
        rule_n += len(spec.get("rules") or [])
        perm_n += len(spec.get("permissions") or [])
        if spec.get("confidence") is not None:
            confs.append(spec["confidence"])
        feats.append({"id": f["id"], "name": f["name"], "capability": f.get("capability"), "confidence": spec.get("confidence"),
                      "entry_points": len(f["entry_points"]), "rules": len(spec.get("rules") or []),
                      "permissions": len(spec.get("permissions") or []), "ambiguities": len(spec.get("ambiguities") or []),
                      "critique": st.get("critique"), "critique_rounds": st.get("rounds"), "open_findings": len(cs["open"]),
                      "spec": feature_rel(f["id"])})
    manifests = [read_json(ws.reports_dir / f"source-manifest-{r}.json", {}) for r in repos]
    profiles = {r: read_json(graph_path(ws, r) / "profile.json", {}) for r in repos}
    guards = []
    for r in repos:
        guards += read_json(graph_path(ws, r) / "guards.json", []) or []
    return {
        "engagement": eng.engagement, "generated": now_iso(), "autonomy": eng.cfg.get("engagement.autonomy"),
        "repos": [{"id": m.get("repo_id"), "commit": m.get("commit"), "branch": m.get("branch"), "mode": m.get("mode"),
                   "files": m.get("totals", {}).get("files"), "lines": m.get("totals", {}).get("lines"),
                   "uncommitted_excluded": len(m.get("dirty", [])) + len(m.get("untracked", [])) if m.get("mode") == "head" else 0}
                  for m in manifests],
        "profiles": profiles, "features": feats, "entities": [e["id"] for e in ents], "roles": sorted(roles), "guards": guards,
        "unassigned_entry_points": inv.get("unassigned", []), "shared_entry_points": inv.get("shared", []),
        "stats": {"features": len(feats), "entry_points": len(eps), "entities": len(ents), "rules": rule_n, "permissions": perm_n,
                  "mean_feature_confidence": round(sum(confs) / len(confs), 2) if confs else None,
                  "features_with_open_findings": sum(1 for f in feats if f["open_findings"])},
    }


def render_as_is_spec(eng: Engine, repos: list[str], app: dict) -> str:
    ws = eng.ws
    ents, enums = load_entities(ws, repos)
    eps = load_eps(ws, repos)
    st = app["stats"]
    L: list[str] = [f"# As-is specification - {eng.engagement}", "",
                    f"_Generated {app['generated']} by LMK (local mode). Recovered from source code; every statement below cites evidence as `path:lines` "
                    "in the pinned snapshot and was reviewed by an independent critic model. Confidence is **computed** from the independent "
                    "source types cited (code, tests, schema, docs), not self-reported._", "", "## 1. Summary", ""]
    for r in app["repos"]:
        L.append(f"- Repository **{r['id']}** - commit `{(r['commit'] or '')[:12]}` ({r['branch']}), snapshot mode `{r['mode']}`, {r['files']} files / {r['lines']:,} lines"
                 + (f"; **{r['uncommitted_excluded']} uncommitted/untracked files were not analysed**" if r["uncommitted_excluded"] else ""))
    L += [f"- {st['features']} features, {st['entry_points']} entry points, {st['entities']} entities, {st['rules']} business rules, {st['permissions']} permission statements",
          f"- Mean feature confidence: **{st['mean_feature_confidence']}**; features with unresolved critique findings: **{st['features_with_open_findings']}**", ""]
    for r, prof in app["profiles"].items():
        if prof.get("frameworks"):
            L.append(f"- Stack ({r}): {', '.join(prof['frameworks'])}")
    L += ["", "| Feature | Capability | Entry points | Rules | Confidence | Critique |", "|---|---|---:|---:|---:|---|"]
    for f in app["features"]:
        L.append(f"| [{_cell(f['name'])}](#{f['id'].lower()}) | {_cell(f['capability'])} | {f['entry_points']} | {f['rules']} | {f['confidence']} | "
                 f"{f['critique']} ({f['critique_rounds']} round(s)), {f['open_findings']} open |")
    L += ["", "## 2. Roles, authentication and authorization", "",
          f"Roles identified: {', '.join(app['roles']) or 'n/a'}.", "", "Guards defined in code:", ""]
    L += [f"- `{g['name']}` - `{g['defined_in']}`" for g in app["guards"]]
    unguarded = [e for e in eps if e["kind"] in ("http_endpoint", "server_action", "mcp_tool")
                 and not e["guards_direct"] and not e["guards_via_helpers"] and not e["guards_inherited"]]
    L += ["", "### Entry points without a recognised guard call", "",
          "Deterministic harvest: no `require*` guard, `apiRoute`/`authenticate*` wrapper or helper-reached guard was found. Some enforce access inline "
          "(session lookup listed) or are public by design - see the owning feature's rules and permissions.", "",
          "| Entry point | Kind | Session lookups |", "|---|---|---|"]
    for e in sorted(unguarded, key=lambda x: x["id"]):
        L.append(f"| `{e['id'].split(':', 1)[1]}` | {e['kind']} | {', '.join(e['session_lookups']) or '-'} |")
    L += ["", "## 3. Features", ""]
    for f in app["features"]:
        spec = load_feature(ws, f["id"]) or {}
        L += [f'<a id="{f["id"].lower()}"></a>', f"### {f['id']} - {spec.get('name', f['name'])}", "", spec.get("description", ""), "",
              f"Actors: {', '.join(spec.get('actors') or []) or 'n/a'} | Confidence: **{spec.get('confidence')}** "
              f"| Entry points: {f['entry_points']} | Critique: {f['critique']} after {f['critique_rounds']} round(s)", ""]
        if spec.get("user_stories"):
            L += ["**User stories**", ""] + [f"- As {u.get('as')}, I want {u.get('i_want')} so that {u.get('so_that')}." for u in spec["user_stories"]] + [""]
        if spec.get("rules"):
            L += ["**Business rules**", "", "| ID | Kind | Statement | Conf. | Evidence |", "|---|---|---|---:|---|"]
            for r in spec["rules"]:
                L.append(f"| {r.get('id')} | {r.get('kind')} | {_cell(r.get('statement'))} | {r.get('confidence')} | {_evs(r.get('evidence') or [])} |")
            L.append("")
        if spec.get("permissions"):
            L += ["**Permissions**", "", "| Role | Operation | Allowed | Scope | Evidence |", "|---|---|---|---|---|"]
            for p in spec["permissions"]:
                L.append(f"| {_cell(p.get('role'))} | {_cell(p.get('operation'))} | {'yes' if p.get('allowed') else 'no'} | {_cell(p.get('scope'))} | {_evs(p.get('evidence') or [], 2)} |")
            L.append("")
        if spec.get("data_effects"):
            L += ["**Data effects**", "", "| Entity | Effect | Trigger | Fields | Evidence |", "|---|---|---|---|---|"]
            for d in spec["data_effects"]:
                L.append(f"| {d.get('entity')} | {d.get('effect')} | {_cell(d.get('trigger'))} | {_cell(', '.join(d.get('fields') or []))} | {_evs(d.get('evidence') or [], 2)} |")
            L.append("")
        if spec.get("acceptance"):
            L += ["**Acceptance scenarios**", ""] + [f"- **{a.get('id')}** Given {a.get('given')}; when {a.get('when')}; then {a.get('then')}." for a in spec["acceptance"]] + [""]
        if spec.get("integrations"):
            L += [f"**Integrations:** {', '.join(spec['integrations'])}", ""]
        if spec.get("ambiguities"):
            L += ["**Open ambiguities (become questions in P4)**", ""] + [f"- **{a.get('id')}** ({a.get('category')}): {a.get('statement')}" for a in spec["ambiguities"]] + [""]
        cs = critique_summary(eng, f["id"])
        if cs["open"]:
            L += ["**Unresolved critique findings**", ""] + [f"- {x['id']} [{x['severity']}, {x['status']}] {x['criterion']}: {x['statement']}" for x in cs["open"]] + [""]
    L += ["## 4. Data model", ""]
    for e in ents:
        y = read_yaml(ws.entities_dir / f"{e['name']}.yaml", {}) or {}
        used = y.get("used_by", {})
        L += [f"### {e['name']} (`{e['table']}`)", "", f"Evidence: `{_ev(e['evidence'])}` | written by: {', '.join(used.get('written', [])) or '-'} | read by: {', '.join(used.get('read', [])) or '-'}", "",
              "| Field | Type | Attributes |", "|---|---|---|"]
        L += [f"| {f['name']} | {f['type']}{'[]' if f['list'] else ''}{'?' if f['optional'] else ''} | {_cell(f['attributes'])} |" for f in e["fields"]]
        if e["relations"]:
            L += ["", "Relations: " + ", ".join(f"{r['field']} → {r['target'].removeprefix('ENT-')}{'[]' if r['list'] else ''}" for r in e["relations"])]
        L.append("")
    if enums:
        L += ["### Enumerations", ""] + [f"- **{e['name']}**: {', '.join(e['values'])}" for e in enums] + [""]
    L += ["## 5. Configuration surface (environment variable names only)", ""]
    for r in repos:
        env = (read_json(graph_path(ws, r) / "profile.json", {}) or {}).get("env_vars", {})
        L += [f"- `{k}` - {', '.join(v[:3])}" for k, v in env.items()]
    L += ["", "## 6. Coverage and gaps", "",
          f"- Unassigned entry points: {len(app['unassigned_entry_points'])}"]
    L += [f"  - `{u['entry_point'].split(':', 1)[-1]}` - {u['reason']}" for u in app["unassigned_entry_points"]]
    L += ["- Not covered in this local run: UI crawl / runtime principals (D8), cross-repo calls (D5), usage analytics, tickets and documentation inputs.", ""]
    return "\n".join(L)
