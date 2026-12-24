"""P8 parity sign-off, P9 release readiness and P11 kit retrospective (deterministic, no model calls)."""
from __future__ import annotations

import copy
from collections import Counter, defaultdict

from ..engine import Engine
from ..env import ParityLab, make_lab
from ..parity import SENSITIVE_FIELD, compare, load_scenarios
from ..util import atomic_write_text, now_iso, read_json, read_yaml, write_json
from ..e2e import describe_failure, load_flows, run_flows
from .build import has_scenarios, replay
from .p2e import fresh_db, legacy_systems, local_system, prod_eligible
from .common import P6, P7, P8, P9, P11, slice_groups
from .p2 import ensure_legacy, oracle_file, record_oracle


def _mutate(node, path=""):
    """Change the first business-significant scalar in a response; returns (mutated copy, path) or (None, None)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if not isinstance(v, (dict, list)) and SENSITIVE_FIELD.search(k) and v != "<ignored>":
                m = copy.deepcopy(node)
                m[k] = (v + 1) if isinstance(v, (int, float)) and not isinstance(v, bool) else (not v if isinstance(v, bool) else f"{v}~mutated")
                return m, f"{path}.{k}"
            sub, p = _mutate(v, f"{path}.{k}")
            if sub is not None:
                m = copy.deepcopy(node)
                m[k] = sub
                return m, p
    if isinstance(node, list):
        for i, v in enumerate(node):
            sub, p = _mutate(v, f"{path}[{i}]")
            if sub is not None:
                m = list(node)
                m[i] = sub
                return m, p
    return None, None


def run_p8(eng: Engine) -> None:
    env = make_lab(eng)
    all_groups = slice_groups(eng)
    groups = [g for g in all_groups if has_scenarios(eng, g)]
    ensure_legacy(eng, env)
    rows, all_failed, mutation = [], [], Counter()
    fresh_db(eng, env)
    for g in groups:  # record legacy now, so both systems are compared at the same moment
        eng.unit_started(P8, g)
        oracle, _ = record_oracle(eng, env, g, runs=1)
        write_json(eng.ws.root / oracle_file(g), oracle)
    target = env.target()
    target.stop()
    ok, log = env.build_target()
    if not ok:
        raise RuntimeError("the target does not build; finish P6/P7 first")
    target.start()
    try:
        flow_rows, flow_failed = final_flows(eng, env, list(all_groups))
        fresh_db(eng, env)
        for g in groups:
            oracle = read_json(eng.ws.root / oracle_file(g), {})
            results, passed = replay(eng, env, g, oracle)
            scs = {s["id"]: s for s in load_scenarios(eng.ws.root, g)}
            for r in results:
                if r["diffs"]:
                    all_failed.append((g, r))
                    continue
                mutated, where = _mutate(oracle["responses"][r["id"]].get("body"))
                if mutated is None:
                    mutation["no-sensitive-field"] += 1
                    continue
                exp = dict(oracle["responses"][r["id"]], body=mutated)
                actual = oracle["responses"][r["id"]]
                mutation["killed" if compare(scs[r["id"]], exp, actual) else "survived"] += 1
            write_json(eng.ws.root / f"parity/results/final-{g}.json", {"group": g, "passed": passed, "total": len(results), "results": results})
            rows.append((g, passed, len(results)))
            eng.unit_done(P8, g, parity=f"{passed}/{len(results)}", summary=f"final parity {passed}/{len(results)}")
    finally:
        target.stop()
    total = sum(t for _, _, t in rows)
    passed = sum(p for _, p, _ in rows)
    lines = ["# Parity report", "", f"Generated {now_iso()}. Legacy and target were exercised at the same moment against the same synthetic dataset.", "",
             f"**{passed}/{total} golden scenarios identical** ({(passed / total * 100 if total else 0):.1f}%).", "",
             "| Endpoint group | Identical | Scenarios |", "|---|---|---|"]
    lines += [f"| {g} | {p} | {t} |" for g, p, t in rows]
    lines += ["", "## Comparator sensitivity (oracle mutation, rubric C2/PA2)", "",
              f"For every passing scenario one money/status/permission value in the legacy response was perturbed and the comparator re-run: "
              f"{mutation['killed']} detected, {mutation['survived']} survived, {mutation['no-sensitive-field']} had no such field.", ""]
    if all_failed:
        lines += ["## Remaining differences (need triage: target defect, legacy defect, or approved deviation)", ""]
        for g, r in all_failed:
            lines.append(f"- `{r['id']}` ({g}) {r['request'].get('method', 'GET')} `{r['request']['path']}` as `{r['request'].get('auth', 'none')}`: "
                         + "; ".join(r["diffs"][:3]))
    if flow_rows:
        f_total = sum(r["total"] for r in flow_rows)
        f_target = sum(r["target"] for r in flow_rows)
        lines += ["", "## End-to-end flows (browser journeys)", "",
                  f"**{f_target}/{f_total} flows pass against the target.** Only flows that pass on the local legacy copy in this run are an "
                  "oracle for the target; the production column shows owner flows that stay inside the test building.", "",
                  "| Group | Flows written | Pass on legacy (local) | Legacy (production) | Target |", "|---|---|---|---|---|"]
        lines += [f"| {r['group']} | {r['written']} | {r['legacy-local']} | {r['legacy-prod']} | {r['target']}/{r['total']} |" for r in flow_rows]
        unvalidated = sum(r["written"] - r["total"] for r in flow_rows)
        if unvalidated:
            lines += ["", f"{unvalidated} written flow(s) fail on legacy itself and are not counted (see `parity/results/final-flows-*.json`)."]
        if flow_failed:
            lines += ["", "### Failing flows", ""] + [f"- {x}" for x in flow_failed[:60]]
    atomic_write_text(eng.ws.root / "reports" / "parity.md", "\n".join(lines) + "\n")
    eng.state.set_unit(P8, "summary", "done", passed=passed, total=total, mutation=dict(mutation),
                       flows_total=sum(r["total"] for r in flow_rows), flows_target=sum(r["target"] for r in flow_rows))
    if all_failed or flow_failed:
        eng.ledger.emit("decision", phase=P8, needs_human=True, summary=f"{len(all_failed)} scenario(s) still differ from legacy - see reports/parity.md")
    eng.checkpoint("P8 parity: final replay and report")


def final_flows(eng: Engine, env: ParityLab, groups: list[str]) -> tuple[list[dict], list[str]]:
    """Every group's flows once on each legacy system and on the (running) target. Returns (rows, failure descriptions)."""
    rows, failed = [], []
    systems = legacy_systems(eng, env)
    prod = systems.get("legacy-prod")
    target = local_system(eng, env, "target", env.target().base_url)
    for g in groups:
        flows = load_flows(eng.ws.root, g)
        if not flows:
            continue
        by_id = {f["id"]: f for f in flows}
        shots = eng.ws.root / "parity" / "results" / "screenshots" / f"final-{g}"
        fresh_db(eng, env)
        local = run_flows(systems["legacy-local"], flows, eng.ws.root, shots / "legacy-local")
        eligible = [f for f in flows if prod_eligible(f, prod)]
        on_prod = run_flows(prod, eligible, eng.ws.root, shots / "legacy-prod") if eligible else []
        fresh_db(eng, env)
        oracle = [by_id[r["id"]] for r in local if r["ok"]]  # a flow legacy fails is no evidence either way
        on_target = run_flows(target, oracle, eng.ws.root, shots / "target")
        for r in on_target:
            if r["ok"] is False:
                failed.append(describe_failure(r, by_id[r["id"]]))
        ok = lambda rs: sum(1 for r in rs if r["ok"])  # noqa: E731
        rows.append({"group": g, "total": len(oracle), "written": len(flows), "legacy-local": ok(local),
                     "legacy-prod": f"{ok(on_prod)}/{len(eligible)}" if prod else
                     ("not run (no production session provided)" if eng.cfg.get("e2e.production.url") else "not configured"), "target": ok(on_target)})
        write_json(eng.ws.root / f"parity/results/final-flows-{g}.json",
                   {"group": g, "runs": [{k: v for k, v in r.items() if k != "excerpt"} for r in local + on_prod + on_target]})
    return rows, failed


