import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from lmk import parity
from lmk.util import sha256_text, write_yaml


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        auth = self.headers.get("Authorization", "")
        if auth != "Bearer tm_pat_good":
            body, status = {"error": {"code": "unauthorized", "message": "nope"}}, 401
        elif self.path.startswith("/api/v1/rooms"):
            body, status = {"data": [{"id": "room_1", "monthlyRent": "8000.00", "seen": self.server.hits}]}, 200
        else:
            body, status = {"error": {"code": "not_found", "message": "x"}}, 404
        self.server.hits += 1
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


class ParityTests(unittest.TestCase):
    def test_route_matching_and_endpoint_lookup(self):
        self.assertTrue(parity.route_matches("/api/v1/tenants/:id", "/api/v1/tenants/ten_a?x=1"))
        self.assertFalse(parity.route_matches("/api/v1/tenants/:id", "/api/v1/tenants"))
        eps = [{"id": "A", "route": "/api/v1/tenants", "method": "GET"}, {"id": "B", "route": "/api/v1/tenants/:id", "method": "GET"}]
        self.assertEqual(parity.endpoint_for(eps, {"request": {"path": "/api/v1/tenants?q=a"}})["id"], "A")
        self.assertEqual(parity.endpoint_for(eps, {"request": {"path": "/api/v1/tenants/t1"}})["id"], "B")

    def test_normalize_compare_and_modes(self):
        a = {"status": 200, "headers": {}, "body": {"data": [{"id": 1, "at": "x"}, {"id": 2, "at": "y"}]}}
        b = {"status": 200, "headers": {}, "body": {"data": [{"id": 1, "at": "z"}, {"id": 2, "at": "w"}]}}
        sc = {"ignore": ["body.data[*].at"]}
        self.assertEqual(parity.compare({}, parity.normalize(a, sc["ignore"]), parity.normalize(b, sc["ignore"])), [])
        self.assertTrue(parity.compare({}, a, b))
        c = {"status": 200, "headers": {}, "body": {"data": [{"id": "1", "at": 5}]}}
        self.assertTrue(parity.compare({"compare": "shape"}, a, c))
        err1 = {"status": 404, "body": {"error": {"code": "not_found", "message": "a"}}}
        err2 = {"status": 404, "body": {"error": {"code": "not_found", "message": "b"}}}
        self.assertEqual(parity.compare({"compare": "status"}, err1, err2), [])

    def test_sensitive_masks_are_flagged(self):
        self.assertEqual(parity.masked_sensitive({"ignore": ["body.data[*].balance", "body.data[*].lastUsedAt"]}), ["body.data[*].balance"])

    def test_oracle_mutation_and_rejection_reasons(self):
        from lmk.phases.release import _mutate, _rejection_reason
        body = {"data": [{"id": "inv_1", "balance": 120, "note": "x"}]}
        mutated, where = _mutate(body)
        self.assertEqual((mutated["data"][0]["balance"], where), (121, ".data[0].balance"))
        self.assertEqual(body["data"][0]["balance"], 120)
        self.assertEqual(_rejection_reason("rules/9/kind: 'x' is not one of ['validation']"), "schema: value outside the allowed enum")
        self.assertEqual(_rejection_reason("scenarios[4]: request.auth 'u' is not a token name"), "cross-reference to something that does not exist")
        self.assertEqual(_rejection_reason("output could not be parsed or validated: bad"), "invalid YAML/JSON")

    def test_fixture_token_hashes(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            write_yaml(root / parity.FIXTURE_TOKENS, {"tokens": {"a": {"token": "tm_pat_x", "expect_me": 200}}})
            (root / parity.FIXTURE_SQL).write_text("insert into t values ('{{token_hash:a}}');", encoding="utf-8")
            self.assertIn(sha256_text("tm_pat_x"), parity.render_fixture_sql(root))
            self.assertEqual(parity.validate_tokens(root), [])
            (root / parity.FIXTURE_SQL).write_text("'{{token_hash:missing}}'", encoding="utf-8")
            with self.assertRaises(ValueError):
                parity.render_fixture_sql(root)

    def test_scenario_validation(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            eps = [{"id": "EP-r", "route": "/api/v1/rooms", "method": "GET"}]
            write_yaml(root / parity.scenario_file("people"), {"scenarios": [
                {"id": "SCN-people-1", "request": {"method": "GET", "path": "/api/v1/rooms", "auth": "good"}, "expect": {"status": 200}},
                {"id": "bad", "request": {"method": "POST", "path": "/api/v1/other", "auth": "ghost"}, "expect": {}},
            ]})
            errs = parity.validate_scenarios(root, "people", eps, {"good": {}}, set())
            joined = " ".join(errs)
            for frag in ("must start with SCN-people-", "only GET", "does not match", "not a token name", "expect.status"):
                self.assertIn(frag, joined)

    def test_http_replay_records_status_headers_and_body(self):
        srv = HTTPServer(("127.0.0.1", 0), Handler)
        srv.hits = 0
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            tokens = {"good": {"token": "tm_pat_good"}}
            ok = parity.call(base, {"request": {"path": "/api/v1/rooms", "auth": "good"}}, tokens)
            self.assertEqual(ok["status"], 200)
            self.assertEqual(ok["headers"]["content-type"], "application/json")
            denied = parity.call(base, {"request": {"path": "/api/v1/rooms", "auth": "none"}}, tokens)
            self.assertEqual((denied["status"], denied["body"]["error"]["code"]), (401, "unauthorized"))
            raw = parity.call(base, {"request": {"path": "/api/v1/rooms", "auth": {"header": "Basic abc"}}}, tokens)
            self.assertEqual(raw["status"], 401)
            sc = {"id": "S", "request": {"path": "/api/v1/rooms", "auth": "good"}, "ignore": ["body.data[*].seen"]}
            first, second = parity.record(base, [sc], tokens)["S"], parity.record(base, [sc], tokens)["S"]
            self.assertEqual(parity.compare(sc, first, second), [], "masked counter makes replays identical")
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
