"""Deterministic stand-in for a model runtime, used to test the engine end to end without any model call.

It reads the prompt file like a real agent would and writes plausible, schema-valid outputs. In `flawed` mode the first
attempt of every producer contains a deliberate defect so that the critique loops have something to find and fix.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from lmk.runtimes.base import Adapter, RunRequest, RunResult


def _outputs(prompt: str) -> list[str]:
    section = prompt.split("## Outputs", 1)[1]
    return re.findall(r"^- `([^`]+)`", section, re.M)


def _w(root: Path, rel: str, data) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


class FakeAdapter(Adapter):
    name = "fake"

    def __init__(self, flawed: bool = False):
        self.flawed = flawed
        self.calls: list[tuple[str, str]] = []
        self.dispute_next = False
        self.seen: set = set()

    def available(self):
        return True, "fake"

    # ------------------------------------------------------------------
    def run(self, req: RunRequest, emit) -> RunResult:
        prompt = req.prompt_path.read_text(encoding="utf-8")
        outs = _outputs(prompt)
        root = req.cwd
        is_fix = any("fix-notes-round" in o for o in outs)
        self.calls.append((req.role, "fix" if is_fix else "run"))
        emit("run.message", summary=f"fake {req.role}")
        if req.role == "feature-cartographer":
            (self._fix_inventory if is_fix else self._inventory)(root, prompt, outs)
        elif req.role == "spec-synthesizer":
            (self._fix_feature if is_fix else self._feature)(root, prompt, outs)
        elif req.role == "critic":
            self._critic(root, prompt, outs)
        elif req.role == "question-broker":
            (self._fix_questions if is_fix else self._questions)(root, prompt, outs)
        elif req.role == "doctor":
            (root / outs[0]).parent.mkdir(parents=True, exist_ok=True)
            (root / outs[0]).write_text("OK", encoding="utf-8")
        else:
            return RunResult(status="error", error=f"fake has no behaviour for role {req.role}")
        return RunResult(status="finished", exit_code=0, final_text="DONE", usage={"input_tokens": 10, "output_tokens": 5})

    # ------------------------------------------------------------------ inventory
    def _inventory(self, root: Path, prompt: str, outs: list[str]) -> None:
        digest = (root / "evidence/reports/entry-point-digest.md").read_text(encoding="utf-8")
        eps = re.findall(r"^### (EP-\S+)  \((\w+)\)", digest, re.M)
        by_kind: dict[str, list[str]] = {}
        for ep, kind in eps:
            by_kind.setdefault(kind, []).append(ep)
        feats = []
        for kind, ids in by_kind.items():
            if self.flawed and kind == "http_endpoint":
                self.dropped = ids[-1]
                ids = ids[:-1]
            feats.append({"id": f"FEAT-{kind.replace('_', '-')}", "name": f"{kind.replace('_', ' ').title()} capability",
                          "description": "Fake. Two sentences.", "capability": "Fake", "actors": ["Admin"], "entry_points": ids,
                          "entities": [], "read_only": False})
        _w(root, outs[0], {"features": feats})

    def _fix_inventory(self, root: Path, prompt: str, outs: list[str]) -> None:
        inv = yaml.safe_load((root / "model/feature-inventory.yaml").read_text(encoding="utf-8"))
        digest = (root / "evidence/reports/entry-point-digest.md").read_text(encoding="utf-8")
        all_eps = re.findall(r"^### (EP-\S+)  \(", digest, re.M)
        have = {e for f in inv["features"] for e in f["entry_points"]}
        for f in inv["features"]:
            if f["id"] == "FEAT-http-endpoint":
                f["entry_points"] += [e for e in all_eps if e not in have and "api:" in e]
        _w(root, "model/feature-inventory.yaml", inv)
        self._notes(root, prompt, outs)

    # ------------------------------------------------------------------ features
    def _feature(self, root: Path, prompt: str, outs: list[str]) -> None:
        fid = re.search(r"FEAT-[a-z0-9-]+", outs[0]).group(0)
        pack = (root / f"evidence/packs/{fid}.md").read_text(encoding="utf-8")
        slug = fid.removeprefix("FEAT-")
        eps = re.findall(r"^### (EP-\S+)  \(", pack, re.M)
        files = re.findall(r"^- file: (.+?):(\d+)-(\d+)$", pack, re.M)
        repo = eps[0].split(":")[0].removeprefix("EP-")
        rules = []
        for i, (path, a, b) in enumerate(files, 1):
            end = min(int(b), int(a) + 2)
            ref = f"EVD-{repo}:{path}:{a}-{end}"
            if self.flawed and i == 1:
                ref = f"EVD-{repo}:{path}:9000-9005"  # unresolvable -> D1
            rules.append({"id": f"BR-{slug}-{i}", "kind": "workflow", "statement": f"WHEN entry point {i} is used THEN it behaves as coded",
                          "confidence": 0.95, "evidence": [ref]})
        spec = {"id": fid, "name": fid, "description": "fake", "capability": "Fake", "status": "as-is", "confidence": 0.9,
                "actors": ["Admin"], "entry_points": eps, "entities": [], "rules": rules,
                "acceptance": [{"id": f"AC-{slug}-1", "given": "g", "when": "w", "then": "t"}],
                "ambiguities": [{"id": f"AMB-{slug}-1", "statement": "Is this intended?", "why_it_matters": "behaviour may be a bug",
                                 "category": "business-rule", "evidence": [rules[0]["evidence"][0].replace("9000-9005", "1-2")],
                                 "suggested_options": ["Keep", "Change"], "suggested_default": "Keep"}]}
        _w(root, outs[0], spec)

    def _fix_feature(self, root: Path, prompt: str, outs: list[str]) -> None:
        path = next(o for o in outs if o.startswith("model/features/"))
        spec = yaml.safe_load((root / path).read_text(encoding="utf-8"))
        for r in spec["rules"]:
            r["evidence"] = [e.replace("9000-9005", "1-2") for e in r["evidence"]]
        _w(root, path, spec)
        self._notes(root, prompt, outs)

    # ------------------------------------------------------------------ critic
    def _critic(self, root: Path, prompt: str, outs: list[str]) -> None:
        prior = sorted(set(re.findall(r"\*\*(CRT-\d+)\*\*", prompt)))
        data: dict = {"verdict": "pass", "findings": [], "rulings": [{"id": p, "ruling": "verified", "note": "looks right"} for p in prior]}
        unit = re.search(r"unit `([^`]+)`", prompt).group(1)
        first_for_unit = (unit, "critic") not in self.seen
        self.seen.add((unit, "critic"))
        if self.flawed and first_for_unit and unit.startswith("FEAT-"):
            rule = f"BR-{unit.removeprefix('FEAT-')}-1"
            data["verdict"] = "fail"
            data["findings"] = [{"criterion": "D3", "target": [rule], "severity": "major", "statement": "Overstated: says 'always'.",
                                 "evidence": [{"ref": "check:reread", "summary": "only one path"}], "suggested_fix": "Qualify the claim."}]
        _w(root, outs[0], data)

    # ------------------------------------------------------------------ questions
    def _questions(self, root: Path, prompt: str, outs: list[str]) -> None:
        cands = yaml.safe_load((root / "questions/candidates.yaml").read_text(encoding="utf-8"))["candidates"]
        taken = [int(x) for x in re.findall(r"Q-(\d+)\.\.Q-(\d+)", prompt)[0]] if re.search(r"Q-1\.\.Q-\d+", prompt) else [0, 0]
        n = taken[-1]
        qs = []
        for c in cands:
            n += 1
            qs.append({"id": f"Q-{n}", "category": c["category"], "sme_role": "business", "capability": c["capability"],
                       "question": f"Is this behaviour intended? {c['statement'][:60]}", "context": "ctx",
                       "options": [{"id": "A", "label": "Keep current behaviour", "consequence": "no change"},
                                   {"id": "B", "label": "Change it", "consequence": "build differs"}],
                       "default": {"option": "A", "rationale": "parity", "confidence": 0.4},
                       "evidence": [{"ref": (c["evidence"] or ["check:none"])[0], "summary": "see code"}], "impact": "high",
                       "blast_radius": {"features": [c["feature"]], "rules": []}, "auto_resolution": {"probes_run": ["read"], "result": "inconclusive"},
                       "from_candidates": [c["id"]], "raised_by": "question-broker/P4", "status": "open"})
        _w(root, outs[0], {"questions": qs, "auto_resolved": []})

    def _fix_questions(self, root: Path, prompt: str, outs: list[str]) -> None:
        self._notes(root, prompt, outs)

    # ------------------------------------------------------------------ shared
    def _notes(self, root: Path, prompt: str, outs: list[str]) -> None:
        notes = next(o for o in outs if "fix-notes-round" in o)
        ids = sorted(set(re.findall(r"\*\*(CRT-\d+)\*\*", prompt)))
        action = "disputed" if self.dispute_next else "fixed"
        _w(root, notes, [{"id": i, "action": action, "note": "handled"} for i in ids])
