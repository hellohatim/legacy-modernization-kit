"""P4 - Question pack: candidates from discovery -> question broker (+critique) -> deterministic triage -> SME pack."""
from __future__ import annotations

from ..critique import CritiqueLoop
from ..engine import AgentSpec, Engine
from ..prompts import question_task
from ..questions import CANDIDATES, DRAFT, FINAL, load_final, triage, write_pack
from ..schemas import validate
from ..util import now_iso, read_yaml, write_yaml
from .common import P1, P4, answered_questions, load_feature, load_inventory

import re


def unit_status(eng: Engine, unit: str) -> str:
    return eng.state.unit(P4, unit).get("status", "pending")


def collect_candidates(eng: Engine) -> list[dict]:
    ws = eng.ws
    floor = float(eng.cfg.get("discovery.question_floor", 0.5))
    covered: set[str] = set()
    for q in answered_questions(ws):
        covered.update(q.get("from_candidates") or [])
    out: list[dict] = []
    for f in load_inventory(ws).get("features", []):
        spec = load_feature(ws, f["id"]) or {}
        for a in spec.get("ambiguities") or []:
            out.append({"id": a["id"], "source": "ambiguity", "feature": f["id"], "capability": f["name"], "statement": a["statement"],
                        "why_it_matters": a.get("why_it_matters", ""), "category": a.get("category", "business-rule"),
                        "evidence": a.get("evidence", []), "suggested_options": a.get("suggested_options", []),
                        "suggested_default": a.get("suggested_default", "")})
        for r in spec.get("rules") or []:
            if r.get("confidence", 1) < floor or r.get("contradicted_by"):
                out.append({"id": f"LCR-{r['id']}", "source": "low-confidence-rule" if r.get("confidence", 1) < floor else "contradiction",
                            "feature": f["id"], "capability": f["name"], "statement": r["statement"],
                            "why_it_matters": f"Computed confidence {r.get('confidence')} is below the question floor {floor}." if r.get("confidence", 1) < floor
                            else "Other evidence contradicts this rule.", "category": "business-rule", "evidence": r.get("evidence", []),
                            "suggested_options": [], "suggested_default": "Keep current behaviour"})
        findings = read_yaml(ws.critique / P1 / f["id"] / "findings.yaml", []) or []
        for fd in findings:
            if fd["status"] == "escalated":
                out.append({"id": f"ESC-{fd['id']}", "source": "critique-escalation", "feature": f["id"], "capability": f["name"],
                            "statement": fd["statement"], "why_it_matters": "The critique loop could not resolve this within its round budget.",
                            "category": "business-rule", "evidence": [e["ref"] for e in fd["evidence"] if e["ref"].startswith("EVD-")],
                            "suggested_options": [], "suggested_default": "Keep current behaviour"})
    return [c for c in out if c["id"] not in covered]


def validate_draft(eng: Engine, candidates: list[dict]) -> list[str]:
    data = read_yaml(eng.ws.root / DRAFT, None)
    if not isinstance(data, dict) or not isinstance(data.get("questions", []), list):
        return [f"{DRAFT} must be a YAML mapping with a `questions` list"]
    errs: list[str] = []
    ids, cand_ids = [], {c["id"] for c in candidates}
    seen: set[str] = set()
    for i, q in enumerate(data.get("questions") or []):
        for e in validate(q, "question.schema.json")[:4]:
            errs.append(f"questions[{i}] ({q.get('id') if isinstance(q, dict) else '?'}): {e}")
        if isinstance(q, dict):
            ids.append(q.get("id"))
            fc = q.get("from_candidates") or []
            if not fc:
                errs.append(f"questions[{i}] lacks from_candidates")
            seen.update(fc)
            for c in fc:
                if c not in cand_ids:
                    errs.append(f"questions[{i}] references unknown candidate {c}")
    for a in data.get("auto_resolved") or []:
        if isinstance(a, dict):
            seen.add(a.get("candidate"))
    if len(ids) != len(set(ids)):
        errs.append("duplicate question ids")
    missing = sorted(cand_ids - seen)
    if missing:
        errs.append(f"candidates not accounted for (turn into a question, merge, or list under auto_resolved): {missing[:12]}")
    return errs[:15]


