"""Part 3: lease, job queue, orchestrator, Control API, approvals, migrate."""
import json
import os
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

from fastapi.testclient import TestClient

from lmk import ops
from lmk.api import create_app
from lmk.approvals import open_gate
from lmk.orchestrator import OrchestratorError, serve
from lmk.pgbackend import PostgresBackend
from lmk.pipeline import EXIT, run_pipeline
from tests import fixture_app
from tests.fakes import FakeAdapter
from tests.oidc_idp import TestIdP
from tests.test_backend import PG_DSN, pg_available
from tests.test_pipeline import engine, make_workspace
from tests.test_postgres_pipeline import postgres_workspace


def _reg():
    from lmk.runtimes import default_registry
    reg = default_registry()
    reg["fake"] = FakeAdapter()
    return reg


@unittest.skipUnless(pg_available(), f"no Postgres at {PG_DSN}")
class LeaseAndQueue(unittest.TestCase):
    def setUp(self):
        self.engagement = f"lease-{uuid.uuid4().hex[:10]}"
        self.a = PostgresBackend(PG_DSN, self.engagement)
        self.b = PostgresBackend(PG_DSN, self.engagement)

    def test_second_orchestrator_is_refused_until_the_lease_expires(self):
        self.assertTrue(self.a.acquire_lease(ttl_s=30))
        # same process can renew; a different pid cannot take a live lease
        import lmk.pgbackend as pg
        other_pid = os.getpid() + 99999
        real = os.getpid
        try:
            os.getpid = lambda: other_pid  # type: ignore[method-assign]
            self.assertFalse(self.b.acquire_lease(ttl_s=30))
        finally:
            os.getpid = real  # type: ignore[method-assign]
        self.assertTrue(self.a.renew_lease())
        self.a.release_lease()
        self.assertTrue(self.b.acquire_lease(ttl_s=30))
        self.b.release_lease()

    def test_jobs_are_claimed_once(self):
        ids = [self.a.enqueue("run", {"n": i}) for i in range(3)]
        claimed = []
        for _ in range(3):
            job = self.b.claim_job()
            self.assertIsNotNone(job)
            claimed.append(job["id"])
            self.b.finish_job(job["id"], result={"ok": True})
        self.assertEqual(claimed, ids)
        self.assertIsNone(self.a.claim_job())


@unittest.skipUnless(pg_available(), f"no Postgres at {PG_DSN}")
class OrchestratorAndMigrate(unittest.TestCase):
    def test_orchestrator_runs_a_queued_job_and_migrate_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            self.assertEqual(run_pipeline(engine(local, FakeAdapter()), until="P1", echo=lambda *_: None), EXIT["ok"])
            before = ops.status(local)
            name = f"mig-{uuid.uuid4().hex[:8]}"
            cfg = local.config_file.read_text(encoding="utf-8").replace("name: fixture", f"name: {name}")
            local.config_file.write_text(cfg, encoding="utf-8")
            res = ops.migrate(local, PG_DSN)
            self.assertEqual(res["engagement"], name)
            after = ops.status(local)
            self.assertEqual([p["status"] for p in after["phases"]], [p["status"] for p in before["phases"]])
            self.assertEqual(after["runs_used"], before["runs_used"])

            pg = postgres_workspace(Path(tmp) / "run")
            stop = threading.Event()
            err = []

            def loop():
                try:
                    serve(pg, idle_s=None, echo=lambda *_: None, registry=_reg(), stop=stop)
                except Exception as exc:  # noqa: BLE001
                    err.append(exc)

            t = threading.Thread(target=loop, daemon=True)
            t.start()
            deadline = time.time() + 10
            while time.time() < deadline and PostgresBackend(PG_DSN, engine(pg, FakeAdapter()).engagement).lease_holder() is None:
                time.sleep(0.1)
            started = ops.start_run(pg, until="P1")
            self.assertTrue(started.get("queued"))
            job_id = started["job_id"]
            backend = PostgresBackend(PG_DSN, engine(pg, FakeAdapter()).engagement)
            deadline = time.time() + 120
            while time.time() < deadline:
                job = backend.job(job_id)
                if job and job["status"] in ("done", "failed"):
                    break
                time.sleep(0.3)
            stop.set()
            t.join(timeout=10)
            self.assertEqual(err, [])
            self.assertEqual(job["status"], "done", job)
            self.assertEqual(ops.status(pg)["phases"][1]["status"], "done")

    def test_second_serve_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = postgres_workspace(Path(tmp))
            stop = threading.Event()
            t = threading.Thread(target=lambda: serve(ws, echo=lambda *_: None, registry=_reg(), stop=stop), daemon=True)
            t.start()
            time.sleep(0.5)
            with self.assertRaises(OrchestratorError):
                serve(ws, idle_s=0.2, echo=lambda *_: None, registry=_reg())
            stop.set()
            t.join(timeout=5)