def open_findings(eng: Engine) -> list[dict]:
    out = []
    for f in eng.ws.critique.rglob("findings.yaml"):
        for x in read_yaml(f, []) or []:
            if x.get("status") in ("open", "escalated", "disputed") and x.get("severity") in ("blocker", "major"):
                out.append(x)
    return out


def run_p9(eng: Engine) -> None:
    env = make_lab(eng)
    eng.unit_started(P9, "readiness")
    built, _ = env.build_target()
    tested, test_log = env.test_target()
    p8 = eng.state.unit(P8, "summary")
    questions = (read_yaml(eng.ws.questions / "questions.yaml", {}) or {}).get("questions", [])
    pending = [q for q in questions if q.get("status") == "in-pack"]
    blocking_q = [q for q in pending if q.get("impact") == "blocking"]
    findings = open_findings(eng)
    target_blockers = [f for f in findings if f.get("severity") == "blocker" and f.get("phase") in (P6, P7)]
    parity_ok = p8.get("total") and p8.get("passed") == p8.get("total")
    checks = [("Target builds", bool(built)), ("Target tests pass", bool(tested)),
              (f"Parity {p8.get('passed', 0)}/{p8.get('total', 0)} scenarios identical", bool(parity_ok) or not p8.get("total")),
              (f"End-to-end flows {p8.get('flows_target', 0)}/{p8.get('flows_total', 0)} pass against the target",
               p8.get("flows_target", 0) == p8.get("flows_total", 0)),
              (f"No open blocker findings against the target code ({len(target_blockers)} open)", not target_blockers),
              (f"No open blocker/major critique findings in any phase ({len(findings)} open)", not findings),
              (f"No unanswered blocking SME questions ({len(blocking_q)} open, defaults assumed)", not blocking_q)]
    go = all(ok for _, ok in checks[:5])
    lines = ["# Release readiness (local proof of concept)", "", f"Generated {now_iso()}.", "",
             "Local mode does not deploy. In a real engagement P9 adds shadow traffic, a rollback rehearsal and a runbook (rubric RL1-RL3).", "",
             "| Check | Result |", "|---|---|"]
    lines += [f"| {name} | {'pass' if ok else 'FAIL'} |" for name, ok in checks]
    if go:
        verdict = "GO for a shadow deployment" + (" - with the open items below accepted as known risks." if findings or blocking_q else "")
    else:
        verdict = "NO-GO - fix: " + "; ".join(name for name, ok in checks[:5] if not ok)
    lines += ["", f"**Recommendation: {verdict}**", ""]
    if blocking_q or pending:
        lines += ["## SME questions answered by default (confirm before production)", ""]
        lines += [f"- {q['id']} ({q.get('impact')}): {q['question']} - default {q.get('default', {}).get('option')}" for q in pending]
        lines.append("")
    if findings:
        lines += ["## Open critique findings", ""]
        lines += [f"- {f['id']} [{f['severity']}] {f['phase']} / {f['unit']} / {f['criterion']}: {f['statement'][:200]}" for f in findings[:40]]
    atomic_write_text(eng.ws.root / "reports" / "release-readiness.md", "\n".join(lines) + "\n")
    eng.unit_done(P9, "readiness", go=go, summary=f"{'GO' if go else 'NO-GO'}: " + ", ".join(n for n, ok in checks if not ok)[:150])
    eng.checkpoint("P9 release readiness report")


