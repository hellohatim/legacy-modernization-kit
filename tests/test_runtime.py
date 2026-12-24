import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from lmk.pipeline import EXIT, run_pipeline
from lmk.runtimes.base import CliAdapter, RunRequest
from lmk.runtimes.cli_runtimes import CodexAdapter, CopilotAdapter
from tests import fixture_app
from tests.fakes import FakeAdapter
from tests.test_pipeline import engine, make_workspace


class PyAdapter(CliAdapter):
    """A 'CLI' that is just python, to exercise the real subprocess/stream/timeout code paths."""
    name = "py"
    binary = "python"

    def __init__(self, code: str):
        self.code = code

    def exe(self):
        return sys.executable

    def build_command(self, exe, req, instruction):
        return [exe, "-c", self.code]

    def parse_event(self, obj):
        return [{"type": "run.message", "summary": obj["say"]}] if "say" in obj else []

    def final_usage(self, obj):
        return {"usage": {"output_tokens": 7}, "cost_usd": None, "error": None} if obj.get("done") else None


def request(tmp: Path, **kw) -> RunRequest:
    prompt = tmp / ".lmk" / "runs" / "RUN-1" / "prompt.md"
    prompt.parent.mkdir(parents=True, exist_ok=True)
    prompt.write_text("x", encoding="utf-8")
    return RunRequest("RUN-1", "t", "p", "u", prompt, tmp, prompt.parent, **kw)


class RuntimeTests(unittest.TestCase):
    def test_streams_events_and_finishes(self):
        with tempfile.TemporaryDirectory() as t:
            events = []
            res = PyAdapter('import json;print(json.dumps({"say":"hello"}));print(json.dumps({"done":1}))').run(
                request(Path(t), timeout_s=30), lambda typ, **f: events.append((typ, f)))
            self.assertEqual(res.status, "finished")
            self.assertEqual(res.usage["output_tokens"], 7)
            self.assertEqual(events[0][0], "run.message")
            self.assertTrue((Path(t) / ".lmk/runs/RUN-1/transcript.jsonl").exists())

    def test_stall_watchdog_kills_silent_runs(self):
        with tempfile.TemporaryDirectory() as t:
            started = time.time()
            res = PyAdapter("import time;time.sleep(120)").run(request(Path(t), timeout_s=120, stall_s=3), lambda *a, **k: None)
            self.assertEqual((res.status, res.raw_status), ("timeout", "stalled"))
            self.assertLess(time.time() - started, 40)

    def test_copilot_shell_is_allow_listed_with_network_denied(self):
        with tempfile.TemporaryDirectory() as t:
            a = CopilotAdapter()
            closed = a.build_command("copilot", request(Path(t)), "go")
            self.assertIn("--deny-tool=shell", closed)
            opened = a.build_command("copilot", request(Path(t), allow_commands=["cargo"]), "go")
            self.assertIn("--allow-tool=shell(cargo:*)", opened)
            self.assertNotIn("--deny-tool=shell", opened)
            self.assertIn("--deny-tool=shell(curl)", opened)
            self.assertIn("--deny-tool=shell(cargo publish)", opened)

    def test_codex_runs_without_mcp_apps_or_web(self):
        with tempfile.TemporaryDirectory() as t:
            home = Path(t) / "codex-home"
            home.mkdir()
            (home / "config.toml").write_text('[mcp_servers.node_repl]\ncommand = "x"\n[mcp_servers.github]\ncommand = "y"\n', encoding="utf-8")
            old = os.environ.get("CODEX_HOME")
            os.environ["CODEX_HOME"] = str(home)
            try:
                cmd = CodexAdapter().build_command("codex", request(Path(t)), "go")
            finally:
                if old is None:
                    os.environ.pop("CODEX_HOME", None)
                else:
                    os.environ["CODEX_HOME"] = old
            pairs = {cmd[i + 1] for i, a in enumerate(cmd) if a == "-c"}
            for o in ("features.apps=false", 'web_search="disabled"', "mcp_servers.node_repl.enabled=false", "mcp_servers.github.enabled=false"):
                self.assertIn(o, pairs)
            self.assertEqual(cmd[cmd.index("--sandbox") + 1], "workspace-write")

    def test_quota_error_marks_runtime_unavailable(self):
        class PyCopilot(PyAdapter):
            parse_event = CopilotAdapter.parse_event
            final_usage = CopilotAdapter.final_usage
        code = ('import json,sys;'
                'print(json.dumps({"type":"session.error","data":{"errorType":"quota","message":"You have exceeded your monthly quota"}}));'
                'print(json.dumps({"type":"result","exitCode":1}));sys.exit(1)')
        with tempfile.TemporaryDirectory() as t:
            res = PyCopilot(code).run(request(Path(t), timeout_s=30), lambda *a, **k: None)
            self.assertEqual((res.status, res.raw_status), ("error", "unavailable"))
            self.assertIn("monthly quota", res.error)
            plain = PyAdapter("import sys;sys.stderr.write('compile failed');sys.exit(1)").run(request(Path(t), timeout_s=30), lambda *a, **k: None)
            self.assertEqual(plain.raw_status, "error")

    def test_nonzero_exit_is_error(self):
        with tempfile.TemporaryDirectory() as t:
            res = PyAdapter("import sys;sys.stderr.write('boom');sys.exit(3)").run(request(Path(t), timeout_s=30), lambda *a, **k: None)
            self.assertEqual(res.status, "error")
            self.assertIn("boom", res.error)


class ResumeTests(unittest.TestCase):
    def test_interrupted_unit_keeps_valid_artifact(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            app = fixture_app.build(root / "app")
            ws = make_workspace(root, app)
            fake = FakeAdapter()
            eng = engine(ws, fake)
            self.assertEqual(run_pipeline(eng, until="P1", echo=lambda *_: None), EXIT["ok"])
            feat = "FEAT-server-action"
            before = [c for c in fake.calls if c[0] == "spec-synthesizer"]
            # simulate `lmk stop --now` / a crash in the middle of this feature's critique loop
            eng.state.set_unit("P1-discovery", feat, "interrupted")
            eng.state.set_phase("P1-discovery", "pending")
            eng2 = engine(ws, fake)
            self.assertEqual(run_pipeline(eng2, until="P1", echo=lambda *_: None), EXIT["ok"])
            after = [c for c in fake.calls if c[0] == "spec-synthesizer"]
            self.assertEqual(len(after), len(before), "the producer must not be re-run for a resumable unit")
            self.assertEqual(eng2.state.unit("P1-discovery", feat)["status"], "done")
            self.assertTrue(any("resuming" in (e.get("summary") or "") for e in eng2.ledger.read()))

    def test_stale_unit_is_rederived(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            app = fixture_app.build(root / "app")
            ws = make_workspace(root, app)
            fake = FakeAdapter()
            eng = engine(ws, fake)
            run_pipeline(eng, until="P1", echo=lambda *_: None)
            n = len([c for c in fake.calls if c[0] == "spec-synthesizer"])
            eng.state.set_unit("P1-discovery", "FEAT-server-action", "stale")
            eng.state.set_phase("P1-discovery", "pending")
            run_pipeline(engine(ws, fake), until="P1", echo=lambda *_: None)
            self.assertEqual(len([c for c in fake.calls if c[0] == "spec-synthesizer"]), n + 1)


if __name__ == "__main__":
    unittest.main()
