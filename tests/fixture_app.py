"""Builds a tiny Next.js/Prisma-style app (git repository) used by the tests."""
from __future__ import annotations

import subprocess
from pathlib import Path

FILES = {
    "package.json": '{"name": "fixture", "dependencies": {"next": "16.0.0", "@prisma/client": "^6.0.0", "zod": "^4.0.0"}, "devDependencies": {"vitest": "^3.0.0"}}',
    ".env": "AUTH_SECRET=super-secret-value-that-must-never-leave\nDATABASE_URL=postgres://user:hunter2@db:5432/app\n",
    ".env.example": "AUTH_SECRET=\nDATABASE_URL=\n",
    "prisma/schema.prisma": """datasource db { provider = "postgresql" url = env("DATABASE_URL") }

enum Role {
  ADMIN
  TENANT
}

model Tenant {
  id       String    @id @default(cuid())
  name     String
  role     Role      @default(TENANT)
  invoices Invoice[]
}

model Invoice {
  id       String @id @default(cuid())
  amount   Int
  tenantId String
  tenant   Tenant @relation(fields: [tenantId], references: [id])
  @@map("invoices")
}
""",
    "src/lib/prisma.ts": "export const prisma = {} as any;\n",
    "src/lib/dal.ts": """import { prisma } from "@/lib/prisma";
export const getSessionUser = async () => ({ role: "ADMIN" });
export async function requireAdmin() {
  const user = await getSessionUser();
  if (user.role !== "ADMIN") throw new Error("forbidden");
  return user;
}
""",
    "src/lib/api/route.ts": "export function apiRoute(handler: any) { return async () => handler(); }\n",
    "src/lib/actions/invoices.ts": """"use server";
import { prisma } from "@/lib/prisma";
import { requireAdmin } from "@/lib/dal";

export async function createInvoice(formData: FormData) {
  await requireAdmin();
  const amount = Number(formData.get("amount"));
  if (!(amount > 0)) throw new Error("amount must be positive");
  await prisma.invoice.create({ data: { amount, tenantId: String(formData.get("tenantId")) } });
}

export async function deleteInvoice(id: string) {
  await helper();
  await prisma.invoice.delete({ where: { id } });
}

async function helper() {
  await requireAdmin();
}
""",
    "src/lib/actions/invoices.test.ts": """import { createInvoice } from "./invoices";
import { describe, it } from "vitest";
describe("createInvoice", () => { it("rejects zero", () => {}); });
""",
    "src/app/(app)/layout.tsx": """import { requireAdmin } from "@/lib/dal";
export default async function Layout({ children }: any) { await requireAdmin(); return children; }
""",
    "src/app/(app)/invoices/page.tsx": """import { prisma } from "@/lib/prisma";
import { InvoiceForm } from "@/components/invoice-form";
export default async function Page() {
  const rows = await prisma.invoice.findMany();
  return <div>{rows.length} invoices <InvoiceForm /></div>;
}
""",
    "src/components/invoice-form.tsx": """import { createInvoice } from "@/lib/actions/invoices";
export function InvoiceForm() { return <form action={createInvoice}><input name="amount" /></form>; }
""",
    "src/app/api/v1/tenants/route.ts": """import { apiRoute } from "@/lib/api/route";
import { prisma } from "@/lib/prisma";
export const GET = apiRoute(async () => prisma.tenant.findMany());
""",
    "src/app/api/health/route.ts": """export async function GET() {
  return new Response("it's fine");
}
""",
}


def build(root: Path) -> Path:
    for rel, text in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    env = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*env, "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run([*env, "add", "-A"], check=True, capture_output=True)
    subprocess.run([*env, "commit", "-m", "fixture"], check=True, capture_output=True)
    return root