def draft_findings(eng: Engine, candidates: list[dict]) -> list[dict]:
    data = read_yaml(eng.ws.root / DRAFT, {}) or {}
    always = set(eng.cfg.get("questions.always_ask", []) or [])
    out: list[dict] = []
    for q in data.get("questions") or []:
        for e in validate(q, "question.schema.json")[:3]:
            out.append({"criterion": "Q1", "target": [str(q.get("id"))], "statement": f"Question does not validate: {e}",
                        "evidence": [{"ref": "check:question-schema", "summary": e}], "suggested_fix": "Complete the missing fields."})
    asked = {c for q in data.get("questions") or [] for c in q.get("from_candidates") or []}
    for c in candidates:
        if c["category"] in always and c["id"] not in asked:
            out.append({"criterion": "Q6", "target": [c["id"]],
                        "statement": f"Candidate {c['id']} has an always-ask category ({c['category']}) but is not asked as a question.",
                        "evidence": [{"ref": "check:always-ask", "summary": c["statement"][:120]}],
                        "suggested_fix": "Raise it as a question (always-ask categories may not be auto-resolved or defaulted silently)."})
    return out


def run(eng: Engine) -> None:
    ws = eng.ws
    if unit_status(eng, "candidates") != "done" or eng.state.unit(P4, "finalize").get("status") == "stale":
        eng.unit_started(P4, "candidates")
        cands = collect_candidates(eng)
        write_yaml(ws.root / CANDIDATES, {"generated": now_iso(), "candidates": cands})
        eng.unit_done(P4, "candidates", summary=f"{len(cands)} candidate(s) collected", count=len(cands))
        eng.state.set_unit(P4, "compose", "pending")
    cands = (read_yaml(ws.root / CANDIDATES, {}) or {}).get("candidates", [])

    if cands and unit_status(eng, "compose") != "done":
        eng.unit_started(P4, "compose")
        existing = load_final(eng)["questions"]
        n_taken = max([int(re.sub(r"\D", "", q["id"]) or 0) for q in existing] + [0])
        ans = answered_questions(ws)
        ans_text = ""
        if ans:
            ans_text = (f"\n### Already answered by SMEs (do not re-ask)\nIds Q-1..Q-{n_taken} are taken - number new questions from Q-{n_taken + 1}.\n"
                        + "\n".join(f"- {q['id']}: {q['question']} -> {q['answer'].get('option')}" for q in ans) + "\n")
        validate_fn = lambda: validate_draft(eng, cands)  # noqa: E731
        res = eng.run_agent(AgentSpec(role="question-broker", kind="producer", phase=P4, unit="compose", outputs=[DRAFT], validate=validate_fn,
                                      prompt=question_task(CANDIDATES, "model/features/", list(eng.cfg.get("questions.always_ask", []) or []), DRAFT, ans_text)))
        if not res.ok:
            eng.state.set_unit(P4, "compose", "failed", error="; ".join(res.errors)[:300])
            raise RuntimeError(f"question broker failed: {'; '.join(res.errors)[:200]}")
        loop = CritiqueLoop(eng, P4, "P4-question-pack", "compose", [DRAFT], "question-broker", ["Q1", "Q2", "Q3", "Q4", "Q5", "Q6"],
                            det_check=lambda: draft_findings(eng, cands), validate_artifact=validate_fn,
                            extra_context=f"\nThe candidate list the broker worked from is `{CANDIDATES}`; feature specs are in `model/features/`.\n")
        r = loop.run()
        eng.unit_done(P4, "compose", critique=r.status, rounds=r.rounds, open_findings=len(r.open_findings),
                      summary=f"questions drafted; critique {r.status} after {r.rounds} round(s)")

    eng.unit_started(P4, "finalize")
    prior = load_final(eng)["questions"]
    keep = [q for q in prior if q.get("answer")]
    draft = (read_yaml(ws.root / DRAFT, {}) or {}) if cands else {}
    kept_ids = {q["id"] for q in keep}
    new = [q for q in draft.get("questions", []) if q["id"] not in kept_ids]
    questions = sorted([*keep, *new], key=lambda q: int(re.sub(r"\D", "", q["id"]) or 0))
    triage(eng, questions)
    data = {"generated": now_iso(), "questions": questions, "auto_resolved": draft.get("auto_resolved", [])}
    write_pack(eng, data)
    pending = sum(1 for q in questions if q["status"] == "in-pack")
    accepted = sum(1 for q in questions if q["status"] == "default-accepted")
    eng.unit_done(P4, "finalize", summary=f"{len(questions)} questions: {pending} for SMEs, {accepted} defaulted, "
                                         f"{len(data['auto_resolved'])} auto-resolved from code", pending=pending)
    eng.checkpoint("P4 question pack")
