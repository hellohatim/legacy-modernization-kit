import json
import tempfile
import unittest
from pathlib import Path

from lmk.harvest.graph import build_graph
from lmk.harvest.nextjs import block_end, derive_route
from lmk.harvest.prisma import parse_prisma
from lmk.harvest.source import redact, snapshot_repo
from tests import fixture_app


class HarvestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = fixture_app.build(Path(cls.tmp.name) / "app")
        cls.snap = Path(cls.tmp.name) / "snap"
        cls.manifest = snapshot_repo({"id": "fx", "path": str(cls.app)}, cls.snap, "head")
        cls.graph = Path(cls.tmp.name) / "graph"
        cls.summary = build_graph("fx", cls.snap, cls.graph)
        cls.eps = {e["id"]: e for e in json.loads((cls.graph / "entry_points.json").read_text(encoding="utf-8"))}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_secret_files_never_reach_snapshot(self):
        self.assertFalse((self.snap / ".env").exists())
        text = "".join(p.read_text(encoding="utf-8", errors="ignore") for p in self.snap.rglob("*") if p.is_file())
        self.assertNotIn("super-secret-value", text)
        self.assertNotIn("hunter2", text)
        self.assertTrue((self.snap / ".env.example").exists())
        self.assertIn(".env", [e["path"] for e in self.manifest["excluded"]])

    def test_redaction(self):
        t, n = redact("DATABASE_URL=postgres://u:pw@h/db\nAUTH_SECRET=abc123\nAUTH_SECRET=\n")
        self.assertGreaterEqual(n, 2)
        self.assertNotIn("pw@", t)
        self.assertNotIn("abc123", t)

    def test_entry_points_discovered(self):
        kinds = {}
        for e in self.eps.values():
            kinds.setdefault(e["kind"], []).append(e["id"])
        self.assertEqual(len(kinds["server_action"]), 2)
        self.assertEqual(len(kinds["ui_route"]), 1)
        self.assertEqual(len(kinds["http_endpoint"]), 2)
        self.assertIn("EP-fx:page:/invoices", self.eps)
        self.assertIn("EP-fx:api:GET:/api/v1/tenants", self.eps)

    def test_guards(self):
        create = self.eps["EP-fx:action:src/lib/actions/invoices.ts:createInvoice"]
        self.assertEqual(create["guards_direct"], ["requireAdmin"])
        delete = self.eps["EP-fx:action:src/lib/actions/invoices.ts:deleteInvoice"]
        self.assertEqual(delete["guards_direct"], [])
        self.assertIn("requireAdmin", delete["guards_via_helpers"])  # reached through same-file helper
        page = self.eps["EP-fx:page:/invoices"]
        self.assertTrue(any("requireAdmin" in g["guards"] for g in page["guards_inherited"]))
        self.assertEqual(self.eps["EP-fx:api:GET:/api/v1/tenants"]["guards_direct"], ["apiRoute"])
        health = self.eps["EP-fx:api:GET:/api/health"]
        self.assertEqual((health["guards_direct"], health["guards_via_helpers"]), ([], {}))

    def test_data_and_links(self):
        page = self.eps["EP-fx:page:/invoices"]
        self.assertEqual(page["slice_models"]["write"], ["Invoice"])  # via the form's server action
        self.assertIn("EP-fx:action:src/lib/actions/invoices.ts:createInvoice", page["actions_reachable"])
        self.assertEqual(self.eps["EP-fx:action:src/lib/actions/invoices.ts:createInvoice"]["tests"], ["src/lib/actions/invoices.test.ts"])

    def test_prisma(self):
        parsed = parse_prisma((self.snap / "prisma/schema.prisma").read_text(encoding="utf-8"), "fx", "prisma/schema.prisma")
        names = {e["name"]: e for e in parsed["entities"]}
        self.assertEqual(set(names), {"Tenant", "Invoice"})
        self.assertEqual(names["Invoice"]["table"], "invoices")
        self.assertEqual(names["Tenant"]["enums"], ["ENUM-Role"])
        self.assertEqual(names["Invoice"]["relations"][0]["target"], "ENT-Tenant")
        self.assertEqual(parsed["enums"][0]["values"], ["ADMIN", "TENANT"])

    def test_block_end_handles_strings_and_comments(self):
        src = ['export async function f(a: X): Promise<Y> {', "  const s = '}'; // } not a brace", '  return `${a}}`;', '}', 'export const z = 1;']
        self.assertEqual(block_end(src, 0), 3)
        self.assertEqual(block_end(['export const GET = apiRoute(async () =>', '  list());', 'next'], 0), 1)

    def test_derive_route(self):
        self.assertEqual(derive_route("src/app/(app)/tenants/[id]/page.tsx"), ("/tenants/:id", "ui_route"))
        self.assertEqual(derive_route("src/app/api/v1/rooms/route.ts"), ("/api/v1/rooms", "http_endpoint"))
        self.assertIsNone(derive_route("src/lib/x.ts"))


if __name__ == "__main__":
    unittest.main()
