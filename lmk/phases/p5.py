"""P5 - Plan: build units in dependency order (deterministic in local mode: foundation + pilot group first, then one unit per group)."""
from __future__ import annotations

from ..engine import Engine
from ..e2e import load_flows
from ..parity import load_scenarios
from ..util import now_iso, read_yaml, write_yaml
from .common import P5, slice_groups

PLAN = "plan/plan.yaml"


def pilot_group(eng: Engine, groups: dict) -> str:
    want = eng.cfg.get("modernization.slice.pilot_group")
    if want and want in groups:
        return want
    return min(groups, key=lambda g: (len(load_scenarios(eng.ws.root, g)) == 0, len(groups[g])))


def load_plan(eng: Engine) -> dict:
    return read_yaml(eng.ws.root / PLAN, {}) or {}


def run(eng: Engine) -> None:
    eng.unit_started(P5, "plan")
    groups = slice_groups(eng)
    pilot = pilot_group(eng, groups)
    order = [pilot] + [g for g in groups if g != pilot]
    units = []
    for i, g in enumerate(order):
        n_sc, n_fl = len(load_scenarios(eng.ws.root, g)), len(load_flows(eng.ws.root, g))
        acceptance = ["target builds"]
        acceptance += [f"all {n_sc} scenarios of `{g}` match the legacy oracle"] if n_sc else []
        acceptance += [f"all {n_fl} end-to-end flows of `{g}` pass against the target"] if n_fl else []
        units.append({"id": f"WU-{i + 1:02d}-{g}", "group": g, "phase": "P6-foundation" if g == pilot else "P7-build",
                      "kind": "foundation+pilot" if g == pilot else "endpoint-group",
                      "entry_points": [e["id"] for e in groups[g]], "scenarios": n_sc, "flows": n_fl,
                      "depends_on": [] if g == pilot else [f"WU-01-{pilot}"],
                      "acceptance": acceptance + ["independent review (B3/B4) passes"]})
    covered = {ep for u in units for ep in u["entry_points"]}
    all_eps = {e["id"] for eps in groups.values() for e in eps}
    if covered != all_eps:
        raise RuntimeError(f"plan does not cover every in-scope endpoint: {sorted(all_eps - covered)}")
    write_yaml(eng.ws.root / PLAN, {"generated": now_iso(), "pilot_group": pilot, "units": units})
    eng.unit_done(P5, "plan", summary=f"{len(units)} work units; pilot group '{pilot}' builds the foundation")
    eng.checkpoint("P5 plan: work units")
