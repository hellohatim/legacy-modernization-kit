"""P2 - Characterization: golden scenarios per endpoint group, recorded against the running legacy app (critique loop)."""
from __future__ import annotations

import datetime as dt

from ..critique import CritiqueLoop
from ..engine import AgentSpec, Engine
from ..env import ParityLab, make_lab
from ..parity import (ORACLE_DIR, call, compare, load_scenarios, load_tokens, masked_sensitive, normalize, scenario_file,
                      validate_scenarios)
from ..prompts import characterization_task, scenario_amendment_task
from ..util import now_iso, read_json, read_yaml, write_json, write_yaml
from .common import P2, features_for, scenario_endpoints, slice_groups
from .p1b import endpoint_lines, load_dataset


def all_rule_ids(eng: Engine) -> set[str]:
    return {r["id"] for p in eng.ws.features_dir.glob("FEAT-*.yaml") for r in (read_yaml(p, {}) or {}).get("rules", []) if isinstance(r, dict) and "id" in r}


def oracle_file(group: str) -> str:
    return f"{ORACLE_DIR}/{group}.json"


def ensure_legacy(eng: Engine, env: ParityLab) -> None:
    env.db.up()
    legacy = env.legacy()
    if not legacy.healthy() or env.db.psql("select 1", env.db.db).returncode != 0:
        problems = load_dataset(eng, env)
        if problems:
            raise RuntimeError("could not bring up the legacy environment: " + "; ".join(problems))


def record_oracle(eng: Engine, env: ParityLab, group: str, runs: int = 3) -> tuple[dict, list[dict]]:
    """Replay the group's scenarios `runs` times against legacy. Returns (oracle, deterministic findings)."""
    scs = load_scenarios(eng.ws.root, group)
    tokens = load_tokens(eng.ws.root)
    base = env.legacy().base_url
    results = [{sc["id"]: normalize(call(base, sc, tokens), sc.get("ignore") or []) for sc in scs} for _ in range(runs)]
    findings: list[dict] = []
    for sc in scs:
        first = results[0][sc["id"]]
        unstable = [d for r in results[1:] for d in compare({"compare": "exact"}, first, r[sc["id"]])]
        if unstable:
            findings.append({"criterion": "C7", "target": [sc["id"]], "statement": f"Not deterministic across {runs} runs: {unstable[0]}",
                             "evidence": [{"ref": "check:replay-3x", "summary": "; ".join(unstable[:3])}],
                             "suggested_fix": "Mask the legitimately varying value with `ignore`, or choose fixture data that is stable."})
        if first["status"] in (0, 500) or first["status"] >= 502:
            findings.append({"criterion": "C7", "target": [sc["id"]], "statement": f"Legacy returned {first['status']} - the scenario hits a server/transport error.",
                             "evidence": [{"ref": "check:replay", "summary": str(first.get("body"))[:200]}],
                             "suggested_fix": "Check the request and the fixture data; scenarios must exercise defined behaviour."})
        elif first["status"] != sc.get("expect", {}).get("status"):
            findings.append({"criterion": "C7", "target": [sc["id"]],
                             "statement": f"Expected status {sc.get('expect', {}).get('status')} but legacy returned {first['status']}: {str(first.get('body'))[:160]}",
                             "evidence": [{"ref": "check:replay", "summary": f"status {first['status']}"}],
                             "suggested_fix": "Re-read the code path: either the scenario's request or its expectation is wrong."})
        hidden = masked_sensitive(sc)
        if hidden:
            findings.append({"criterion": "C2", "target": [sc["id"]], "statement": f"`ignore` masks business-significant fields: {hidden}",
                             "evidence": [{"ref": "check:normalizer-audit", "summary": ", ".join(hidden)}],
                             "suggested_fix": "Remove these paths from `ignore`; the dataset is fixed so they are deterministic."})
    oracle = {"group": group, "recorded_at": now_iso(), "recorded_on": dt.date.today().isoformat(), "system": "legacy",
              "base_url": base, "responses": results[0]}
    return oracle, findings


def coverage_findings(eps: list[dict], scs: list[dict]) -> list[dict]:
    from ..parity import endpoint_for
    out = []
    for e in eps:
        mine = [s for s in scs if (endpoint_for([e], s) is not None)]
        ok = [s for s in mine if 200 <= int(s.get("expect", {}).get("status", 0)) < 300]
        bad = [s for s in mine if int(s.get("expect", {}).get("status", 0)) >= 400]
        if not ok or not bad:
            missing = " and ".join(x for x, cond in (("a success scenario", not ok), ("a failure scenario", not bad)) if cond)
            out.append({"criterion": "C1", "target": [e["id"]], "statement": f"{e.get('method', 'GET')} {e['route']} lacks {missing}.",
                        "evidence": [{"ref": "check:endpoint-coverage", "summary": f"{len(mine)} scenario(s) for this endpoint"}],
                        "suggested_fix": "Add scenarios for the missing outcomes."})
    return out


