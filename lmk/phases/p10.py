"""P10 operate: record an incident, link it to a feature, and leave a regression scenario stub (docs/10)."""
from __future__ import annotations

from ..engine import Engine
from ..util import now_iso, read_yaml, write_yaml
from .common import P1

P10 = "P10-operate"


def run(eng: Engine) -> None:
    folder = eng.ws.root / "incidents"
    folder.mkdir(parents=True, exist_ok=True)
    incidents = sorted(folder.glob("INC-*.yaml"))
    if not incidents:
        eng.state.set_phase(P10, "skipped", reason="no incidents/*.yaml to process")
        return
    for path in incidents:
        inc = read_yaml(path, {}) or {}
        iid = inc.get("id") or path.stem
        eng.unit_started(P10, iid)
        feature = inc.get("feature")
        scenario = eng.ws.root / "parity" / "scenarios" / f"SCN-{iid}.yaml"
        scenario.parent.mkdir(parents=True, exist_ok=True)
        if not scenario.exists():
            write_yaml(scenario, {"id": f"SCN-{iid}", "feature": feature, "source": "incident",
                                  "title": inc.get("title") or iid, "recorded_at": now_iso(),
                                  "steps": inc.get("steps") or []})
        if feature and eng.state.unit(P1, feature).get("status") == "done":
            eng.state.set_unit(P1, feature, "stale", reason=f"incident {iid}")
        eng.ledger.emit("decision", phase=P10, unit=iid, summary=f"incident {iid} linked to {feature or 'unassigned'}",
                        refs=[iid])
        eng.unit_done(P10, iid, summary=f"regression scenario {scenario.name}")
    eng.checkpoint("P10 incidents recorded")
