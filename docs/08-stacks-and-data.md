# 08 — Target Stacks & Data Strategy

## 1. Stack profiles

A stack profile is a plugin in `stacks/<id>/` containing: `profile.yaml` (components, versions,
conventions), a scaffold template, generic build skills, a target parity-adapter kit, deployment templates
(Docker, Helm/K8s, Terraform for AWS/Azure/GCP), and constitution fragments.

| Profile ID | Frontend | Backend | Database | Notes |
|---|---|---|---|---|
| `react-nestjs-mongo` **(default)** | React + Vite + TypeScript, TanStack Query, React Hook Form + Zod | NestJS (modular monolith, CQRS-lite) | MongoDB (Mongoose) | Best for new-DB strategy |
| `react-nestjs-postgres` | same | NestJS | PostgreSQL (Prisma/TypeORM) | Best when legacy is relational |
| `react-nestjs-shareddb` | same | NestJS | **Legacy RDBMS** (TypeORM/Knex against existing schema) | Shared-DB strategy |
| `nextjs-fullstack` | Next.js (App Router) | Next.js route handlers / server actions | PostgreSQL / Mongo | Smaller apps |
| `angular-springboot-postgres` | Angular | Spring Boot 3 (Java 21) | PostgreSQL | Java shops |
| `react-dotnet-sqlserver` | React | ASP.NET Core 9 | SQL Server / Postgres | .NET shops, WebForms/WCF legacy |
| `vue-fastapi-postgres` | Vue 3 | FastAPI | PostgreSQL | Python shops, data-heavy apps |

Cross-cutting choices also configurable per profile: auth provider (Keycloak, Entra ID, Okta, Auth0, Cognito),
messaging (Kafka, RabbitMQ, SQS/SNS, Azure Service Bus), job runner (BullMQ, Temporal, Spring Batch,
Hangfire), reporting (server-side PDF, BI embed), deploy target (K8s, ECS, Azure Container Apps, Cloud Run).

The profile is selected in `kit.config.yaml → target.stack`. If the data strategy conflicts with the
profile's DB (e.g. `shared` strategy + Mongo profile with an Oracle legacy DB), P0 flags it and proposes
the compatible profile as the default answer in the question pack.

## 2. Data strategy

| Strategy | When | How | Parity impact |
|---|---|---|---|
| **Shared DB** (allowed) | Fastest path; legacy and target co-exist on one DB during strangler migration | Target maps to the legacy schema through a repository layer with an *anti-corruption* mapping (legacy table names/types ↔ clean domain model). New tables for new concerns only, under a separate schema/prefix. Legacy triggers/procs respected or explicitly replaced (ADR). | Simplest comparison; snapshot/restore per scenario |
| **New DB + CDC sync** | Target model differs substantially; Mongo default | Debezium/GoldenGate/DMS CDC legacy→target (and target→legacy for features already cut over, with conflict rules), until legacy is retired | Compare through entity map + sync reconciliation checks |
| **New DB, big-bang migration** | Small apps, short freeze acceptable | Migration scripts generated from entity mapping; verified with reconciliation queries (counts, sums, hashes) | Migration itself is tested by parity runs on migrated baseline |

For shared DB, the kit enforces in the constitution: no destructive schema changes while legacy is live;
target writes must satisfy all legacy constraints and triggers; concurrency control compatible with legacy
locking (e.g. version columns or legacy lock tables).

## 3. Strangler-fig cutover

```mermaid
flowchart LR
  U[Users] --> R[Strangler router<br/>gateway / BFF / reverse proxy]
  R -- features not yet migrated --> L[Legacy app]
  R -- migrated features --> T[Target app]
  R -. mirrored shadow traffic .-> T
  L --> DB[(Shared DB / CDC)]
  T --> DB
  IDP[Shared IdP / session bridge] --- L
  IDP --- T
```

- Routing per feature (route/screen-level), per role, or per user cohort; config generated from the
  legacy→target mapping.
- Session/SSO bridge so users move between legacy and target screens seamlessly.
- Per-wave rollback switch; automatic rollback on parity divergence or error budget breach.
