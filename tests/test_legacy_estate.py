"""Java Struts + Angular harvest, Datadog ingest, CSM, React/NestJS scaffold, SDK adapters, parity e2e."""
import json
import tempfile
import unittest
from pathlib import Path

import yaml

from fastapi.testclient import TestClient

from lmk import ops
from lmk.api import create_app
from lmk.harvest.graph import build_graph, detect_packs, load_files
from lmk.harvest.source import snapshot_repo
from lmk.parity import replay_against
from lmk.pipeline import EXIT, run_pipeline
from lmk.runtimes import default_registry
from tests import fixture_legacy_estate
from tests.fakes import FakeAdapter
from tests.http_apps import HttpApp
from tests.test_pipeline import engine, make_workspace

DATADOG = Path(__file__).resolve().parent / "fixtures" / "datadog"


class LegacyHarvest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = fixture_legacy_estate.build(Path(cls.tmp.name) / "estate")
        cls.snap = Path(cls.tmp.name) / "snap"
        snapshot_repo({"id": "loan", "path": str(cls.app)}, cls.snap, "head")
        cls.graph = Path(cls.tmp.name) / "graph"
        cls.files = load_files(cls.snap)
        cls.packs = detect_packs(cls.files)
        cls.summary = build_graph("loan", cls.snap, cls.graph)
        cls.eps = {e["id"]: e for e in json.loads((cls.graph / "entry_points.json").read_text(encoding="utf-8"))}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_detects_struts_and_angular(self):
        self.assertIn("java-struts", self.packs)
        self.assertIn("angular", self.packs)

    def test_struts_actions_and_jsp(self):
        self.assertTrue(any(i.startswith("EP-loan:struts:/loans") or i == "EP-loan:struts:/loans" for i in self.eps))
        self.assertIn("EP-loan:action:ListLoansAction", self.eps)
        self.assertTrue(any("jsp" in i for i in self.eps))
        ents = json.loads((self.graph / "entities.json").read_text(encoding="utf-8"))
        self.assertIn("Loan", {e["name"] for e in ents["entities"]})

    def test_angular_routes_and_http(self):
        self.assertTrue(any("ngroute:/loans" in i or i.endswith("ngroute:/loans") for i in self.eps))
        self.assertTrue(any("nghttp:/api/v1/loans" in i for i in self.eps))
        self.assertTrue(any("legacy-loans" in i for i in self.eps))


class SdkAdapters(unittest.TestCase):
    def test_sdk_providers_are_registered(self):
        reg = default_registry()
        self.assertIn("claude-agent-sdk", reg)
        self.assertIn("copilot-sdk", reg)
        ok, detail = reg["claude-agent-sdk"].available()
        self.assertIsInstance(ok, bool)
        self.assertTrue(detail)
        ok, detail = reg["copilot-sdk"].available()
        self.assertIsInstance(ok, bool)
        self.assertTrue(detail)


class EstatePipeline(unittest.TestCase):
    def test_p0_p1_csm_stack_datadog_and_console(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = fixture_legacy_estate.build(root / "estate")
            ws = make_workspace(root, app)
            cfg = yaml.safe_load(ws.config_file.read_text(encoding="utf-8"))
            cfg.setdefault("sources", {})["observability"] = [{"kind": "datadog", "fixture": str(DATADOG)}]
            ws.config_file.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
            eng = engine(ws, FakeAdapter())
            self.assertEqual(run_pipeline(eng, until="P1", echo=lambda *_: None), EXIT["ok"])
            self.assertTrue((ws.evidence / "raw" / "datadog" / "traces.json").exists())
            graph = ops.graph_summary(ws)
            self.assertGreater(graph["nodes"], 0)
            self.assertTrue(graph["estate"].get("attached"))
            seed = json.loads(json.dumps(ops.csm_build(ws)))
            self.assertGreaterEqual(seed["count"], 1)
            self.assertTrue(list((ws.root / "model/features").glob("FEAT-*.yaml")))
            stack = ops.stack_generate(ws)
            self.assertTrue(Path(stack["target"], "apps/api/src/legacy.controller.ts").exists())
            self.assertTrue(Path(stack["target"], "apps/web/src/App.tsx").exists())
            client = TestClient(create_app(ws.root))
            self.assertEqual(client.get("/").status_code, 200)
            self.assertIn("LMK console", client.get("/").text)
            self.assertEqual(client.get("/v1/engagements/fixture/graph").status_code, 200)
            self.assertEqual(client.get("/v1/engagements/fixture/status").status_code, 200)
            self.assertEqual(client.post("/v1/engagements/fixture/harvest").status_code, 200)
            self.assertEqual(client.post("/v1/engagements/fixture/csm/build").status_code, 200)
            self.assertEqual(client.post("/v1/engagements/fixture/stack/generate").status_code, 200)


class ParityE2E(unittest.TestCase):
    def test_legacy_oracle_replays_on_target(self):
        legacy = HttpApp("legacy").start()
        target = HttpApp("nest").start()
        try:
            scenarios = [
                {"id": "SCN-loans-1", "request": {"method": "GET", "path": "/api/v1/loans", "auth": "none"},
                 "compare": "shape", "expect": {"status": 200}, "ignore": ["body.source"]},
                {"id": "SCN-loans-2", "request": {"method": "GET", "path": "/health", "auth": "none"},
                 "compare": "status", "expect": {"status": 200}},
            ]
            report = replay_against(legacy.base_url, target.base_url, scenarios)
            self.assertEqual(report["failed"], 0, report)
            self.assertEqual(report["passed"], 2)
        finally:
            legacy.stop()
            target.stop()


if __name__ == "__main__":
    unittest.main()
