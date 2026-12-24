"""Critique loop (docs/13): deterministic checks -> independent critic -> fixer -> re-verify, bounded by stop rules."""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .engine import AgentSpec, Engine
from .prompts import critic_task, fixer_task
from .schemas import validate
from .util import KIT_ROOT, now_iso, read_yaml, stable_hash, truncate, write_yaml

SEVERITIES = ["info", "minor", "major", "blocker"]
CLOSED = {"verified", "dispute-upheld", "waived"}


def load_rubric(rubric_id: str) -> dict:
    rubrics = read_yaml(KIT_ROOT / "workflow" / "critique-rubrics.yaml", {}) or {}
    return (rubrics.get("rubrics") or {})[rubric_id]


def fingerprint(criterion: str, targets: list[str]) -> str:
    return stable_hash([criterion, sorted(targets)])


@dataclass
class LoopResult:
    status: str                 # passed | escalated | failed
    rounds: int
    open_findings: list[dict]
    reason: str = ""


class CritiqueLoop:
    def __init__(self, eng: Engine, phase: str, rubric_id: str, unit: str, artifacts: list[str], producer_role: str,
                 criteria_ids: list[str], det_check: Callable[[], list[dict]], validate_artifact: Callable[[], list[str]],
                 extra_context: str = "", fixer_commands: list[str] | None = None):
        self.eng, self.phase, self.unit = eng, phase, unit
        self.fixer_commands = list(fixer_commands or [])
        self.rubric_id, self.artifacts, self.producer_role = rubric_id, artifacts, producer_role
        rubric = load_rubric(rubric_id)
        self.criteria = {c["id"]: c for c in rubric["criteria"] if c["id"] in criteria_ids}
        self.det_check, self.validate_artifact, self.extra = det_check, validate_artifact, extra_context
        self.dir = eng.ws.critique / phase / unit
        self.rel = eng.ws.rel(self.dir)
        self.findings: list[dict] = read_yaml(self.dir / "findings.yaml", []) or []
        self.max_rounds = int(eng.cfg.critique_setting(phase_key(phase), "max_rounds", 3))
        self.blocking = set(eng.cfg.critique_setting(phase_key(phase), "blocking_severities", ["blocker", "major"]))
        self.enabled = bool(eng.cfg.critique_setting(phase_key(phase), "enabled", True))

    # ------------------------------------------------------------------ store
    def save(self) -> None:
        write_yaml(self.dir / "findings.yaml", self.findings)

    def _new_id(self) -> str:
        return f"CRT-{self.eng.state.next_id('crt')}"

    def _find(self, fid: str) -> dict | None:
        return next((f for f in self.findings if f["id"] == fid), None)

    def _upsert(self, raw: dict, round_no: int, raised_by: str) -> dict:
        crit = self.criteria.get(raw["criterion"]) or {"severity": "major"}
        severity = raw.get("severity") or crit["severity"]
        targets = [str(t) for t in (raw.get("target") or [self.unit])]
        fp = fingerprint(raw["criterion"], targets)
        existing = next((f for f in self.findings if f["fingerprint"] == fp), None)
        evidence = raw.get("evidence") or []
        evidence = [{"ref": str(e.get("ref", e)) if isinstance(e, dict) else str(e),
                     "summary": str(e.get("summary", "")) if isinstance(e, dict) else ""} for e in evidence]
        if not evidence:
            evidence, severity = [{"ref": f"check:{raised_by}", "summary": "no evidence supplied"}], "info"
        if existing:
            if existing["status"] == "dispute-upheld" and raised_by.startswith("check:"):
                return existing  # the critic accepted that this check does not apply here; it stays closed while the check repeats it
            if existing["status"] in CLOSED or existing["status"] in ("fixed", "escalated"):  # escalated: a reopened unit re-checks
                existing.update(status="open", round=round_no, reappeared=True, statement=raw["statement"], evidence=evidence,
                                suggested_fix=raw.get("suggested_fix", existing.get("suggested_fix", "")))
                self.eng.ledger.emit("critique.finding", phase=self.phase, unit=self.unit, round=round_no, refs=[existing["id"]],
                                     summary=f"reappeared: {truncate(raw['statement'], 120)}")
            elif existing["status"] == "open" and raised_by.startswith("check:"):  # keep check output current (e.g. new compiler errors)
                existing.update(statement=raw["statement"], evidence=evidence, round=round_no)
            return existing
        f = {"id": self._new_id(), "phase": self.phase, "rubric": self.rubric_id, "criterion": raw["criterion"], "unit": self.unit,
             "target": targets, "severity": severity, "statement": raw["statement"], "evidence": evidence,
             "suggested_fix": raw.get("suggested_fix", ""), "raised_by": raised_by, "round": round_no,
             "fingerprint": fp, "status": "open"}
        self.findings.append(f)
        self.eng.ledger.emit("critique.finding", phase=self.phase, unit=self.unit, round=round_no, refs=[f["id"]],
                             summary=f"[{severity}] {raw['criterion']}: {truncate(raw['statement'], 140)}")
        return f

    def disputable(self, f: dict) -> bool:
        """Coverage-style checks can be wrong for a specific target (e.g. an endpoint with no failure path); the critic rules on such
        disputes. Checks marked non-disputable (compiler errors, parity differences, unresolvable evidence) can only be fixed."""
        return bool(self.criteria.get(f["criterion"], {}).get("disputable"))

    def is_blocking(self, f: dict) -> bool:
        return f["severity"] in self.blocking and f["status"] in ("open", "disputed", "fixed")

    # ------------------------------------------------------------------ deterministic
    def _sync_deterministic(self, round_no: int) -> list[dict]:
        raised = self.det_check()
        seen = set()
        for raw in raised:
            f = self._upsert(raw, round_no, f"check:{raw['criterion']}")
            seen.add(f["fingerprint"])
        for f in self.findings:
            if f["raised_by"].startswith("check:") and f["fingerprint"] not in seen and f["status"] not in CLOSED:
                f["status"] = "verified"
                f["resolution"] = {"by": "orchestrator", "round": round_no, "verified_by": f["raised_by"], "note": "check no longer fails"}
        self.save()
        return [f for f in self.findings if f["raised_by"].startswith("check:") and f["status"] == "open"]

    # ------------------------------------------------------------------ critic
    def _findings_text(self, items: list[dict]) -> str:
        out = []
        for f in items:
            ev = "; ".join(f"{e['ref']} ({e['summary']})" if e.get("summary") else e["ref"] for e in f["evidence"][:4])
            line = f"- **{f['id']}** [{f['severity']}] criterion {f['criterion']}, targets {', '.join(f['target'][:6])}: {f['statement']}"
            if ev:
                line += f"\n  evidence: {ev}"
            if f.get("suggested_fix"):
                line += f"\n  suggested fix: {f['suggested_fix']}"
            if f.get("dispute"):
                line += f"\n  producer's dispute: {f['dispute']['argument']}"
            if f.get("fix_note"):
                line += f"\n  producer's fix note: {f['fix_note']}"
            out.append(line)
        return "\n".join(out)

    def _validate_critic(self, path: Path, round_no: int) -> list[str]:
        data = read_yaml(path, None)
        if not isinstance(data, dict):
            return [f"{self.ws_rel(path)} is not a YAML mapping"]
        errs = []
        if data.get("verdict") not in ("pass", "fail"):
            errs.append("`verdict` must be pass or fail")
        for i, f in enumerate(data.get("findings") or []):
            if not isinstance(f, dict):
                errs.append(f"findings[{i}] is not a mapping"); continue
            if f.get("criterion") not in self.criteria:
                errs.append(f"findings[{i}].criterion must be one of {sorted(self.criteria)}")
            if f.get("severity", "major") not in SEVERITIES:
                errs.append(f"findings[{i}].severity invalid")
            if not f.get("statement"):
                errs.append(f"findings[{i}].statement missing")
            if not f.get("target"):
                errs.append(f"findings[{i}].target missing")
        for i, r in enumerate(data.get("rulings") or []):
            if not isinstance(r, dict) or r.get("ruling") not in ("verified", "reopen", "dispute-upheld", "dispute-rejected"):
                errs.append(f"rulings[{i}] needs id and ruling in verified|reopen|dispute-upheld|dispute-rejected")
        return errs

    def ws_rel(self, p: Path) -> str:
        return self.eng.ws.rel(p)

    def _run_critic(self, round_no: int, det_open: list[dict]) -> bool:
        out = self.dir / f"critic-round-{round_no}.yaml"
        out_rel = self.ws_rel(out)
        pending = [f for f in self.findings if f["status"] in ("fixed", "disputed")]
        crit_list = [c for c in self.criteria.values() if c["check"] != "deterministic"]
        before = f"{self.rel}/before-round-{round_no}" if round_no > 1 and (self.dir / f"before-round-{round_no}").exists() else None
        det_summary = "\n".join(f"- {f['id']} {f['criterion']}: {f['statement']}" for f in det_open)
        spec = AgentSpec(
            role="critic", kind="critic", phase=self.phase, unit=self.unit, round=round_no, outputs=[out_rel], fresh=True,
            prompt=critic_task(self.phase, self.unit, round_no, self.artifacts, crit_list, det_summary,
                               self._findings_text(pending), before, out_rel, self.extra),
            validate=lambda: self._validate_critic(out, round_no), manual_key=f"critic:{self.unit}:{round_no}")
        res = self.eng.run_agent(spec)
        if not res.ok:
            self.eng.ledger.emit("critique.round", phase=self.phase, unit=self.unit, round=round_no,
                                 summary="critic failed: " + truncate("; ".join(res.errors), 160), needs_human=True)
            return False
        data = read_yaml(out, {}) or {}
        for raw in data.get("findings") or []:
            self._upsert(raw, round_no, f"critic:{self.eng.cfg.get('agent_runtime.critic_provider')}")
        ruled = set()
        for r in data.get("rulings") or []:
            f = self._find(str(r.get("id")))
            if not f:
                continue
            ruled.add(f["id"])
            note = str(r.get("note", ""))
            kind = r["ruling"]
            if kind == "verified":
                f["status"] = "verified"
                f["resolution"] = {"by": "producer", "round": round_no, "verified_by": "critic", "note": note}
            elif kind == "reopen":
                f["status"] = "open"
                f["suggested_fix"] = (f.get("suggested_fix", "") + f" | critic round {round_no}: {note}").strip(" |")
            elif kind == "dispute-upheld":
                f["status"] = "dispute-upheld"
                f["dispute"] = {**(f.get("dispute") or {"argument": "", "evidence": []}), "resolved_by": "critic"}
            else:
                f["status"] = "open"
                f["suggested_fix"] = (f.get("suggested_fix", "") + f" | dispute rejected: {note}").strip(" |")
        for f in pending:  # critic ran and did not object -> verified
            if f["id"] not in ruled and f["status"] in ("fixed",) and not f["raised_by"].startswith("check:"):
                f["status"] = "verified"
                f["resolution"] = {"by": "producer", "round": round_no, "verified_by": "critic (no objection)"}
        self.save()
        return True

    # ------------------------------------------------------------------ fixer
    def _run_fixer(self, round_no: int, to_fix: list[dict]) -> bool:
        before = self.dir / f"before-round-{round_no + 1}"
        before.mkdir(parents=True, exist_ok=True)
        files = [a for a in self.artifacts if not a.endswith("/")]  # directory artifacts (code trees) rely on git checkpoints instead
        for a in files:
            shutil.copy2(self.eng.ws.root / a, before / Path(a).name)
        notes = self.dir / f"fix-notes-round-{round_no}.yaml"
        notes_rel = self.ws_rel(notes)
        ids = {f["id"] for f in to_fix}

        def check() -> list[str]:
            errs = self.validate_artifact()
            data = read_yaml(notes, None)
            if not isinstance(data, list):
                return errs + [f"{notes_rel} must be a YAML list with one entry per finding"]
            got = {str(e.get("id")): e for e in data if isinstance(e, dict)}
            for fid in ids - set(got):
                errs.append(f"{notes_rel} has no entry for {fid}")
            for fid, e in got.items():
                if e.get("action") not in ("fixed", "disputed"):
                    errs.append(f"{notes_rel}: {fid} action must be fixed or disputed")
            return errs

        spec = AgentSpec(role=self.producer_role, kind="producer", phase=self.phase, unit=self.unit, round=round_no + 1, fresh=True,
                         outputs=[*self.artifacts, notes_rel], validate=check, manual_key=f"fix:{self.unit}:{round_no}",
                         allow_commands=self.fixer_commands,
                         prompt=fixer_task(self.phase, self.unit, round_no, self.artifacts, self._findings_text(to_fix), notes_rel, self.extra))
        res = self.eng.run_agent(spec)
        if not res.ok:
            for a in files:  # fixer failed: restore the last valid artifact
                shutil.copy2(before / Path(a).name, self.eng.ws.root / a)
            return False
        for e in read_yaml(notes, []) or []:
            f = self._find(str(e.get("id")))
            if not f or f["id"] not in ids:
                continue
            f["fix_note"] = str(e.get("note", ""))
            if e["action"] == "disputed" and (not f["raised_by"].startswith("check:") or self.disputable(f)):
                f["status"] = "disputed"
                f["dispute"] = {"argument": str(e.get("note", "")), "evidence": [str(x) for x in (e.get("evidence") or [])]}
            else:
                f["status"] = "fixed"
        self.save()
        return True

    # ------------------------------------------------------------------ driver
    def run(self) -> LoopResult:
        led = self.eng.ledger
        if not self.enabled:
            det = self._sync_deterministic(1)
            blocking = [f for f in det if self.is_blocking(f)]
            return LoopResult("escalated" if blocking else "passed", 1, blocking, "critique disabled; deterministic checks only")
        closed_before = -1
        for round_no in range(1, self.max_rounds + 1):
            self.eng.check_stop()
            det_open = self._sync_deterministic(round_no)
            det_blocking = [f for f in det_open if self.is_blocking(f)]
            critic_ran = False
            if not det_blocking:
                critic_ran = self._run_critic(round_no, det_open)
                if not critic_ran:
                    return self._finish("failed", round_no, "critic could not produce a valid review")
            blocking = [f for f in self.findings if self.is_blocking(f)]
            pending_verify = [f for f in self.findings if f["status"] == "fixed" and f["severity"] in self.blocking]
            closed_now = sum(1 for f in self.findings if f["status"] in CLOSED)
            write_yaml(self.dir / f"round-{round_no}.yaml", {
                "round": round_no, "at": now_iso(), "critic_ran": critic_ran,
                "open_blocking": [f["id"] for f in blocking], "closed_total": closed_now,
                "deterministic_open": [f["id"] for f in det_open]})
            led.emit("critique.round", phase=self.phase, unit=self.unit, round=round_no,
                     summary=f"{len(blocking)} blocking finding(s) open, {closed_now} closed" + ("" if critic_ran else " (critic deferred until checks pass)"))
            if not blocking and not pending_verify:
                return self._finish("passed", round_no)
            if round_no == self.max_rounds:
                return self._finish("escalated", round_no, f"max_rounds ({self.max_rounds}) reached with {len(blocking)} blocking finding(s)")
            if round_no > 1 and closed_now <= closed_before and critic_ran:
                return self._finish("escalated", round_no, "stalled: no finding was closed this round")
            closed_before = closed_now
            to_fix = [f for f in self.findings if f["status"] == "open" and f["severity"] in self.blocking]
            if not to_fix:  # only disputes/fixes awaiting a ruling remain: the next round's critic decides them
                continue
            if not self._run_fixer(round_no, to_fix):
                return self._finish("escalated", round_no, "fixer could not produce a valid revision; previous version restored")
        return self._finish("escalated", self.max_rounds, "rounds exhausted")

    def _finish(self, status: str, rounds: int, reason: str = "") -> LoopResult:
        open_f = [f for f in self.findings if f["status"] not in CLOSED]
        if status == "escalated":
            for f in open_f:
                if f["severity"] in self.blocking:
                    f["status"] = "escalated" if f["status"] != "disputed" else f["status"]
            self.eng.ledger.emit("unit.escalated", phase=self.phase, unit=self.unit, round=rounds, needs_human=True,
                                 summary=truncate(reason, 200), refs=[f["id"] for f in open_f if f["severity"] in self.blocking][:20])
        self.save()
        return LoopResult(status, rounds, open_f, reason)


def phase_key(phase: str) -> str:
    return phase