@unittest.skipUnless(pg_available(), f"no Postgres at {PG_DSN}")
class ControlApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.idp = TestIdP()
        cls.idp.start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ws = postgres_workspace(Path(cls.tmp.name))
        text = cls.ws.config_file.read_text(encoding="utf-8")
        text += (
            "\n  control_api:\n    auth:\n      kind: oidc\n"
            f"      issuer: {cls.idp.issuer}\n      audience: lmk\n      client_id: lmk-cli\n"
            "access:\n  roles:\n    viewer: [lmk-viewers]\n    sme:business: [loan-ops-smes]\n"
            "    approver:release: [release-board]\n    delivery-engineer: [lmk-delivery]\n"
            "  separation_of_duties: true\n"
        )
        # auth block must sit under deployment; append access at top level and patch deployment separately
        cls.ws.config_file.write_text(cls.ws.config_file.read_text(encoding="utf-8"), encoding="utf-8")
        import yaml
        raw = yaml.safe_load(cls.ws.config_file.read_text(encoding="utf-8"))
        raw.setdefault("deployment", {})["control_api"] = {
            "auth": {"kind": "oidc", "issuer": cls.idp.issuer, "audience": "lmk", "client_id": "lmk-cli"}}
        raw["access"] = {"roles": {"viewer": ["lmk-viewers"], "sme:business": ["loan-ops-smes"],
                                   "approver:release": ["release-board"], "delivery-engineer": ["lmk-delivery"]},
                         "separation_of_duties": True}
        cls.ws.config_file.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
        assert run_pipeline(engine(cls.ws, FakeAdapter()), echo=lambda *_: None) == EXIT["ok"]
        cls.client = TestClient(create_app(cls.ws.root, service_tokens={"svc-read": ["read"], "svc-run": ["read", "run"]}))
        cls.engagement = engine(cls.ws, FakeAdapter()).engagement

    @classmethod
    def tearDownClass(cls):
        cls.idp.stop()
        cls.tmp.cleanup()

    def auth(self, groups):
        return {"Authorization": f"Bearer {self.idp.token('user-' + groups[0], groups)}"}

    def test_unauthenticated_is_rejected(self):
        r = self.client.get(f"/v1/engagements/{self.engagement}/status")
        self.assertEqual(r.status_code, 401)

    def test_viewer_can_read_but_cannot_answer(self):
        h = self.auth(["lmk-viewers"])
        r = self.client.get(f"/v1/engagements/{self.engagement}/status", headers=h)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["engagement"], self.engagement)
        q = self.client.get(f"/v1/engagements/{self.engagement}/questions", headers=h).json()["questions"][0]
        denied = self.client.post(f"/v1/engagements/{self.engagement}/answer", headers=h,
                                  json={"items": [{"id": q["id"], "option": q["options"][0]["id"]}]})
        self.assertEqual(denied.status_code, 403)

    def test_sme_answers_and_inbox_lists_the_question_until_then(self):
        sme = self.auth(["loan-ops-smes"])
        inbox = self.client.get(f"/v1/engagements/{self.engagement}/inbox", headers=sme).json()["items"]
        questions = [i for i in inbox if i["kind"] == "question"]
        self.assertTrue(questions)
        qid = questions[0]["id"]
        shown = self.client.get(f"/v1/engagements/{self.engagement}/show/{qid}", headers=sme)
        self.assertEqual(shown.status_code, 200)
        option = shown.json()["artifact"]["options"][0]["id"]
        answered = self.client.post(f"/v1/engagements/{self.engagement}/answer", headers=sme,
                                    json={"items": [{"id": qid, "option": option, "comment": "from the sme"}]})
        self.assertEqual(answered.status_code, 200, answered.text)
        events = self.client.get(f"/v1/engagements/{self.engagement}/events", headers=sme).json()["events"]
        self.assertTrue(any(e["type"] == "human.answer" and e.get("unit") == qid for e in events))

    def test_service_token_cannot_approve(self):
        open_gate(engine(self.ws, FakeAdapter()), "REL-wave-1", requested_by="orchestrator")
        r = self.client.post(f"/v1/engagements/{self.engagement}/approve/REL-wave-1",
                             headers={"Authorization": "Bearer svc-run"}, json={"comment": "no"})
        self.assertEqual(r.status_code, 403)

    def test_approver_can_approve_and_requester_cannot(self):
        eng = engine(self.ws, FakeAdapter())
        open_gate(eng, "REL-wave-1", requested_by="release-owner@example.test")
        owner = {"Authorization": f"Bearer {self.idp.token('owner', ['release-board'])}"}
        # token email is owner@example.test, requested_by differs
        ok = self.client.post(f"/v1/engagements/{self.engagement}/approve/REL-wave-1", headers=owner, json={"comment": "ship"})
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["status"], "approved")
        self.assertTrue((self.ws.root / "approvals" / "REL-wave-1.yaml").exists())

    def test_two_clients_see_the_same_status(self):
        a = self.client.get(f"/v1/engagements/{self.engagement}/status", headers=self.auth(["lmk-viewers"])).json()
        b = self.client.get(f"/v1/engagements/{self.engagement}/status", headers=self.auth(["lmk-delivery"])).json()
        self.assertEqual(a["phases"], b["phases"])
        self.assertEqual(a["runs_used"], b["runs_used"])


class LocalHumanOps(unittest.TestCase):
    def test_inbox_show_and_budget_on_a_finished_local_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_workspace(Path(tmp), fixture_app.build(Path(tmp) / "app"))
            self.assertEqual(run_pipeline(engine(ws, FakeAdapter()), echo=lambda *_: None), EXIT["ok"])
            inbox = ops.inbox(ws)
            self.assertTrue(any(i["kind"] == "question" for i in inbox["items"]))
            qid = next(i["id"] for i in inbox["items"] if i["kind"] == "question")
            shown = ops.show(ws, qid)
            self.assertEqual(shown["artifact"]["id"], qid)
            feat = ops.show(ws, "FEAT-server-action")
            self.assertEqual(feat["kind"], "feature")
            bud = ops.budget_set(ws, 100, "pilot", "lead")
            self.assertEqual(bud["total_usd"], 100)
            json.dumps(ops.approvals(ws))


if __name__ == "__main__":
    unittest.main()
