import sys, tempfile
from pathlib import Path
from tests import fixture_app
from tests.test_pipeline import make_workspace, engine
from tests.fakes import FakeAdapter
from lmk.pipeline import run_pipeline

tmp = Path(tempfile.mkdtemp())
app = fixture_app.build(tmp / "app")
ws = make_workspace(tmp, app)
eng = engine(ws, FakeAdapter(flawed="--flawed" in sys.argv))
code = run_pipeline(eng, until=sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else None)
print("exit", code)
err = ws.lmk / "last-error.txt"
print(err.read_text() if err.exists() else "no error file")
for e in list(eng.ledger.read())[-12:]:
    print(e["type"], e.get("unit"), e.get("summary"))
