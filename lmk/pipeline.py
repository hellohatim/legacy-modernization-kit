"""Pipeline driver: runs phases in order with gates, durable state, and controlled stops."""
from __future__ import annotations

import os
import traceback
from typing import Callable

from .engine import BudgetExhausted, Engine, Halt, RuntimeUnavailable, StopRequested, WaitingManual
from .env import extend_tool_path
from .phases import build, p0, p1, p1b, p2, p2e, p3, p4, p5, p10, release
from .phases.common import P0, P1, P1B, P2, P2E, P3, P4, P5, P6, P7, P8, P9, P10, P11
from .util import truncate

PHASES: list[tuple[str, Callable[[Engine], None], str]] = [
    (P0, p0.run, "Intake: pinned, redacted read-only snapshot"),
    (P1, p1.run, "Discovery: harvest, feature inventory, as-is specs (critique loops)"),
    (P1B, p1b.run, "Readiness: local database, synthetic dataset, test tokens, running legacy app"),
    (P2, p2.run, "Characterization: golden scenarios recorded against legacy (critique loops)"),
    (P2E, p2e.run, "End-to-end flows: browser journeys validated against legacy, local and production (critique loops)"),
    (P3, p3.run, "Design: target architecture, mapping, ADRs (critique loop)"),
    (P4, p4.run, "Question pack: SME questions with defaults (critique loop)"),
    (P5, p5.run, "Plan: build units in dependency order"),
    (P6, build.run_p6, "Foundation + pilot: target skeleton, cross-cutting concerns, first endpoint group (build/parity loop)"),
    (P7, build.run_p7, "Build: remaining endpoint groups (build/parity/review loops)"),
    (P8, release.run_p8, "Parity: final side-by-side replay, comparator mutation check, report"),
    (P9, release.run_p9, "Release readiness: go/no-go report (no deployment in local mode)"),
    (P10, p10.run, "Operate: incidents become regression scenarios"),
    (P11, release.run_p11, "Retrospective: kit metrics and improvement candidates"),
]
MODERNIZATION = {P1B, P2, P2E, P3, P5, P6, P7, P8, P9, P11}
EXIT = {"ok": 0, "failed": 1, "waiting": 3, "stopped": 4, "budget": 5}


def phase_ids() -> list[str]:
    return [p[0] for p in PHASES]


def resolve_phase(token: str) -> str:
    token = token.strip()
    for pid in phase_ids():
        if pid == token or pid.split("-")[0].lower() == token.lower():
            return pid
    raise ValueError(f"unknown phase '{token}' (choose from {', '.join(p.split('-')[0] for p in phase_ids())})")


def preflight(eng: Engine) -> list[str]:
    problems = []
    for kind in ("producer", "critic"):
        try:
            name, adapter = eng.adapter_for(kind)
        except RuntimeError as exc:
            problems.append(str(exc))
            continue
        ok, detail = adapter.available()
        if not ok:
            problems.append(f"{kind} runtime '{name}' is not usable: {detail}")
    return problems


