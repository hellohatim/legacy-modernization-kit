"""P6 foundation + pilot and P7 endpoint-group builds: agents write the target code; the kit builds it, runs it, replays the
golden scenarios and feeds compiler errors and parity differences back through the critique loop."""
from __future__ import annotations

import datetime as dt
import json

from ..critique import CritiqueLoop
from ..e2e import describe_failure, flow_file, load_flows, run_flows
from ..engine import AgentSpec, Engine
from ..env import EnvError, ParityLab, compiler_errors, make_lab
from ..parity import call, compare, load_scenarios, load_tokens, normalize, scenario_file
from ..prompts import builder_task
from ..util import read_json, truncate, write_json
from .common import P2, P6, P7, features_for, slice_groups
from .p1b import endpoint_lines
from .p2e import CHECK_LOCK, fresh_db, local_system
from .p2 import amend_scenarios, ensure_legacy, oracle_file, record_oracle
from .p3 import env_contract
from .p5 import load_plan

SEALED = ["parity/scenarios", "parity/fixtures", "parity/flows", "parity/files"]


def fresh_oracle(eng: Engine, env: ParityLab, group: str) -> dict:
    """Outputs that depend on today's date (overdue, current period) make an oracle recorded on another day stale: re-record."""
    oracle = read_json(eng.ws.root / oracle_file(group), {}) or {}
    if oracle.get("recorded_on") != dt.date.today().isoformat() or not oracle.get("responses"):
        ensure_legacy(eng, env)
        oracle, _ = record_oracle(eng, env, group, runs=1)
        write_json(eng.ws.root / oracle_file(group), oracle)
        eng.ledger.emit("decision", phase=P2, unit=group, summary="legacy oracle re-recorded for today's date")
    return oracle


def replay(eng: Engine, env: ParityLab, group: str, oracle: dict) -> tuple[list[dict], int]:
    """Replay a group against the (already started) target. Returns (per-scenario results, passed count)."""
    tokens = load_tokens(eng.ws.root)
    base = env.target().base_url
    results, passed = [], 0
    for sc in load_scenarios(eng.ws.root, group):
        actual = normalize(call(base, sc, tokens), sc.get("ignore") or [])
        expected = oracle["responses"].get(sc["id"])
        diffs = compare(sc, expected, actual) if expected is not None else ["no legacy oracle for this scenario"]
        passed += not diffs
        results.append({"id": sc["id"], "title": sc.get("title", ""), "request": sc["request"], "diffs": diffs,
                        "expected_status": (expected or {}).get("status"), "actual_status": actual.get("status")})
    return results, passed


def has_scenarios(eng: Engine, group: str) -> bool:
    return bool(load_scenarios(eng.ws.root, group))


def run_target_flows(eng: Engine, env: ParityLab, group: str) -> tuple[list[dict], dict[str, dict]]:
    """Run a group's flows against the (already started) target with locally minted sessions. Only flows that passed on legacy
    are an oracle; the others are not run."""
    legacy = read_json(eng.ws.root / f"parity/results/flows-legacy-{group}.json", {}) or {}
    passing = set(legacy.get("passing") or [])
    flows = [f for f in load_flows(eng.ws.root, group) if f.get("id") in passing]
    if not flows:
        return [], {}
    tgt = local_system(eng, env, "target", env.target().base_url)
    results = run_flows(tgt, flows, eng.ws.root, eng.ws.root / "parity" / "results" / "screenshots" / group / "target")
    return results, {f["id"]: f for f in flows}


