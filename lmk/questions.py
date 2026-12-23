"""Question store: triage (docs/05), pack rendering, and recording SME answers."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .engine import Engine
from .phases.common import P1, P4, log2p1
from .util import atomic_write_text, now_iso, read_yaml, truncate, write_yaml

IMPACT_W = {"blocking": 4, "high": 3, "medium": 2, "low": 1}
FINAL = "questions/questions.yaml"
DRAFT = "questions/draft.yaml"
CANDIDATES = "questions/candidates.yaml"


def load_final(eng: Engine) -> dict:
    return read_yaml(eng.ws.root / FINAL, {}) or {"questions": [], "auto_resolved": []}


def triage(eng: Engine, questions: list[dict]) -> None:
    threshold = float(eng.cfg.get("questions.escalation_threshold", 1.5))
    always = set(eng.cfg.get("questions.always_ask", []) or [])
    for q in questions:
        if q.get("answer"):
            continue
        br = q.get("blast_radius") or {}
        blast = len(br.get("features") or []) + len(br.get("rules") or [])
        conf = float((q.get("default") or {}).get("confidence", 0.5))
        q["priority_score"] = round(IMPACT_W.get(q.get("impact", "medium"), 2) * (1 - conf) * log2p1(blast), 2)
        escalate = q["priority_score"] >= threshold or q.get("category") in always or q.get("impact") == "blocking"
        q["status"] = "in-pack" if escalate else "default-accepted"
        if escalate:
            q["pack"] = "pack-001"


def render_pack(eng: Engine, questions: list[dict]) -> tuple[str, str, list[dict]]:
    minutes = int(eng.cfg.get("questions.minutes_per_question", 2))
    inpack = [q for q in questions if q["status"] in ("in-pack", "answered", "default-confirmed", "default-overturned")]
    pending = [q for q in inpack if q["status"] == "in-pack"]
    accepted = [q for q in questions if q["status"] == "default-accepted"]
    L = [f"# Question pack 001 - {eng.engagement}", "",
         f"Generated {now_iso()}. **{len(pending)} question(s) need an answer** (about {len(pending) * minutes} minutes); "
         f"{len(accepted)} lower-impact question(s) were resolved with a default (see `assumptions-log.md`).", "",
         "How to answer: `lmk answer Q-1 --option A [--comment \"...\"]`, or fill in `answers.yaml` in this folder and run "
         "`lmk answer --file questions/packs/answers.yaml`. Unanswered questions keep their default at the deadline.", ""]
    by_role: dict[str, list[dict]] = {}
    for q in inpack:
        by_role.setdefault(q.get("sme_role", "business"), []).append(q)
    for role, qs in sorted(by_role.items()):
        L += [f"## For: {role} ({len(qs)})", ""]
        for cap in sorted({q.get("capability", "General") for q in qs}):
            L += [f"### {cap}", ""]
            for q in [x for x in qs if x.get("capability", "General") == cap]:
                L += [f"#### {q['id']} - {q['question']}", "", f"_Impact: {q['impact']} | Category: {q['category']} | Priority score: {q.get('priority_score')}"
                      + (f" | Status: {q['status']}" if q["status"] != "in-pack" else "") + "_", ""]
                if q.get("context"):
                    L += [q["context"], ""]
                L += ["| Option | What it means | Consequence if chosen |", "|---|---|---|"]
                for o in q["options"]:
                    star = " **(default)**" if o["id"] == q["default"]["option"] else ""
                    L.append(f"| **{o['id']}** {o['label']}{star} | | {o.get('consequence', '')} |")
                L += ["", f"Default: **{q['default']['option']}** - {q['default']['rationale']} (confidence {q['default']['confidence']})", ""]
                if q.get("evidence"):
                    L += ["Evidence: " + "; ".join(f"{e['summary']} (`{e['ref']}`)" for e in q["evidence"][:3]), ""]
                if q.get("answer"):
                    L += [f"**Answered:** option {q['answer'].get('option')} {q['answer'].get('comment', '')}", ""]
    ass = ["# Assumptions log - defaults accepted without asking", "",
           "Each item was judged low enough in impact (or high enough in default confidence) to proceed on the default. Overturn any of them "
           "with `lmk answer Q-n --option X`.", ""]
    for q in accepted:
        ass += [f"- **{q['id']}** {q['question']} -> default **{q['default']['option']}**: {q['default']['rationale']} "
                f"(score {q.get('priority_score')}, confidence {q['default']['confidence']})"]
    template = [{"id": q["id"], "option": "", "comment": ""} for q in pending]
    return "\n".join(L), "\n".join(ass), template


def write_pack(eng: Engine, data: dict) -> None:
    pack, ass, template = render_pack(eng, data["questions"])
    d = eng.ws.questions / "packs"
    atomic_write_text(d / "pack-001.md", pack)
    atomic_write_text(d / "assumptions-log.md", ass)
    write_yaml(d / "answers.yaml", template)
    write_yaml(eng.ws.root / FINAL, data)


def record_answer(eng: Engine, qid: str, option: str, comment: str = "", by: str = "cli-user") -> dict:
    data = load_final(eng)
    q = next((x for x in data["questions"] if x["id"] == qid), None)
    if not q:
        raise KeyError(f"unknown question {qid}")
    if option not in {o["id"] for o in q["options"]}:
        raise ValueError(f"option {option} is not one of {[o['id'] for o in q['options']]}")
    q["answer"] = {"option": option, "comment": comment, "answered_by": by, "answered_at": now_iso()}
    q["status"] = "default-confirmed" if option == q["default"]["option"] else "default-overturned"
    write_yaml(eng.ws.root / FINAL, data)
    stale = []
    for fid in (q.get("blast_radius") or {}).get("features", []):
        if eng.state.unit(P1, fid).get("status") in ("done", "parked"):
            eng.state.set_unit(P1, fid, "stale", reason=f"answer to {qid}")
            stale.append(fid)
    if stale:
        eng.state.set_unit(P1, "rollup", "stale")
        eng.state.set_phase(P1, "pending")
    eng.state.set_unit(P4, "finalize", "stale")
    eng.state.set_phase(P4, "pending")
    eng.ledger.emit("question.answered", unit=qid, summary=f"{qid} -> {option} ({q['status']})", refs=[qid, *stale])
    write_pack(eng, data)
    return {"question": q, "stale_features": stale}