def run_pipeline(eng: Engine, until: str | None = None, only: str | None = None, echo: Callable[[str], None] = print) -> int:
    if eng.backend.pause_requested():
        echo("engagement is paused (`lmk resume` to continue)")
        return EXIT["stopped"]
    eng.backend.clear_stop()
    selected = phase_ids()
    if only:
        selected = [resolve_phase(only)]
    elif until:
        selected = phase_ids()[: phase_ids().index(resolve_phase(until)) + 1]
    problems = preflight(eng)
    if problems:
        for p in problems:
            echo(f"preflight: {p}")
        eng.ledger.emit("phase.halted", summary="preflight failed: " + "; ".join(problems)[:200], needs_human=True)
        return EXIT["failed"]
    extend_tool_path()
    for pid, fn, desc in PHASES:
        if pid not in selected:
            continue
        if pid in MODERNIZATION and not eng.cfg.get("modernization.target"):
            if eng.state.phase(pid).get("status") != "skipped":
                eng.state.set_phase(pid, "skipped", reason="no modernization.target configured (as-is recovery only)")
            continue
        status = eng.state.phase(pid).get("status")
        if status == "done":
            echo(f"{pid}: already done (use `lmk retry {pid.split('-')[0]}` to redo)")
            continue
        echo(f"{pid}: {desc}")
        eng.state.set_phase(pid, "running")
        eng.ledger.emit("phase.started", phase=pid, summary=desc)
        try:
            eng.check_stop()
            fn(eng)
        except WaitingManual as exc:
            eng.state.set_phase(pid, "waiting", waiting_on=exc.prompt)
            eng.ledger.emit("phase.halted", phase=pid, summary=f"waiting for manual step: {exc.prompt}", needs_human=True, refs=[exc.prompt])
            echo(f"{pid}: waiting for a manual agent step. Run the prompt in {exc.prompt} with any agent, "
                 f"make sure it writes {', '.join(exc.outputs)}, then run `lmk run` again.")
            return EXIT["waiting"]
        except StopRequested as exc:
            paused = "paused" in str(exc) or eng.backend.pause_requested()
            reason = "paused" if paused else "stop requested"
            eng.state.set_phase(pid, "halted", reason=reason)
            eng.ledger.emit("phase.halted", phase=pid, summary=reason)
            if paused:
                echo(f"{pid}: paused (completed units are kept; `lmk resume` then `lmk run` continues)")
            else:
                echo(f"{pid}: stopped on request (completed units are kept; `lmk run` resumes)")
            return EXIT["stopped"]
        except BudgetExhausted as exc:
            eng.state.set_phase(pid, "halted", reason=str(exc))
            eng.ledger.emit("phase.halted", phase=pid, summary=str(exc), needs_human=True)
            echo(f"{pid}: {exc}. Raise agent_runtime.max_agent_runs in kit.config.yaml and run again.")
            return EXIT["budget"]
        except RuntimeUnavailable as exc:
            eng.state.set_phase(pid, "halted", reason=truncate(str(exc), 300))
            eng.ledger.emit("phase.halted", phase=pid, summary=truncate(str(exc), 300), needs_human=True)
            echo(f"{pid}: halted - {exc}. Restore the runtime (quota, sign-in) or switch agent_runtime.provider / critic_provider, "
                 "then `lmk run` resumes; units in progress keep their work.")
            return EXIT["stopped"]
        except Halt as exc:  # pragma: no cover
            eng.state.set_phase(pid, "halted", reason=str(exc))
            return EXIT["stopped"]
        except Exception as exc:  # noqa: BLE001
            eng.state.set_phase(pid, "failed", error=truncate(str(exc), 300))
            eng.ledger.emit("phase.halted", phase=pid, summary=truncate(f"failed: {exc}", 200), needs_human=True)
            echo(f"{pid}: FAILED - {exc}")
            (eng.ws.lmk / "last-error.txt").write_text(traceback.format_exc(), encoding="utf-8")
            return EXIT["failed"]
        if eng.state.phase(pid).get("status") == "skipped":
            echo(f"{pid}: skipped ({eng.state.phase(pid).get('reason', '')})")
            continue
        eng.state.set_phase(pid, "done")
        eng.ledger.emit("phase.finished", phase=pid, summary=desc)
        eng.ledger.emit("gate.passed", phase=pid, summary=f"{pid} gate passed")
        _open_gates(eng, pid)
        if pid == P1 and eng.state.phase(P4).get("status") == "done":  # discovery changed -> questions are out of date
            eng.state.set_phase(P4, "pending")
            eng.state.set_unit(P4, "candidates", "pending")
            eng.state.set_unit(P4, "compose", "pending")
    return EXIT["ok"]


def _open_gates(eng: Engine, pid: str) -> None:
    from .approvals import open_gate
    if pid == P9:
        open_gate(eng, "REL-wave-1")
    if pid == P3 and eng.cfg.get("engagement.autonomy") == "L2-supervised":
        open_gate(eng, "GATE-P3-design")