def run_group(eng: Engine, env: ParityLab, group: str, eps: list[dict]) -> None:
    if eng.state.unit(P2, group).get("status") == "done":
        return
    eps = scenario_endpoints(eng, eps)
    if not eps:
        eng.unit_done(P2, group, scenarios=0, summary="no API endpoints for the scenario runner; covered by end-to-end flows (P2e)")
        return
    eng.unit_started(P2, group)
    feats = features_for(eng, {e["id"] for e in eps})
    rule_ids = all_rule_ids(eng)  # cross-cutting rules (auth, tokens) live in other features than the endpoint's owner
    tokens = load_tokens(eng.ws.root)
    out = scenario_file(group)
    validate = lambda: validate_scenarios(eng.ws.root, group, eps, tokens, rule_ids)  # noqa: E731
    if not (eng.ws.root / out).exists() or validate():
        res = eng.run_agent(AgentSpec(role="characterization-author", kind="producer", phase=P2, unit=group, outputs=[out], validate=validate,
                                      prompt=characterization_task(group, endpoint_lines(eps), [f"model/features/{f['id']}.yaml" for f in feats],
                                                                   out, dt.date.today().isoformat())))
        if not res.ok:
            eng.state.set_unit(P2, group, "failed", error="; ".join(res.errors)[:300])
            raise RuntimeError(f"characterization author failed for {group}: {'; '.join(res.errors)[:200]}")

    def det() -> list[dict]:
        if validate():
            return []
        oracle, findings = record_oracle(eng, env, group)
        write_json(eng.ws.root / oracle_file(group), oracle)
        return findings + coverage_findings(eps, load_scenarios(eng.ws.root, group))

    loop = CritiqueLoop(eng, P2, "P2-characterization", group, [out], "characterization-author", ["C1", "C2", "C3", "C4", "C5", "C7"],
                        det_check=det, validate_artifact=validate,
                        extra_context=(f"\nThe legacy responses recorded for these scenarios are in `{oracle_file(group)}` (status, kept headers, body). "
                                       "The dataset is `parity/fixtures/data.sql`; tokens are described in `parity/fixtures/tokens.yaml`. "
                                       f"Endpoints of this group:\n{endpoint_lines(eps)}\n"
                                       "Scope limits of the scenario runner (do not raise findings about them): one request per scenario, GET only, "
                                       "one shared fixed dataset; behaviour that needs request sequences (rate limits, state changes) is covered by "
                                       "the design phase, not by scenarios.\n"))
    r = loop.run()
    oracle = read_json(eng.ws.root / oracle_file(group), {}) or {}
    n = len(load_scenarios(eng.ws.root, group))
    eng.unit_done(P2, group, critique=r.status, rounds=r.rounds, open_findings=len(r.open_findings), scenarios=n,
                  summary=f"{n} scenarios recorded against legacy; critique {r.status} after {r.rounds} round(s)",
                  recorded_on=oracle.get("recorded_on"))


def amend_scenarios(eng: Engine, env: ParityLab, phase: str, group: str, eps: list[dict], findings: list[dict]) -> list[str]:
    """Turn review findings about behaviour the golden scenarios never exercise into new scenarios recorded against legacy.
    Returns the ids of the scenarios that were added (scenarios legacy does not answer deterministically as expected are dropped)."""
    out = scenario_file(group)
    before = {s["id"]: s for s in load_scenarios(eng.ws.root, group)}
    tokens, rule_ids = load_tokens(eng.ws.root), all_rule_ids(eng)

    def validate() -> list[str]:
        errs = validate_scenarios(eng.ws.root, group, eps, tokens, rule_ids)
        if errs:
            return errs
        now = {s["id"]: s for s in load_scenarios(eng.ws.root, group)}
        errs = [f"existing scenario {sid} was removed or changed - append new scenarios only" for sid, s in before.items() if now.get(sid) != s]
        return errs or ([] if set(now) - set(before) else ["no new scenario was added"])

    res = eng.run_agent(AgentSpec(role="characterization-author", kind="producer", phase=phase, unit=group, outputs=[out], validate=validate,
                                  prompt=scenario_amendment_task(group, endpoint_lines(eps), out, findings, dt.date.today().isoformat())))
    if not res.ok:
        eng.git.restore([out])
        return []
    ensure_legacy(eng, env)
    oracle, problems = record_oracle(eng, env, group)
    added = [s for s in load_scenarios(eng.ws.root, group) if s["id"] not in before]
    bad = {t for p in problems for t in p["target"]} & {s["id"] for s in added}
    if bad:  # an amendment must not weaken the sealed set: drop new scenarios legacy does not answer as the author expected
        data = read_yaml(eng.ws.root / out, {})
        data["scenarios"] = [s for s in data["scenarios"] if s.get("id") not in bad]
        write_yaml(eng.ws.root / out, data)
        oracle, _ = record_oracle(eng, env, group)
    write_json(eng.ws.root / oracle_file(group), oracle)
    kept = [s["id"] for s in added if s["id"] not in bad]
    eng.ledger.emit("decision", phase=phase, unit=group,
                    summary=f"{len(kept)} scenario(s) added from review findings {', '.join(f['id'] for f in findings)}; {len(bad)} dropped")
    return kept


def run(eng: Engine) -> None:
    env = make_lab(eng)
    ensure_legacy(eng, env)
    groups = slice_groups(eng)
    if not groups:
        raise RuntimeError("no in-scope endpoints: set modernization.slice.include_routes in kit.config.yaml")
    results = eng.parallel(list(groups.items()), lambda kv: run_group(eng, env, kv[0], kv[1]))
    failed = [(g, exc) for (g, _), _, exc in results if exc]
    if failed:
        raise RuntimeError("; ".join(f"{g}: {exc}" for g, exc in failed)[:400])
    total = sum(len(load_scenarios(eng.ws.root, g)) for g in groups)
    eng.ledger.emit("decision", phase=P2, summary=f"{total} golden scenarios across {len(groups)} endpoint groups")
    eng.checkpoint("P2 characterization: golden scenarios and legacy oracle")
