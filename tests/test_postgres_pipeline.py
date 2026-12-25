"""The whole pipeline on the Postgres backend gives the same outcome as on the file backend."""
import json
import tempfile
import unittest
import uuid
from pathlib import Path

from lmk import ops
from lmk.backend import FileBackend
from lmk.pipeline import EXIT, run_pipeline
from lmk.questions import load_final
from tests import fixture_app
from tests.fakes import FakeAdapter
from tests.test_backend import PG_DSN, pg_available
from tests.test_pipeline import engine, make_workspace


def postgres_workspace(root: Path):
    ws = make_workspace(root, fixture_app.build(root / "app"))
    cfg = ws.config_file.read_text(encoding="utf-8")
    cfg = cfg.replace("name: fixture", f"name: pg-{uuid.uuid4().hex[:10]}")
    cfg = cfg.replace("  mode: local\n", f"  mode: self-hosted\n  workflow_backend: postgres\n  state_db: {PG_DSN}\n")
    ws.config_file.write_text(cfg, encoding="utf-8")
    return ws


def outcome(eng) -> dict:
    data = eng.state.data
    return {"phases": {p: v["status"] for p, v in data["phases"].items()},
            "units": {p: {u: (v.get("status"), v.get("critique"), v.get("rounds")) for u, v in units.items()}
                      for p, units in data["units"].items()},
            "counters": data["counters"],
            "event_types": sorted({e["type"] for e in eng.ledger.read()})}


@unittest.skipUnless(pg_available(), f"no Postgres at {PG_DSN}")
class PostgresPipeline(unittest.TestCase):
    def test_same_outcome_as_the_file_backend(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            file_ws = make_workspace(Path(a), fixture_app.build(Path(a) / "app"))
            pg_ws = postgres_workspace(Path(b))
            file_eng, pg_eng = engine(file_ws, FakeAdapter(flawed=True)), engine(pg_ws, FakeAdapter(flawed=True))
            self.assertIsInstance(file_eng.backend, FileBackend)
            self.assertEqual(pg_eng.backend.name, "postgres")
            self.assertEqual(run_pipeline(file_eng, echo=lambda *_: None), EXIT["ok"])
            self.assertEqual(run_pipeline(pg_eng, echo=lambda *_: None), EXIT["ok"])
            self.assertEqual(outcome(pg_eng), outcome(file_eng))
            self.assertFalse(pg_ws.state_file.exists())   # nothing about state or events is kept in the workspace
            self.assertFalse(pg_ws.ledger_file.exists())

    def test_operations_work_on_postgres(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = postgres_workspace(Path(tmp))
            eng = engine(ws, FakeAdapter())
            self.assertEqual(run_pipeline(eng, echo=lambda *_: None), EXIT["ok"])
            st = ops.status(ws)
            json.dumps(st)
            self.assertFalse(st["running"])
            self.assertEqual(next(p for p in st["phases"] if p["id"] == "P4-question-pack")["status"], "done")
            first = ops.events(ws)
            self.assertEqual(ops.events(ws, start=first["next"])["events"], [])
            q = load_final(eng)["questions"][0]
            res = ops.answer(ws, [{"id": q["id"], "option": q["options"][0]["id"]}])
            self.assertEqual(len(res["recorded"]), 1)
            self.assertGreater(ops.events(ws, start=first["next"])["next"], first["next"])
            ops.retry(ws, "P1", "FEAT-server-action")
            self.assertEqual(ops.status(ws)["phases"][1]["status"], "pending")
            self.assertEqual(ops.stop(ws), {"was_running": False, "killed": False})

    def test_stop_now_never_kills_a_process_on_another_machine(self):
        import psycopg
        with tempfile.TemporaryDirectory() as tmp:
            ws = postgres_workspace(Path(tmp))
            eng = engine(ws, FakeAdapter())
            with psycopg.connect(PG_DSN, autocommit=True) as c:
                c.execute("UPDATE engagements SET runner_host='other-host', runner_pid=%s, runner_beat=now() WHERE id=%s",
                          (__import__("os").getpid(), eng.engagement))  # a pid that exists here - it must not be touched
            self.assertTrue(ops.stop(ws)["was_running"])
            self.assertTrue(eng.backend.stop_requested())
            with self.assertRaisesRegex(ops.OpError, "another machine"):
                ops.stop(ws, now=True)

    def test_two_clients_see_one_engagement(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = postgres_workspace(Path(tmp))
            eng = engine(ws, FakeAdapter())
            self.assertEqual(run_pipeline(eng, until="P1", echo=lambda *_: None), EXIT["ok"])
            # a second machine has the config but not the workspace's .lmk folder
            other = Path(tmp) / "other-machine"
            other.mkdir()
            (other / "kit.config.yaml").write_text(ws.config_file.read_text(encoding="utf-8"), encoding="utf-8")
            from lmk.workspace import Workspace
            ws2 = Workspace(other)
            ws2.ensure_layout()
            self.assertEqual(ops.status(ws2)["phases"], ops.status(ws)["phases"])


if __name__ == "__main__":
    unittest.main()