def check_unit(eng: Engine, env: ParityLab, groups: list[str], build_crit: str, parity_crit: str, flow_crit: str | None = None) -> list[dict]:
    flow_crit = flow_crit or parity_crit
    out: list[dict] = []
    tampered = eng.git.dirty(SEALED)
    if tampered:
        eng.git.restore([p for p in tampered])
        out.append({"criterion": "B2" if parity_crit == "B7" else build_crit, "target": tampered[:5],
                    "statement": f"Golden scenarios/fixtures were modified during the build (restored by the kit): {', '.join(tampered[:5])}",
                    "evidence": [{"ref": "check:sealed-parity-files", "summary": "git status parity/"}],
                    "suggested_fix": "Never edit parity/; change the implementation instead."})
    target = env.target()
    target.stop()  # a running binary is locked on Windows and would break the build
    ok, log = env.build_target()
    if not ok:
        return out + [{"criterion": build_crit, "target": ["build"], "statement": "The target does not build:\n" + truncate(compiler_errors(log), 3000),
                       "evidence": [{"ref": "check:build", "summary": truncate(compiler_errors(log, 3), 200)}],
                       "suggested_fix": "Fix the compiler errors (run the build yourself to confirm)."}]
    env.db.up()
    with eng.backend.lock(CHECK_LOCK):
        fresh_db(eng, env)
        oracles = {g: fresh_oracle(eng, env, g) for g in groups if has_scenarios(eng, g)}
        try:
            target.start()
        except EnvError as exc:
            return out + [{"criterion": parity_crit, "target": ["startup"], "statement": f"The target builds but does not start/answer: {truncate(str(exc), 1500)}",
                           "evidence": [{"ref": "check:start", "summary": truncate(str(exc), 200)}],
                           "suggested_fix": "Honour the runtime contract (PORT, DATABASE_URL, health path) and avoid panics at start-up."}]
        try:
            out += _replay_and_flows(eng, env, groups, oracles, parity_crit, flow_crit)
        finally:
            target.stop()
            fresh_db(eng, env)
    return out


def _replay_and_flows(eng: Engine, env: ParityLab, groups: list[str], oracles: dict, parity_crit: str, flow_crit: str) -> list[dict]:
    out: list[dict] = []
    for g in groups:
        if g in oracles:
            results, passed = replay(eng, env, g, oracles[g])
            write_json(eng.ws.root / f"parity/results/{g}.json", {"group": g, "passed": passed, "total": len(results), "results": results})
            for r in results:
                if r["diffs"]:
                    out.append({"criterion": parity_crit, "target": [r["id"]],
                                "statement": f"{r['request'].get('method', 'GET')} {r['request']['path']} as `{r['request'].get('auth', 'none')}` differs "
                                             f"from legacy: " + "; ".join(r["diffs"][:5]),
                                "evidence": [{"ref": f"check:replay {oracle_file(g)}", "summary": r["title"][:120]}],
                                "suggested_fix": f"Match the legacy response recorded under responses.{r['id']} in {oracle_file(g)}."})
        flow_results, by_id = run_target_flows(eng, env, g)
        if flow_results:
            ok = [r for r in flow_results if r["ok"]]
            write_json(eng.ws.root / f"parity/results/flows-target-{g}.json",
                       {"group": g, "passed": len(ok), "total": len(flow_results), "runs": [{k: v for k, v in r.items() if k != "excerpt"} for r in flow_results]})
            for r in flow_results:
                if r["ok"] is False:
                    out.append({"criterion": flow_crit, "target": [r["id"]], "statement": describe_failure(r, by_id[r["id"]]),
                                "evidence": [{"ref": f"check:flow {flow_file(g)}", "summary": truncate("Target main content at failure (accessibility tree): " + r["excerpt"], 1500)}]
                                + ([{"ref": r["page_file"], "summary": "full accessibility tree of the target page at failure"}] if r.get("page_file") else []),
                                "suggested_fix": "Compare with the legacy page/component: same path, labels, button texts, messages and outcome."})
    return out