def _rejection_reason(s: str) -> str:
    if "timeout" in s or "stalled" in s:
        return "timeout/stall"
    if "could not be parsed" in s or "parse" in s.lower():
        return "invalid YAML/JSON"
    if "is not one of" in s:
        return "schema: value outside the allowed enum"
    if "does not match" in s and "EVD" in s:
        return "schema: malformed evidence id"
    if "does not match" in s or "is a required property" in s or "is not of type" in s:
        return "schema: other violation"
    if "unknown" in s or "is not a token name" in s or "not accounted for" in s or "do not resolve" in s:
        return "cross-reference to something that does not exist"
    return "other"


def run_p11(eng: Engine) -> None:
    eng.unit_started(P11, "retrospective")
    events = list(eng.ledger.read())
    runs = [e for e in events if e["type"] == "run.finished"]
    by_phase: dict[str, Counter] = defaultdict(Counter)
    durations: dict[str, float] = defaultdict(float)
    for e in runs:
        ph = e.get("phase", "?")
        by_phase[ph]["runs"] += 1
        by_phase[ph]["failed" if e.get("status") != "finished" else "ok"] += 1
        durations[ph] += ((e.get("usage") or {}).get("duration_ms") or 0) / 1000
    reasons = Counter()
    for e in runs:
        if e.get("status") != "finished":
            reasons[_rejection_reason(str(e.get("summary", "")))] += 1
    crit = Counter()
    sev = Counter()
    escalated = 0
    for f in eng.ws.critique.rglob("findings.yaml"):
        for x in read_yaml(f, []) or []:
            crit[f"{x.get('phase', '?')}:{x.get('criterion')}"] += 1
            sev[x.get("raised_by", "?").split(":")[0]] += 1
            escalated += x.get("status") == "escalated"
    rounds = [u for ph in eng.state.data.get("units", {}).values() for u in ph.values() if u.get("rounds")]
    lines = ["# Kit retrospective (P11)", "", f"Generated {now_iso()} from `.lmk/ledger.jsonl`, critique findings and unit state.", "",
             "## Agent runs per phase", "", "| Phase | Runs | OK | Rejected/failed | Agent time (min) |", "|---|---|---|---|---|"]
    for ph in sorted(by_phase):
        c = by_phase[ph]
        lines.append(f"| {ph} | {c['runs']} | {c['ok']} | {c['failed']} | {durations[ph] / 60:.0f} |")
    lines += ["", "## Why runs were rejected", ""] + [f"- {k}: {v}" for k, v in reasons.most_common()] + [""]
    lines += ["## Critique", "", f"- Units with critique loops: {len(rounds)}; average rounds {sum(u['rounds'] for u in rounds) / max(1, len(rounds)):.1f}; "
              f"escalated findings: {escalated}.",
              f"- Findings raised by deterministic checks: {sev.get('check', 0)}; by the independent critic: {sev.get('critic', 0)}.", "",
              "| Phase:criterion | Findings |", "|---|---|"] + [f"| {k} | {v} |" for k, v in crit.most_common(25)]
    lines += ["", "## Improvement candidates for the kit", ""]
    top = crit.most_common(3)
    for k, v in top:
        lines.append(f"- `{k}` raised {v} findings: tighten the producer prompt or add a deterministic pre-check for it.")
    if reasons:
        k, v = reasons.most_common(1)[0]
        lines.append(f"- Most common rejection reason: {k} ({v}x) - consider a validator hint in the prompt or a cheaper pre-validation.")
    atomic_write_text(eng.ws.root / "reports" / "kit-retrospective.md", "\n".join(lines) + "\n")
    eng.unit_done(P11, "retrospective", summary=f"{len(runs)} agent runs analysed; {sum(crit.values())} findings")
    eng.checkpoint("P11 kit retrospective")
