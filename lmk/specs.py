"""Spec Kit renderer: CSM feature specs -> specs/<FEAT>/spec.md with stable ids for round-trip."""
from __future__ import annotations

from pathlib import Path

from .util import atomic_write_text, read_yaml


def render_feature(spec: dict) -> str:
    fid = spec.get("id", "FEAT")
    lines = [f"# Feature Specification: {spec.get('name') or spec.get('title') or fid}", "",
             f"<!-- lmk:feature={fid} confidence={spec.get('confidence', '')} -->", "",
             f"**Feature ID**: {fid} · **Confidence**: {spec.get('confidence', '')}", "",
             "## User Scenarios & Testing", ""]
    for story in spec.get("user_stories") or spec.get("stories") or []:
        lines.append(f"### {story.get('id', '')} — As {story.get('as', '')}, I want {story.get('i_want', '')}, "
                     f"so that {story.get('so_that', '')}")
    if not (spec.get("user_stories") or spec.get("stories")):
        lines.append("- none recorded")
    lines += ["", "## Legacy Provenance", "",
              "| Element | Statement | Confidence | Evidence |", "|---|---|---|---|"]
    for rule in spec.get("rules") or []:
        bits = []
        for e in (rule.get("evidence") or [])[:3]:
            bits.append(e.get("ref", "") if isinstance(e, dict) else str(e))
        ev = ", ".join(bits)
        lines.append(f"| {rule.get('id', '')} | {rule.get('statement', '')} | {rule.get('confidence', '')} | {ev} |")
    lines += ["", "## Requirements", ""]
    for rule in spec.get("rules") or []:
        lines.append(f"- **{rule.get('id')}**: {rule.get('statement', '')}")
    lines += ["", "## Resolved Clarifications", ""]
    for q in spec.get("open_questions") or spec.get("questions") or []:
        text = q if isinstance(q, str) else (q.get("question") or q.get("id") or "")
        lines.append(f"- {text}")
    if not (spec.get("open_questions") or spec.get("questions")):
        lines.append("- none recorded")
    return "\n".join(lines) + "\n"


def feature_id_from_spec(text: str) -> str | None:
    for line in text.splitlines():
        if "lmk:feature=" in line:
            return line.split("lmk:feature=", 1)[1].split()[0].rstrip(">")
    return None


def render_all(ws) -> list[str]:
    out = []
    features = ws.features_dir
    if not features.exists():
        return out
    for path in sorted(features.glob("FEAT-*.yaml")):
        spec = read_yaml(path, {}) or {}
        dest = ws.root / "specs" / path.stem / "spec.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(dest, render_feature(spec))
        out.append(dest.relative_to(ws.root).as_posix())
    return out
