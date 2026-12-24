import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from lmk.e2e import Target, blocked_path, coverage, redact, run_flows, validate_flows
from lmk.util import write_yaml

EPS = {"ui:/rooms", "action:addRoom"}


def flow(**kw):
    f = {"id": "FLOW-people-add-room", "role": "owner", "covers": ["ui:/rooms"],
         "steps": [{"goto": "/rooms"}, {"fill": {"label": "Room number / name", "value": "R-{{run}}"}},
                   {"click": {"role": "button", "name": "Add room"}}, {"expect_text": "R-"}]}
    f.update(kw)
    return f


class FlowValidation(unittest.TestCase):
    def check(self, doc, rules=frozenset()):
        with tempfile.TemporaryDirectory() as t:
            write_yaml(Path(t) / "parity/flows/people.yaml", doc)
            return validate_flows(Path(t), "people", EPS, set(rules))

    def test_valid_flow(self):
        self.assertEqual(self.check({"flows": [flow()], "not_testable": [{"entry_point": "action:addRoom", "reason": "x"}]}), [])

    def test_rejections(self):
        errs = self.check({"flows": [
            flow(id="FLOW-billing-x"),
            flow(role="root"),
            flow(covers=["ui:/elsewhere"]),
            flow(rules=["BR-9"]),
            flow(id="FLOW-people-css", steps=[{"goto": "rooms"}, {"click": {"css": "#add"}}]),
            flow(id="FLOW-people-noexpect", steps=[{"goto": "/rooms"}]),
            flow(id="FLOW-people-twokeys", steps=[{"goto": "/rooms", "click": "x"}, {"expect_text": "x"}]),
            flow(id="FLOW-people-upload", steps=[{"upload": {"label": "File", "file": "missing.pdf"}}, {"expect_text": "x"}]),
        ], "not_testable": [{"entry_point": "ui:/rooms"}, {"entry_point": "api:GET:/nope", "reason": "x"}]})
        text = "\n".join(errs)
        for needle in ("must start with FLOW-people-", "role must be one of", "'ui:/elsewhere', which is not an in-scope entry point",
                       "unknown rule id BR-9", "CSS selectors are not allowed", "goto: use an app-relative path",
                       "at least one expect_*", "one-key mapping", "must exist under parity/files/", "not_testable[0] (ui:/rooms): `reason` is empty",
                       "not_testable[1]: 'api:GET:/nope' is not an in-scope"):
            self.assertIn(needle, text)
        self.assertEqual(self.check({"flows": [flow(), flow()]})[0], "flows[1] (FLOW-people-add-room): duplicate id")
        self.assertIn("non-empty `flows` list", self.check({"flows": []})[0])
        with tempfile.TemporaryDirectory() as t:
            write_yaml(Path(t) / "parity/flows/people.yaml", {
                "flows": [flow(covers=["ui:/rooms", "ui:/invoices/new"])],
                "not_testable": [{"entry_point": "api:GET:/api/v1/rooms", "reason": "API clients only"}]})
            self.assertEqual(validate_flows(Path(t), "people", EPS, set(), {"ui:/invoices/new", "api:GET:/api/v1/rooms"}), [])

    def test_coverage_counts_only_passing_flows_and_skips(self):
        doc = {"flows": [flow()], "not_testable": [{"entry_point": "action:addRoom", "reason": "x"}]}
        self.assertEqual(coverage(doc, EPS, {"FLOW-people-add-room"}), [])
        self.assertEqual(coverage(doc, EPS, set()), ["ui:/rooms"])


class Safety(unittest.TestCase):
    def test_redact(self):
        out = redact("mail jane.doe@gmail.com or owner@example.test, call +91 98765 43210 about invoice 2024-05")
        self.assertNotIn("jane.doe", out)
        self.assertNotIn("98765", out)
        self.assertIn("owner@example.test", out)
        self.assertIn("2024-05", out)

    def test_blocked_path(self):
        blocked = ["/settings", "/api/backup", "/users/*/edit"]
        self.assertEqual(blocked_path("/settings", blocked), "/settings")
        self.assertEqual(blocked_path("/settings/whatsapp?x=1", blocked), "/settings")
        self.assertEqual(blocked_path("/users/u1/edit", blocked), "/users/*/edit")
        self.assertIsNone(blocked_path("/settingsx", blocked))
        self.assertIsNone(blocked_path("/rooms", blocked))


