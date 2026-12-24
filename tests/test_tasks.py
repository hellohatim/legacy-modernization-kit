import subprocess
import tempfile
import unittest
from pathlib import Path

from lmk.backend import BackendError
from lmk.config import Config
from lmk.engine import AgentSpec
from lmk.env import EnvError, LocalLab, make_lab
from lmk.pipeline import EXIT, run_pipeline
from lmk.runtimes.base import RunRequest
from lmk.runtimes.cli_runtimes import ClaudeAdapter, CodexAdapter, CopilotAdapter
from lmk.tasks import InlineDispatcher, Task, WorktreeDispatcher, make_dispatcher
from tests import fixture_app
from tests.fakes import FakeAdapter
from tests.test_pipeline import engine, make_workspace


def worktree_workspace(root: Path):
    ws = make_workspace(root, fixture_app.build(root / "app"))
    cfg = ws.config_file.read_text(encoding="utf-8").replace("  mode: local\n", "  mode: local\n  worker_dispatcher: local-worktree\n")
    ws.config_file.write_text(cfg, encoding="utf-8")
    return ws


def git(ws, *args) -> str:
    return subprocess.run(["git", "-C", str(ws.root), *args], capture_output=True, text=True).stdout


class WorktreeDispatcherTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = worktree_workspace(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def assert_no_task_leftovers(self):
        self.assertEqual(git(self.ws, "branch", "--list", "tasks/*").strip(), "")
        self.assertEqual(len(git(self.ws, "worktree", "list").splitlines()), 1)
        self.assertEqual([p.name for p in (self.ws.lmk / "worktrees").iterdir()], [])

    def test_pipeline_runs_with_every_agent_in_a_worktree(self):
        eng = engine(self.ws, FakeAdapter(flawed=True))
        self.assertIsInstance(eng.dispatcher, WorktreeDispatcher)
        self.assertEqual(run_pipeline(eng, echo=lambda *_: None), EXIT["ok"])
        self.assertTrue((self.ws.root / "questions/packs/pack-001.md").exists())
        self.assertTrue((self.ws.root / "model/feature-inventory.yaml").exists())
        self.assertEqual(eng.state.unit("P1-discovery", "FEAT-server-action").get("critique"), "passed")
        self.assert_no_task_leftovers()

    def test_only_allowed_paths_reach_the_workspace(self):
        eng = engine(self.ws, FakeAdapter())
        self.assertEqual(run_pipeline(eng, only="P0", echo=lambda *_: None), EXIT["ok"])
        (self.ws.root / "model").mkdir(exist_ok=True)
        (self.ws.root / "model/uncommitted.md").write_text("from the engine, not yet committed", encoding="utf-8")
        head, config = git(self.ws, "rev-parse", "HEAD"), self.ws.config_file.read_text(encoding="utf-8")
        seen = {}

        class Overreacher(FakeAdapter):
            def run(self, req, emit):
                seen["cwd"] = req.cwd
                seen["uncommitted"] = (req.cwd / "model/uncommitted.md").read_text(encoding="utf-8")
                (req.cwd / "kit.config.yaml").write_text("tampered", encoding="utf-8")
                (req.cwd / "model/other-unit.yaml").write_text("not mine", encoding="utf-8")
                (req.cwd / "stray.txt").write_text("x", encoding="utf-8")
                return super().run(req, emit)

        eng2 = engine(self.ws, Overreacher())
        res = eng2.run_agent(AgentSpec(role="doctor", kind="producer", phase="t", unit="t", outputs=[".lmk/smoke/x.txt"], prompt="x"))
        self.assertNotEqual(seen["cwd"], self.ws.root)
        self.assertEqual(seen["uncommitted"], "from the engine, not yet committed")  # tasks start from the working tree
        self.assertFalse(res.ok)  # the protected config was touched: fed back to the agent
        self.assertTrue((self.ws.root / ".lmk/smoke/x.txt").exists())
        self.assertEqual(self.ws.config_file.read_text(encoding="utf-8"), config)
        self.assertFalse((self.ws.root / "model/other-unit.yaml").exists())
        self.assertFalse((self.ws.root / "stray.txt").exists())
        self.assertEqual(git(self.ws, "rev-parse", "HEAD"), head)  # the snapshot does not move the workspace branch
        self.assertIn("?? model/", git(self.ws, "status", "--porcelain"))  # nor stage anything
        self.assert_no_task_leftovers()
        summaries = [e.get("summary", "") for e in eng2.ledger.read()]
        self.assertTrue(any("scope violation" in s for s in summaries))
        self.assertTrue(any("stray file(s)" in s for s in summaries))

    def test_deletions_inside_allowed_paths_are_applied(self):
        (self.ws.root / "reports").mkdir(exist_ok=True)
        (self.ws.root / "reports/old.md").write_text("old", encoding="utf-8")
        eng = engine(self.ws, FakeAdapter())
        result = eng.dispatcher.run(Task(id="RUN-9001", phase="t", unit="t", allowed=["reports/"]),
                                    lambda cwd: (cwd / "reports/old.md").unlink())
        self.assertEqual(result.applied, ["reports/old.md"])
        self.assertFalse((self.ws.root / "reports/old.md").exists())


class DispatcherSelection(unittest.TestCase):
    def test_default_inline_and_unbuilt_dispatchers(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            eng = engine(ws, FakeAdapter())
            self.assertIsInstance(eng.dispatcher, InlineDispatcher)
            with self.assertRaisesRegex(BackendError, "M11c"):
                make_dispatcher(Config({"deployment": {"worker_dispatcher": "k8s-job"}}), ws, eng.git)

    def test_parity_lab_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            eng = engine(ws, FakeAdapter())
            self.assertIsInstance(make_lab(eng), LocalLab)
            eng.cfg.raw["deployment"]["parity_lab"] = "k8s-pod"
            with self.assertRaisesRegex(EnvError, "M11c"):
                make_lab(eng)

    def test_runtimes_get_the_shared_cache_as_writable(self):
        req = RunRequest("RUN-1", "r", "p", "u", Path("p.md"), Path("."), Path("."), writable_dirs=[Path("/cache")])
        for adapter in (CopilotAdapter(), CodexAdapter(), ClaudeAdapter()):
            cmd = adapter.build_command("x", req, "do it")
            self.assertIn("--add-dir", cmd, adapter.name)
            self.assertEqual(cmd[cmd.index("--add-dir") + 1], str(Path("/cache")))


if __name__ == "__main__":
    unittest.main()