def build_unit(eng: Engine, env: ParityLab, phase: str, rubric: str, group: str, eps: list[dict], foundation: bool, check_groups: list[str]) -> None:
    if eng.state.unit(phase, group).get("status") == "done":
        return
    eng.unit_started(phase, group)
    t = eng.cfg.get("modernization.target", {}) or {}
    tdir = eng.ws.rel(env.target_dir) + "/"
    feats = [f"model/features/{f['id']}.yaml" for f in features_for(eng, {e["id"] for e in eps})]
    build_cmd = " ".join(t.get("build", ["cargo", "build"]))
    commands = list(t.get("agent_commands", ["cargo"]))
    build_crit, parity_crit, flow_crit = ("F5", "F5", "F6") if foundation else ("B1", "B7", "B8")
    scen = scenario_file(group) if has_scenarios(eng, group) else None
    flows = flow_file(group) if load_flows(eng.ws.root, group) else None
    resumable = eng.state.unit(phase, group).get("produced")
    if not resumable:
        res = eng.run_agent(AgentSpec(
            role="foundation-builder" if foundation else "feature-builder", kind="producer", phase=phase, unit=group,
            outputs=[tdir], required=[f"{tdir}{t.get('manifest', 'Cargo.toml')}"], allow_commands=commands,
            prompt=builder_task(tdir, group, endpoint_lines(eps), scen, oracle_file(group), feats, foundation, build_cmd,
                                env_contract(eng), flows_file=flows, prior_code=t.get("prior_code"))))
        if not res.ok:
            raise RuntimeError(f"builder failed for {group}: {'; '.join(res.errors)[:200]}")
        eng.state.set_unit(phase, group, "running", produced=True)
        if scen:
            fresh_oracle(eng, env, group)
    crit_ids = ["F1", "F5", "F6"] if foundation else ["B1", "B2", "B3", "B4", "B7", "B8"]
    checks = [f"golden scenarios `{scen}` (legacy oracle `{oracle_file(group)}`, latest replay `parity/results/{group}.json`)"] if scen else []
    checks += [f"end-to-end flows `{flows}` (latest target runs `parity/results/flows-target-{group}.json`)"] if flows else []
    loop = CritiqueLoop(eng, phase, rubric, group, [tdir], "foundation-builder" if foundation else "feature-builder", crit_ids,
                        det_check=lambda: check_unit(eng, env, check_groups, build_crit, parity_crit, flow_crit), validate_artifact=lambda: [],
                        fixer_commands=commands,
                        extra_context=(f"\nGroup `{group}`:\n{endpoint_lines(eps)}\nChecked by: {'; '.join(checks) or 'build only'}. Design: `design/`. "
                                       f"Feature specs: {', '.join(feats)}. Build command: `{build_cmd}` in `{tdir}`.\n"
                                       f"Runtime contract: {env_contract(eng)}\n"))

    def review_gaps() -> list[dict]:  # the reviewer saw a difference from legacy that no golden scenario exercises
        return [f for f in loop.findings if f["criterion"] == "B3" and f["status"] in ("open", "escalated") and f["severity"] in loop.blocking]

    amended = eng.state.unit(phase, group).get("amended")
    r = loop.run() if not (scen and review_gaps() and amended is None) else None
    if not foundation and scen and amended is None and review_gaps():
        gaps = review_gaps()
        amended = added = amend_scenarios(eng, env, phase, group, eps, gaps)
        eng.state.set_unit(phase, group, "running", produced=True, amended=added)
        if added:
            eng.checkpoint(f"{phase.split('-')[0]} {group}: {len(added)} golden scenario(s) added from review findings")
            for f in gaps:
                f["status"] = "open"
            loop.save()
            r = None
    r = r or loop.run()
    res_file = read_json(eng.ws.root / f"parity/results/{group}.json", {}) or {} if scen else {}
    fl = read_json(eng.ws.root / f"parity/results/flows-target-{group}.json", {}) or {} if flows else {}
    extra = {}
    if scen:
        extra["parity"] = f"{res_file.get('passed', 0)}/{res_file.get('total', 0)}"
    if flows:
        extra["flows"] = f"{fl.get('passed', 0)}/{fl.get('total', 0)}"
    eng.unit_done(phase, group, critique=r.status, rounds=r.rounds, open_findings=len(r.open_findings), amended=amended or [], **extra,
                  summary=", ".join(f"{k} {v}" for k, v in extra.items()) + f"; critique {r.status} after {r.rounds} round(s)")
    eng.checkpoint(f"{phase.split('-')[0]} build: {group}")


def run_p6(eng: Engine) -> None:
    env = make_lab(eng)
    plan = load_plan(eng)
    groups = slice_groups(eng)
    pilot = plan.get("pilot_group") or next(iter(groups))
    build_unit(eng, env, P6, "P6-foundation-pilot", pilot, groups[pilot], True, [pilot])


def run_p7(eng: Engine) -> None:
    env = make_lab(eng)
    plan = load_plan(eng)
    groups = slice_groups(eng)
    pilot = plan.get("pilot_group")
    done: list[str] = [pilot] if pilot else []
    for u in plan.get("units", []):
        g = u["group"]
        if g == pilot:
            continue
        done.append(g)
        # regression: every unit re-checks the groups built before it, so a later change cannot silently break them
        build_unit(eng, env, P7, "P7-feature", g, groups[g], False, list(done))
