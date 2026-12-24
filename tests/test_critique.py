import re
import tempfile
import unittest
from pathlib import Path

import yaml

from lmk.config import Config
from lmk.critique import CritiqueLoop
from lmk.engine import Engine
from lmk.runtimes.base import Adapter, RunRequest, RunResult
from lmk.workspace import Workspace
from tests.fakes import _outputs


class Stub(Adapter):
    """Fixer always disputes; critic rules every pending finding with `ruling`."""
    name = "stub"

    def __init__(self, ruling: str):
        self.ruling = ruling

    def available(self):
        return True, "stub"

    def run(self, req: RunRequest, emit) -> RunResult:
        prompt = req.prompt_path.read_text(encoding="utf-8")
        outs = _outputs(prompt)
        ids = sorted(set(re.findall(r"\*\*(CRT-\d+)\*\*", prompt)))
        if req.role == "critic":
            data = {"verdict": "pass", "findings": [], "rulings": [{"id": i, "ruling": self.ruling, "note": "n"} for i in ids]}
            target = outs[0]
        else:
            data = [{"id": i, "action": "disputed", "note": "this check does not apply: the endpoint has no failure path"} for i in ids]
            target = next(o for o in outs if "fix-notes" in o)
        p = req.cwd / target
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(data), encoding="utf-8")
        return RunResult(status="finished", exit_code=0, final_text="DONE")


def loop_for(tmp: Path, criterion: str, ruling: str) -> CritiqueLoop:
    ws = Workspace(tmp)
    ws.ensure_layout()
    eng = Engine(ws, Config({"agent_runtime": {"provider": "stub", "critic_provider": "stub"}}), {"stub": Stub(ruling)})
    eng.git.init()
    art = "parity/scenarios/g.yaml"
    (tmp / art).parent.mkdir(parents=True, exist_ok=True)
    (tmp / art).write_text("scenarios: []\n", encoding="utf-8")
    finding = {"criterion": criterion, "target": ["EP-x"], "statement": "lacks a failure scenario",
               "evidence": [{"ref": "check:coverage", "summary": "0"}]}
    return CritiqueLoop(eng, "P2-characterization", "P2-characterization", "g", [art], "characterization-author", ["C1", "C3", "C7"],
                        det_check=lambda: [dict(finding)], validate_artifact=lambda: [])


class CritiqueDisputeTests(unittest.TestCase):
    def test_disputable_check_closed_when_critic_upholds(self):
        with tempfile.TemporaryDirectory() as t:
            r = loop_for(Path(t), "C1", "dispute-upheld").run()
            self.assertEqual(r.status, "passed")
            f = yaml.safe_load((Path(t) / "critique/P2-characterization/g/findings.yaml").read_text(encoding="utf-8"))[0]
            self.assertEqual(f["status"], "dispute-upheld")

    def test_disputable_check_stays_open_when_critic_rejects(self):
        with tempfile.TemporaryDirectory() as t:
            r = loop_for(Path(t), "C1", "dispute-rejected").run()
            self.assertEqual(r.status, "escalated")

    def test_non_disputable_check_cannot_be_argued_away(self):
        with tempfile.TemporaryDirectory() as t:
            r = loop_for(Path(t), "C7", "dispute-upheld").run()
            self.assertEqual(r.status, "escalated")


if __name__ == "__main__":
    unittest.main()
