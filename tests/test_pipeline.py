import tempfile
import unittest
from pathlib import Path

import yaml

from lmk.cli import CONFIG_TEMPLATE, main as cli_main
from lmk.config import Config
from lmk.engine import Engine
from lmk.gitops import WorkspaceGit
from lmk.pipeline import EXIT, run_pipeline
from lmk.runtimes import ManualAdapter, default_registry
from lmk.schemas import validate
from lmk.state import State
from lmk.workspace import Workspace
from tests import fixture_app
from tests.fakes import FakeAdapter


def make_workspace(tmp: Path, app: Path, provider="fake", critic="fake", extra: str = "") -> Workspace:
    ws = Workspace(tmp / "ws")
    ws.ensure_layout()
    for d in (ws.root / "reports", ws.root / "evidence" / "packs"):
        d.mkdir(parents=True, exist_ok=True)
    (ws.root / "kit.config.yaml").write_text(CONFIG_TEMPLATE.format(
        name="fixture", version="0.1.0", provider=provider, critic=critic, repo_id="fx", path=str(app), snapshot="head") + extra,
        encoding="utf-8")
    WorkspaceGit(ws.root).init()
    return ws


def engine(ws: Workspace, adapter) -> Engine:
    reg = default_registry()
    reg["fake"] = adapter
    return Engine(ws, Config.load(ws.config_file), registry=reg)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.app = fixture_app.build(self.root / "app")

    def tearDown(self):
        self.tmp.cleanup()

    def test_full_run_clean_producer(self):
        ws = make_workspace(self.root, self.app)
        fake = FakeAdapter(flawed=False)
        eng = engine(ws, fake)
        self.assertEqual(run_pipeline(eng, echo=lambda *_: None), EXIT["ok"])
        for p in ("P0-intake", "P1-discovery", "P4-question-pack"):
            self.assertEqual(eng.state.phase(p)["status"], "done", p)
        self.assertTrue((ws.root / "reports/as-is-spec.md").exists())
        self.assertTrue((ws.root / "questions/packs/pack-001.md").exists())
        self.assertTrue((ws.model / "app.yaml").exists())
        # one clean pass: critic ran once per unit and found nothing
        feats = eng.state.units("P1-discovery")
        self.assertTrue(all(u.get("critique") == "passed" for k, u in feats.items() if k.startswith("FEAT-")), feats)
        # computed (not self-reported) confidence replaced the claimed 0.95
        spec = yaml.safe_load((ws.root / "model/features/FEAT-server-action.yaml").read_text(encoding="utf-8"))
        self.assertLess(spec["rules"][0]["confidence"], 0.95)
        self.assertEqual(spec["rules"][0]["confidence_stated"], 0.95)
        self.assertEqual(validate(spec, "spec-model.schema.json"), [])
        # the source snapshot never contains secrets and the app folder is untouched
        self.assertFalse((ws.source_dir("fx") / ".env").exists())
        self.assertEqual(len(list(self.app.glob("*.md"))), 0)

    def test_critique_loop_finds_and_fixes(self):
        ws = make_workspace(self.root, self.app)
        fake = FakeAdapter(flawed=True)
        eng = engine(ws, fake)
        self.assertEqual(run_pipeline(eng, until="P1", echo=lambda *_: None), EXIT["ok"])
        # inventory: dropped entry point -> D4 finding -> fixer restored it -> verified
        inv_findings = yaml.safe_load((ws.critique / "P1-discovery/inventory/findings.yaml").read_text(encoding="utf-8"))
        self.assertTrue(any(f["criterion"] == "D4" and f["status"] == "verified" for f in inv_findings), inv_findings)
        inv = yaml.safe_load((ws.root / "model/feature-inventory.yaml").read_text(encoding="utf-8"))
        self.assertIn("EP-fx:api:GET:/api/health", [e for f in inv["features"] for e in f["entry_points"]])
        # feature: unresolved evidence (D1, deterministic) and overstated claim (D3, critic) both closed
        findings = yaml.safe_load((ws.critique / "P1-discovery/FEAT-server-action/findings.yaml").read_text(encoding="utf-8"))
        crit = {f["criterion"]: f["status"] for f in findings}
        self.assertEqual(crit.get("D1"), "verified", findings)
        self.assertEqual(crit.get("D3"), "verified", findings)
        self.assertGreaterEqual(eng.state.unit("P1-discovery", "FEAT-server-action")["rounds"], 2)
        # every finding validates against the published schema
        from lmk.schemas import validate as v
        for f in findings:
            self.assertEqual(v(f, "critique-finding.schema.json"), [], f)
        # ledger recorded the loop
        types = {e["type"] for e in eng.ledger.read()}
        self.assertTrue({"critique.round", "critique.finding", "run.started", "run.finished", "unit.finished", "gate.passed"} <= types)
        for e in eng.ledger.read():
            self.assertEqual(validate_event(e), [], e)

    def test_escalation_when_producer_disputes_forever(self):
        ws = make_workspace(self.root, self.app, extra="\ncritique:\n  max_rounds: 2\n")
        fake = FakeAdapter(flawed=True)
        fake.dispute_next = True
        eng = engine(ws, fake)
        self.assertEqual(run_pipeline(eng, until="P1", echo=lambda *_: None), EXIT["ok"])
        findings = yaml.safe_load((ws.critique / "P1-discovery/FEAT-server-action/findings.yaml").read_text(encoding="utf-8"))
        d3 = [f for f in findings if f["criterion"] == "D3"]
        self.assertTrue(d3)
        self.assertEqual(d3[0]["status"], "escalated")  # out of rounds with a blocking finding -> escalated, not silently dropped
        unit = eng.state.unit("P1-discovery", "FEAT-server-action")
        self.assertEqual((unit["rounds"], unit["critique"]), (2, "escalated"))
        types = [e["type"] for e in eng.ledger.read()]
        self.assertIn("unit.escalated", types)
        # escalated findings turn into candidate questions in P4
        self.assertEqual(run_pipeline(eng, echo=lambda *_: None), EXIT["ok"])
        cands = yaml.safe_load((ws.root / "questions/candidates.yaml").read_text(encoding="utf-8"))["candidates"]
        self.assertTrue(any(c["source"] == "critique-escalation" for c in cands))

    def test_questions_and_answers_make_features_stale(self):
        ws = make_workspace(self.root, self.app)
        eng = engine(ws, FakeAdapter())
        self.assertEqual(run_pipeline(eng, echo=lambda *_: None), EXIT["ok"])
        qs = yaml.safe_load((ws.root / "questions/questions.yaml").read_text(encoding="utf-8"))["questions"]
        self.assertTrue(qs)
        self.assertTrue(all(validate(q, "question.schema.json") == [] for q in qs))
        from lmk.questions import record_answer
        res = record_answer(eng, qs[0]["id"], "B", "change it", "tester")
        self.assertTrue(res["stale_features"])
        self.assertEqual(eng.state.unit("P1-discovery", res["stale_features"][0])["status"], "stale")
        self.assertEqual(eng.state.phase("P1-discovery")["status"], "pending")
        # re-run: stale feature is re-derived (and cites the answered question), answered question is kept
        eng2 = engine(ws, FakeAdapter())
        self.assertEqual(run_pipeline(eng2, echo=lambda *_: None), EXIT["ok"])
        qs2 = yaml.safe_load((ws.root / "questions/questions.yaml").read_text(encoding="utf-8"))["questions"]
        answered = [q for q in qs2 if q.get("answer")]
        self.assertEqual(len(answered), 1)
        self.assertEqual(answered[0]["answer"]["option"], "B")

    def test_manual_runtime_waits_then_resumes(self):
        ws = make_workspace(self.root, self.app, provider="manual", critic="manual")
        eng = engine(ws, FakeAdapter())
        self.assertEqual(run_pipeline(eng, until="P1", echo=lambda *_: None), EXIT["waiting"])
        self.assertEqual(eng.state.phase("P1-discovery")["status"], "waiting")
        prompt = next(ws.runs_dir.glob("RUN-*/prompt.md"))
        self.assertIn("feature inventory", prompt.read_text(encoding="utf-8"))
        # a person (here: the fake) produces the file; the next run accepts it and moves on to the next manual step
        fake = FakeAdapter()
        from lmk.runtimes.base import RunRequest
        text = prompt.read_text(encoding="utf-8")
        import time
        time.sleep(0.05)
        fake.run(RunRequest("x", "feature-cartographer", "P1", "inventory", prompt, ws.root, ws.runs_dir / "x"), lambda *a, **k: None)
        eng2 = engine(ws, FakeAdapter())
        self.assertEqual(run_pipeline(eng2, until="P1", echo=lambda *_: None), EXIT["waiting"])
        self.assertTrue((ws.root / "model/feature-inventory.yaml").exists())
        waiting_on = eng2.state.phase("P1-discovery")["waiting_on"]
        self.assertIn("RUN-", waiting_on)

    def test_scope_guard_restores_source_snapshot(self):
        ws = make_workspace(self.root, self.app)
        eng = engine(ws, FakeAdapter())
        self.assertEqual(run_pipeline(eng, only="P0", echo=lambda *_: None), EXIT["ok"])
        eng.git.checkpoint("snap")
        victim = ws.source_dir("fx") / "src/lib/dal.ts"
        original = victim.read_text(encoding="utf-8")

        class Vandal(FakeAdapter):
            def run(self, req, emit):
                victim.write_text("tampered", encoding="utf-8")
                (req.cwd / "stray.txt").write_text("x")
                return super().run(req, emit)

        eng2 = engine(ws, Vandal())
        from lmk.engine import AgentSpec
        res = eng2.run_agent(AgentSpec(role="doctor", kind="producer", phase="t", unit="t", outputs=[".lmk/smoke/x.txt"], prompt="x"))
        self.assertFalse(res.ok)
        self.assertEqual(victim.read_text(encoding="utf-8"), original)
        self.assertFalse((ws.root / "stray.txt").exists())

    def test_cli_init_status(self):
        ws_dir = self.root / "cli-ws"
        self.assertEqual(cli_main(["init", str(self.app), "--workspace-dir", str(ws_dir), "--name", "fx", "--repo-id", "fx"]), 0)
        self.assertEqual(cli_main(["-w", str(ws_dir), "status"]), 0)
        # refuses to put the workspace inside the app
        self.assertEqual(cli_main(["init", str(self.app), "--workspace-dir", str(self.app / "ws")]), 2)


def validate_event(e):
    e = {**e, "runtime": {**e["runtime"], "provider": "codex"}} if e.get("runtime", {}).get("provider") == "fake" else e
    return validate(e, "run-event.schema.json")


if __name__ == "__main__":
    unittest.main()
