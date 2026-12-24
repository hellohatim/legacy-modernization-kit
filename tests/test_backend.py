import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from lmk import ops
from lmk.backend import BackendError, FileBackend, make_backend
from lmk.config import Config
from lmk.ledger import Ledger
from lmk.state import State
from lmk.workspace import Workspace

ROOT = Path(__file__).resolve().parents[1]


def child(code: str, ws: Path) -> subprocess.Popen:
    """A separate process working on the same workspace through its own FileBackend."""
    prelude = f"from lmk.backend import FileBackend; from lmk.workspace import Workspace; b = FileBackend(Workspace({str(ws)!r}))\n"
    return subprocess.Popen([sys.executable, "-c", prelude + code], cwd=str(ROOT), stdout=subprocess.PIPE, text=True)


class FileBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = Workspace(self.root)
        self.ws.ensure_layout()

    def tearDown(self):
        self.tmp.cleanup()

    def test_writers_do_not_overwrite_each_other(self):
        orchestrator, person = State(FileBackend(self.ws)), State(FileBackend(self.ws))
        orchestrator.set_unit("P4-question-pack", "pack", "running")
        person.set_unit("P4-question-pack", "Q-001", "answered", answer="A")
        orchestrator.set_unit("P4-question-pack", "pack", "done")
        units = State(FileBackend(self.ws)).units("P4-question-pack")
        self.assertEqual(units["Q-001"]["answer"], "A")
        self.assertEqual(units["pack"]["status"], "done")

    def test_reads_are_copies(self):
        st = State(FileBackend(self.ws))
        st.set_unit("P1-discovery", "u1", "done")
        st.unit("P1-discovery", "u1")["status"] = "changed"
        st.data["units"].clear()
        self.assertEqual(st.unit("P1-discovery", "u1")["status"], "done")

    def test_set_drop_and_reset(self):
        st = State(FileBackend(self.ws))
        st.set_phase("P2-characterization", "failed", error="boom")
        st.set_phase("P2-characterization", "running")
        self.assertNotIn("error", st.phase("P2-characterization"))
        st.set_unit("P2-characterization", "g1", "done", amended=True, rounds=2)
        st.set_unit("P2-characterization", "g1", "pending", drop=("amended",))
        self.assertEqual(st.unit("P2-characterization", "g1").get("rounds"), 2)
        self.assertNotIn("amended", st.unit("P2-characterization", "g1"))
        st.reset_unit("P2-characterization", "g1")
        self.assertNotIn("rounds", st.unit("P2-characterization", "g1"))

    def test_ids_are_unique_across_processes(self):
        procs = [child("print(' '.join(str(b.next_id('runs')) for _ in range(20)))", self.root) for _ in range(4)]
        ids = [int(i) for p in procs for i in p.communicate(timeout=120)[0].split()]
        self.assertEqual(len(ids), 80)
        self.assertEqual(len(set(ids)), 80)
        self.assertEqual(State(FileBackend(self.ws)).counter("runs"), 80)

    def test_lock_excludes_other_processes(self):
        p = child("import time\nwith b.lock('test-database'):\n    print('held', flush=True)\n    time.sleep(1.5)\n", self.root)
        self.assertEqual(p.stdout.readline().strip(), "held")
        started = time.monotonic()
        with FileBackend(self.ws).lock("test-database"):
            waited = time.monotonic() - started
        p.communicate(timeout=60)
        self.assertGreater(waited, 0.5)

    def test_lock_is_reentrant_and_excludes_threads(self):
        backend = FileBackend(self.ws)
        inside, most = [0], [0]

        def work():
            with backend.lock("check"):
                with FileBackend(self.ws).lock("check"):  # a nested acquire in the same thread must not deadlock
                    inside[0] += 1
                    most[0] = max(most[0], inside[0])
                    time.sleep(0.02)
                    inside[0] -= 1

        threads = [threading.Thread(target=work, daemon=True) for _ in range(6)]  # a deadlock fails the test, not the run
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(most[0], 1)

    def test_events_from_a_position(self):
        led = Ledger(FileBackend(self.ws), "fx")
        for i in range(3):
            led.emit("run.status", summary=f"e{i}", unit=None)
        events = list(Ledger(FileBackend(self.ws), "fx").read(1))
        self.assertEqual([e["summary"] for e in events], ["e1", "e2"])
        self.assertNotIn("unit", events[0])

    def test_stop_request_and_runner(self):
        b = FileBackend(self.ws)
        self.assertFalse(b.stop_requested())
        b.request_stop()
        self.assertTrue(FileBackend(self.ws).stop_requested())
        b.clear_stop()
        self.assertFalse(b.stop_requested())
        b.set_runner(os.getpid())
        self.assertEqual(FileBackend(self.ws).runner(), os.getpid())
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        b.set_runner(gone.pid)
        self.assertIsNone(b.runner())
        b.clear_runner()
        self.assertIsNone(b.runner())


class BackendSelection(unittest.TestCase):
    def test_postgres_is_reported_clearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            ws.ensure_layout()
            self.assertIsInstance(make_backend(Config({}), ws), FileBackend)
            with self.assertRaisesRegex(BackendError, "M11b"):
                make_backend(Config({"deployment": {"workflow_backend": "postgres"}}), ws)
            ws.config_file.write_text("engagement:\n  name: fx\ndeployment:\n  workflow_backend: postgres\n", encoding="utf-8")
            with self.assertRaisesRegex(ops.OpError, "postgres"):
                ops.status(ws)


if __name__ == "__main__":
    unittest.main()
