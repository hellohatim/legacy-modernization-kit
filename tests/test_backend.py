"""The WorkflowBackend contract: the same tests run against the file backend and, when a database is reachable, Postgres.

Postgres tests use LMK_TEST_PG_DSN (default: the throwaway container `lmk-backend-test-pg` on port 55440) and are
skipped when it cannot be reached. Each test uses its own engagement id, so tests never see each other's data.
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

from lmk import ops
from lmk.backend import BackendError, FileBackend, make_backend
from lmk.config import Config
from lmk.ledger import Ledger
from lmk.state import State
from lmk.workspace import Workspace

ROOT = Path(__file__).resolve().parents[1]
PG_DSN = os.environ.get("LMK_TEST_PG_DSN", "postgresql://lmk:lmk@127.0.0.1:55440/lmk")


def pg_available() -> bool:
    try:
        import psycopg
        psycopg.connect(PG_DSN, connect_timeout=3).close()
        return True
    except Exception:
        return False


def spawn(prelude: str, code: str) -> subprocess.Popen:
    """A separate process running `code` with `b` bound to its own backend for the same engagement."""
    return subprocess.Popen([sys.executable, "-c", prelude + "\n" + code], cwd=str(ROOT), stdout=subprocess.PIPE, text=True)


class BackendContract:
    """Mixed into a TestCase that provides make() (a new backend on the same engagement) and prelude (code that binds `b`)."""

    def make(self):
        raise NotImplementedError

    prelude = ""

    def test_writers_do_not_overwrite_each_other(self):
        orchestrator, person = State(self.make()), State(self.make())
        orchestrator.set_unit("P4-question-pack", "pack", "running")
        person.set_unit("P4-question-pack", "Q-001", "answered", answer="A")
        orchestrator.set_unit("P4-question-pack", "pack", "done")
        units = State(self.make()).units("P4-question-pack")
        self.assertEqual(units["Q-001"]["answer"], "A")
        self.assertEqual(units["pack"]["status"], "done")

    def test_order_is_preserved(self):
        st = State(self.make())
        ids = ["u-zeta", "u-alpha", "u-mid", "u-b", "u-a"]
        for u in ids:
            st.set_unit("P7-build", u, "pending")
        st.set_phase("P9-release", "done")
        st.set_phase("P0-intake", "done")
        self.assertEqual(list(st.units("P7-build")), ids)
        self.assertEqual(list(st.data["phases"]), ["P9-release", "P0-intake"])

    def test_reads_are_copies(self):
        st = State(self.make())
        st.set_unit("P1-discovery", "u1", "done")
        st.unit("P1-discovery", "u1")["status"] = "changed"
        st.data["units"].clear()
        self.assertEqual(st.unit("P1-discovery", "u1")["status"], "done")

    def test_defaults_for_unknown_items(self):
        st = State(self.make())
        self.assertEqual(st.phase("P1-discovery"), {"status": "pending"})
        self.assertEqual(st.unit("P1-discovery", "nope"), {"status": "pending"})
        self.assertEqual(st.counter("runs"), 0)
        self.assertEqual(st.units("P1-discovery"), {})

    def test_set_drop_and_reset(self):
        st = State(self.make())
        st.set_phase("P2-characterization", "failed", error="boom")
        st.set_phase("P2-characterization", "running")
        self.assertNotIn("error", st.phase("P2-characterization"))
        st.set_unit("P2-characterization", "g1", "done", amended=True, rounds=2)
        st.set_unit("P2-characterization", "g1", "pending", drop=("amended",))
        self.assertEqual(st.unit("P2-characterization", "g1").get("rounds"), 2)
        self.assertNotIn("amended", st.unit("P2-characterization", "g1"))
        st.reset_unit("P2-characterization", "g1")
        self.assertNotIn("rounds", st.unit("P2-characterization", "g1"))
        self.assertEqual(st.unit("P2-characterization", "g1")["status"], "pending")

    def test_nested_values_round_trip(self):
        st = State(self.make())
        manual = {"producer:1": {"run_id": "RUN-1", "written_ns": 1766000000000000000, "prompt": "p.md"}}
        st.set_unit("P1-discovery", "u1", "waiting", manual=manual, notes=["é", "日本"], ratio=0.25)
        got = State(self.make()).unit("P1-discovery", "u1")
        self.assertEqual((got["manual"], got["notes"], got["ratio"]), (manual, ["é", "日本"], 0.25))

    def test_ids_are_unique_across_processes(self):
        procs = [spawn(self.prelude, "print(' '.join(str(b.next_id('runs')) for _ in range(20)))") for _ in range(4)]
        ids = [int(i) for p in procs for i in p.communicate(timeout=120)[0].split()]
        self.assertEqual(len(ids), 80)
        self.assertEqual(len(set(ids)), 80)
        self.assertEqual(State(self.make()).counter("runs"), 80)

    def test_lock_excludes_other_processes(self):
        p = spawn(self.prelude, "import time\nwith b.lock('test-database'):\n    print('held', flush=True)\n    time.sleep(1.5)\n")
        self.assertEqual(p.stdout.readline().strip(), "held")
        started = time.monotonic()
        with self.make().lock("test-database"):
            waited = time.monotonic() - started
        p.communicate(timeout=60)
        self.assertGreater(waited, 0.5)

    def test_locks_with_different_names_do_not_block(self):
        p = spawn(self.prelude, "import time\nwith b.lock('a'):\n    print('held', flush=True)\n    time.sleep(1.5)\n")
        self.assertEqual(p.stdout.readline().strip(), "held")
        started = time.monotonic()
        with self.make().lock("b"):
            waited = time.monotonic() - started
        p.communicate(timeout=60)
        self.assertLess(waited, 1.0)

    def test_lock_is_reentrant_and_excludes_threads(self):
        backend = self.make()
        inside, most = [0], [0]

        def work():
            with backend.lock("check"):
                with self.make().lock("check"):  # a nested acquire in the same thread must not deadlock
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
        led = Ledger(self.make(), "fx")
        for i in range(3):
            led.emit("run.status", summary=f"e{i}", unit=None)
        events = list(Ledger(self.make(), "fx").read(1))
        self.assertEqual([e["summary"] for e in events], ["e1", "e2"])
        self.assertNotIn("unit", events[0])
        self.assertEqual(len(self.make().read_events()), 3)
        self.assertEqual(self.make().read_events(3), [])

    def test_stop_request_and_runner(self):
        b = self.make()
        self.assertFalse(b.stop_requested())
        b.request_stop()
        self.assertTrue(self.make().stop_requested())
        b.clear_stop()
        self.assertFalse(b.stop_requested())
        self.assertIsNone(b.runner())
        b.set_runner(os.getpid())
        self.assertEqual(self.make().runner(), os.getpid())
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        b.set_runner(gone.pid)
        self.assertIsNone(b.runner())
        b.clear_runner()
        self.assertIsNone(b.runner())
        b.touch_runner()  # allowed at any time


class FileBackendTests(BackendContract, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ws = Workspace(self.root)
        self.ws.ensure_layout()
        self.prelude = (f"from lmk.backend import FileBackend; from lmk.workspace import Workspace\n"
                        f"b = FileBackend(Workspace({str(self.root)!r}))")

    def tearDown(self):
        self.tmp.cleanup()

    def make(self):
        return FileBackend(self.ws)


@unittest.skipUnless(pg_available(), f"no Postgres at {PG_DSN} (docker run -p 127.0.0.1:55440:5432 ... postgres:17)")
class PostgresBackendTests(BackendContract, unittest.TestCase):
    def setUp(self):
        self.engagement = f"test-{uuid.uuid4().hex[:12]}"
        self.prelude = (f"from lmk.pgbackend import PostgresBackend\n"
                        f"b = PostgresBackend({PG_DSN!r}, {self.engagement!r})")

    def make(self):
        from lmk.pgbackend import PostgresBackend
        return PostgresBackend(PG_DSN, self.engagement)

    def test_engagements_are_isolated(self):
        from lmk.pgbackend import PostgresBackend
        other = PostgresBackend(PG_DSN, self.engagement + "-other")
        State(self.make()).set_unit("P1-discovery", "u1", "done")
        other.append_event({"type": "x"})
        self.assertEqual(State(other).units("P1-discovery"), {})
        self.assertEqual(self.make().read_events(), [])
        self.make().request_stop()
        self.assertFalse(other.stop_requested())

    def test_runner_on_another_host_counts_while_its_heartbeat_is_fresh(self):
        import psycopg
        b = self.make()
        with psycopg.connect(PG_DSN, autocommit=True) as c:
            c.execute("UPDATE engagements SET runner_host='other-host', runner_pid=4242, runner_beat=now() WHERE id=%s", (self.engagement,))
            self.assertEqual(b.runner(), 4242)
            c.execute("UPDATE engagements SET runner_beat=now() - interval '5 minutes' WHERE id=%s", (self.engagement,))
            self.assertIsNone(b.runner())

    def test_a_crashed_lock_holder_does_not_leave_the_lock_behind(self):
        p = spawn(self.prelude, "import time\nwith b.lock('x'):\n    print('held', flush=True)\n    time.sleep(60)\n")
        self.assertEqual(p.stdout.readline().strip(), "held")
        p.kill()
        p.wait()
        started = time.monotonic()
        with self.make().lock("x"):
            pass
        self.assertLess(time.monotonic() - started, 20)


class BackendSelection(unittest.TestCase):
    def test_selection_and_errors_are_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp)
            ws.ensure_layout()
            self.assertIsInstance(make_backend(Config({}), ws), FileBackend)
            with self.assertRaisesRegex(BackendError, "state_db"):
                make_backend(Config({"deployment": {"workflow_backend": "postgres"}}), ws)
            with self.assertRaisesRegex(BackendError, "NOPE_NOT_SET"):
                make_backend(Config({"deployment": {"workflow_backend": "postgres", "state_db": "env://NOPE_NOT_SET"}}), ws)
            with self.assertRaisesRegex(BackendError, "vault"):
                make_backend(Config({"deployment": {"workflow_backend": "postgres", "state_db": "vault://lmk/db"}}), ws)
            with self.assertRaisesRegex(BackendError, "unknown"):
                make_backend(Config({"deployment": {"workflow_backend": "mongo"}}), ws)
            with self.assertRaisesRegex(BackendError, "cannot reach"):
                make_backend(Config({"deployment": {"workflow_backend": "postgres",
                                                    "state_db": "postgresql://x:y@127.0.0.1:1/none?connect_timeout=2"}}), ws)
            ws.config_file.write_text("engagement:\n  name: fx\ndeployment:\n  workflow_backend: postgres\n", encoding="utf-8")
            with self.assertRaisesRegex(ops.OpError, "state_db"):
                ops.status(ws)


if __name__ == "__main__":
    unittest.main()
