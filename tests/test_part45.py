"""Parts 4 and 5: k8s-job local worker, vault refs, pause, P10, specs, search, console."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from lmk import ops
from lmk.api import create_app
from lmk.cli import main as cli_main
from lmk.mcp_server import handle
from lmk.pipeline import EXIT, run_pipeline
from lmk.secret_refs import SecretError, resolve_secret
from lmk.specs import render_all
from lmk.vectors import search
from tests import fixture_app
from tests.fakes import FakeAdapter
from tests.test_pipeline import engine, make_workspace


class VaultAndPause(unittest.TestCase):
    def test_vault_file_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "lmk" / "db"
            secret.parent.mkdir(parents=True)
            secret.write_text(json.dumps({"dsn": "postgresql://x"}), encoding="utf-8")
            os.environ["LMK_VAULT_DIR"] = tmp
            try:
                self.assertEqual(resolve_secret("vault://lmk/db#dsn"), "postgresql://x")
            finally:
                os.environ.pop("LMK_VAULT_DIR", None)

    def test_vault_without_store_is_clear(self):
        os.environ.pop("LMK_VAULT_DIR", None)
        os.environ.pop("VAULT_ADDR", None)
        with self.assertRaises(SecretError):
            resolve_secret("vault://lmk/db")

    def test_pause_blocks_run_until_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            self.assertTrue(ops.pause(ws)["paused"])
            self.assertTrue(ops.status(ws)["paused"])
            self.assertEqual(run_pipeline(engine(ws, FakeAdapter()), echo=lambda *_: None), EXIT["stopped"])
            ops.resume(ws)
            self.assertFalse(ops.status(ws)["paused"])
            self.assertEqual(run_pipeline(engine(ws, FakeAdapter()), until="P0", echo=lambda *_: None), EXIT["ok"])


class SpecsSearchP10(unittest.TestCase):
    def test_render_search_and_incident_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            self.assertEqual(run_pipeline(engine(ws, FakeAdapter()), echo=lambda *_: None), EXIT["ok"])
            written = render_all(ws)
            self.assertTrue(written)
            self.assertTrue((ws.root / written[0]).exists())
            hits = search(ws, "FEAT")
            self.assertIsInstance(hits, list)
            st = ops.status(ws)
            p10 = next(p for p in st["phases"] if p["id"] == "P10-operate")
            self.assertEqual(p10["status"], "skipped")
            ops.incident_file(ws, "INC-001", "server action failed", "FEAT-server-action")
            ops.retry(ws, "P10")
            self.assertEqual(run_pipeline(engine(ws, FakeAdapter()), only="P10", echo=lambda *_: None), EXIT["ok"])
            self.assertTrue((ws.root / "parity" / "scenarios" / "SCN-INC-001.yaml").exists())


class K8sLocalWorker(unittest.TestCase):
    def test_fixture_discovery_runs_through_the_local_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            text = ws.config_file.read_text(encoding="utf-8")
            text = text.replace("  mode: local\n", "  mode: local\n  worker_dispatcher: k8s-job\n  k8s_mode: local\n")
            ws.config_file.write_text(text, encoding="utf-8")
            eng = engine(ws, FakeAdapter())
            self.assertEqual(eng.dispatcher.name, "k8s-job")
            self.assertEqual(run_pipeline(eng, until="P1", echo=lambda *_: None), EXIT["ok"])
            self.assertEqual(eng.state.phase("P1-discovery")["status"], "done")


class ConsoleAndMcp(unittest.TestCase):
    def test_console_and_pause_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            app = create_app(ws.root)
            client = TestClient(app)
            page = client.get("/")
            self.assertEqual(page.status_code, 200)
            self.assertIn("LMK console", page.text)
            paused = client.post(f"/v1/engagements/fixture/pause")
            self.assertEqual(paused.status_code, 200, paused.text)
            self.assertTrue(client.get("/v1/engagements/fixture/status").json()["paused"])
            client.post(f"/v1/engagements/fixture/resume")
            self.assertFalse(client.get("/v1/engagements/fixture/status").json()["paused"])

    def test_cli_pause_and_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            self.assertEqual(cli_main(["-w", str(ws.root), "pause"]), 0)
            self.assertEqual(cli_main(["-w", str(ws.root), "resume"]), 0)
            self.assertEqual(cli_main(["-w", str(ws.root), "units"]), 0)

    def test_mcp_lists_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            from io import StringIO
            import sys
            buf = StringIO()
            old = sys.stdout
            sys.stdout = buf
            try:
                handle(ws, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            finally:
                sys.stdout = old
            body = json.loads(buf.getvalue())
            names = {t["name"] for t in body["result"]["tools"]}
            self.assertEqual(names, {"lmk_search", "lmk_status", "lmk_graph"})


if __name__ == "__main__":
    unittest.main()