PAGE = """<!doctype html><html><body><select aria-label="Building"><option>R-hidden option</option></select><h1>Rooms</h1><ul>%s</ul>
<form method="post" action="/rooms"><label>Room number / name <input name="name"></label><button>Add room</button></form>
<form method="post" action="/settings"><button>Rename building</button></form>
<div class="card"><div><h2>Edit building</h2></div><input placeholder="Building name" value="Old"><button>Save</button></div>
<div class="card"><div><h2>Add a building</h2></div><input placeholder="Building name"><button>Add building</button></div></body></html>"""


class _App(BaseHTTPRequestHandler):
    rooms: list[str] = []

    def log_message(self, *a):
        pass

    def _page(self):
        body = (PAGE % "".join(f"<li>{r}</li>" for r in self.rooms)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._page()

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        if self.path == "/rooms":
            self.rooms.append(data.split("=", 1)[1].replace("%2F", "/").replace("+", " "))
        self.send_response(303)
        self.send_header("Location", "/rooms")
        self.end_headers()


@unittest.skipUnless(__import__("importlib").util.find_spec("playwright"), "playwright not installed")
class BrowserRun(unittest.TestCase):
    def test_flows_run_and_guard_blocks(self):
        import lmk.e2e as e2e
        srv = ThreadingHTTPServer(("127.0.0.1", 0), _App)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        bad = flow(id="FLOW-people-rename", steps=[{"goto": "/rooms"}, {"click": {"role": "button", "name": "Rename building"}},
                                                   {"expect_text": "Rooms"}])
        missing = flow(id="FLOW-people-missing", steps=[{"goto": "/rooms"}, {"expect_text": "No such text"}])
        scoped = flow(id="FLOW-people-scoped", steps=[
            {"goto": "/rooms"},
            {"fill": {"placeholder": "Building name", "within": "Add a building", "value": "NewB"}},
            {"expect_field": {"placeholder": "Building name", "within": "Add a building", "value": "NewB"}},
            {"expect_field": {"placeholder": "Building name", "within": "Edit building", "value": "Old"}}])
        try:
            with tempfile.TemporaryDirectory() as t:
                tgt = Target("legacy-prod", base, {}, guard=True, blocked=["/settings"])
                ok, guarded, within = run_flows(tgt, [flow(), bad, scoped], Path(t))
                tgt = Target("legacy-local", base, {}, roles=("anonymous",))
                skipped, = run_flows(tgt, [flow()], Path(t))
                e2e.STEP_TIMEOUT_MS = 1500
                failed, = run_flows(Target("target", base, {}), [missing], Path(t), Path(t) / "shots")
                shot = (Path(t) / "shots" / "FLOW-people-missing.png").is_file()
                page_text = (Path(t) / failed["page_file"]).read_text(encoding="utf-8")
        finally:
            e2e.STEP_TIMEOUT_MS = 10_000
            srv.shutdown()
            srv.server_close()
        self.assertTrue(ok["ok"], ok)
        self.assertTrue(_App.rooms and _App.rooms[0].startswith("R-"))
        self.assertFalse(guarded["ok"])
        self.assertIn("blocked on production: /settings", guarded["error"])
        self.assertIsNone(skipped["ok"])
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["step"], 1)
        self.assertIn("Rooms", failed["excerpt"])
        self.assertTrue(shot)
        self.assertEqual(failed["page_file"], "shots/FLOW-people-missing.page.txt")
        self.assertIn("Add a building", page_text)
        self.assertTrue(within["ok"], within)


if __name__ == "__main__":
    unittest.main()
