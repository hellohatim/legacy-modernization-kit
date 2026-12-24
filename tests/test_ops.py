import json
import tempfile
import unittest
from pathlib import Path

from lmk import ops
from lmk.cli import COMMAND_OPS, build_parser, main as cli_main
from lmk.pipeline import EXIT, run_pipeline
from lmk.questions import load_final
from tests import fixture_app
from tests.fakes import FakeAdapter
from tests.test_pipeline import engine, make_workspace


class InterfaceParity(unittest.TestCase):
    def test_every_operation_is_reachable_from_the_cli(self):
        reachable = {op for names in COMMAND_OPS.values() for op in names}
        self.assertEqual(set(ops.OPERATIONS), reachable)

    def test_every_mapped_command_exists(self):
        sub = next(a for a in build_parser()._actions if a.dest == "cmd")
        self.assertEqual(set(COMMAND_OPS), set(sub.choices))


class Operations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.ws = make_workspace(root, fixture_app.build(root / "app"))
        assert run_pipeline(engine(cls.ws, FakeAdapter()), echo=lambda *_: None) == EXIT["ok"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_status_and_events_are_plain_data(self):
        st = ops.status(self.ws)
        json.dumps(st)
        self.assertFalse(st["running"])
        self.assertEqual(next(p for p in st["phases"] if p["id"] == "P1-discovery")["status"], "done")
        first = ops.events(self.ws)
        self.assertEqual(first["events"][-1:], ops.events(self.ws, start=first["next"] - 1)["events"])
        self.assertEqual(ops.events(self.ws, start=first["next"])["events"], [])

    def test_answer_checks_every_item_before_recording(self):
        q = load_final(engine(self.ws, FakeAdapter()))["questions"][0]
        with self.assertRaises(ops.OpError):
            ops.answer(self.ws, [{"id": q["id"], "option": "A"}, {"id": "Q-999", "option": "A"}])
        self.assertFalse(load_final(engine(self.ws, FakeAdapter()))["questions"][0].get("answer"))
        with self.assertRaises(ops.OpError):
            ops.answer(self.ws, [{"id": q["id"], "option": "Z"}])

    def test_bad_input_is_exit_code_2(self):
        for fn in (ops.retry, ops.reopen):
            with self.assertRaises(ops.OpError) as ctx:
                fn(self.ws, "P42")
            self.assertEqual(ctx.exception.code, 2)
        self.assertEqual(cli_main(["-w", str(self.ws.root), "reopen", "P1", "--unit", "FEAT-nope"]), 2)

    def test_stop_without_a_run(self):
        self.assertEqual(ops.stop(self.ws), {"was_running": False, "killed": False})


if __name__ == "__main__":
    unittest.main()
