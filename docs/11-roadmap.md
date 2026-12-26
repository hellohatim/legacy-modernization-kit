# 11 — Implementation Roadmap (building LMK itself)

Build the kit in increments, each usable on its own and validated against the benchmark suite.

| Increment | Scope | Validates |
|---|---|---|
| **M0 Skeleton** | CLI, config, orchestrator state machine, ledger, agent runtime adapter (one runtime), workspace layout, critique loop engine (rounds, stop rules, findings store); each later increment adds its phase's rubric | Phases can run, resume, and re-run stale items; critique loops terminate on every stop rule |
| **M1 Discovery (code + DB)** | GitHub + one SQL connector, one tech pack (e.g. Java Spring MVC/Struts), evidence graph, feature clustering, CSM output, Spec Kit adapter | Feature recall/precision on 2 benchmark apps |
| **M2 Parity core** | Scenario DSL, Playwright + API adapters, oracle recording, comparators/normalizers, snapshot/restore for one DB | Deterministic legacy recordings; self-parity (legacy vs legacy = 100%) |
| **M3 Question Broker** | Question schema, dedupe, auto-resolution probes, scoring, Markdown + Excel packs, answer ingestion + invalidation | Simulated-SME benchmark: escalated count and overturn rate |
| **M4 Build loop** | Default stack profile (react-nestjs-mongo) + shared-DB profile, foundation builder, feature builder loop, reviewer, parity judge | First benchmark app rebuilt with ≥ 95% parity |
| **M5 Pilot & skills** | Pilot selection, blueprint extraction, project skill generation + validation | Reduced fix iterations / cost for features after the pilot |
| **M6 Human artifacts** | Diagram generators, docs site, as-is/to-be views | SME review usability |
| **M7 More sources** | Runtime traffic, OTel/APM, logs, tickets, docs, UI crawler; triangulation | Rule recall and confidence calibration improve |
| **M8 Operate** | Incident triage, repro-vs-legacy, spec deltas (OpenSpec adapter), drift detection | MTTR on injected defects |
| **M9 Self-improvement** | Telemetry aggregation, curator agent, benchmark gating, skill promotion, seeded-defect benchmarks for critics | Kit score trend across releases; critic recall/precision |
| **M10 Breadth** | More tech packs (COBOL, .NET, Oracle Forms, PHP), more stacks, Kiro/BMAD adapters, cloud-agent parallelism | Benchmark coverage |
| **M11a Engine seams** | Operations layer (`lmk.ops`) shared by every client; `WorkflowBackend` with the `git-local` implementation; task model and `WorkerDispatcher` with `local-worktree` (each task in its own git worktree, allowed paths merged back); `ParityLab` with the `local` implementation ([14 §7](14-hosting-and-deployment.md#7-one-codebase-five-seams), [§11](14-hosting-and-deployment.md#11-orchestrator-state-and-tasks)) | Test suite green; existing local workspaces resume unchanged; every operation has a CLI command |
| **M11b Shared server** | `postgres` workflow backend (state, events, job queue, advisory locks); orchestrator service with a per-engagement lease; workspace repo on the client's git server; Control API (OpenAPI, OIDC sign-in, RBAC, audit) over the operations layer; CLI remote mode (`lmk login`, `lmk context use`); `lmk inbox`, `show`, `approve`/`reject`; `lmk migrate` from a local engagement | The test suite passes on both backends; two people on different machines drive one engagement; a local engagement migrates and resumes on the server |
| **M11c Kubernetes workers** | Worker entrypoint, `k8s-job` dispatcher, base and per-stack worker images, `k8s-pod` parity lab (database and legacy sidecars, legacy image per pinned commit), headless runtime credentials, egress network policies | P1–P8 run on the cluster for the fixture app and one real engagement |
| **M11d Console and packaging** | Web console + SME portal, Helm chart + Terraform module, `vault://` secrets, notifications, the rest of the [17](17-human-interfaces.md) action map | Console/CLI parity check green in CI; clean self-hosted install in an empty account; an SME, an approver and an operator complete a pack, a release approval and a parked-unit resume using only the CLI |

> **Status:** [local mode](16-local-mode.md) runs a full slice of the pipeline today for a configured part of a TypeScript/Next.js/Prisma
> app: P0 intake, P1 discovery, P1b readiness, P2 characterization, P2e browser flows, P3 design, P4 question pack, P5 plan, P6–P7
> parity-driven builds, P8 parity, P9 release-readiness report, P10 incident-to-scenario, and P11 retrospective, with critique loops,
> driving the Copilot, Codex and Claude CLIs. M11a–M11d are in the `self-hosted` branch: operations layer, Postgres, Control API,
> remote CLI, `k8s-job` (local stand-in and cluster Jobs), `k8s-pod`, console, Helm, Terraform, `vault://`, notifications, Spec Kit
> render, search index and MCP query tools. Open: other tech packs and evidence sources, golden scenarios that change data, Excel
> packs, real releases, and a live-cluster P1–P8 run (no cluster was reachable while this was built).

## Open decisions for the kit owner

These are the choices this design leaves open; the design works with any option.

1. **Agent runtime** — Cursor SDK (local + cloud agents for parallel feature builds) vs Claude Agent SDK vs
   GitHub Copilot SDK vs multi-runtime from day one. The adapter contract, per-phase overrides and the
   background/progress model are in [15](15-agent-runtimes-and-progress.md).
2. **Orchestrator engine** — *decided:* one custom engine with two `WorkflowBackend` implementations, files
   in the workspace for local mode and Postgres for self-hosted and SaaS. Temporal and LangGraph were
   considered; the reasons are in [14 §11.4](14-hosting-and-deployment.md#114-why-postgres-and-not-temporal).
3. **Graph store** — Neo4j vs embedded (Kùzu/SQLite) for zero-infra local runs. Proposed: embedded Kùzu by
   default, Neo4j only for very large estates; the vector index is optional (embedded LanceDB/sqlite-vec).
4. **First legacy tech pack** — which legacy platform is the first target engagement?
5. **Default spec format** — Spec Kit (assumed) vs OpenSpec for brownfield deltas.
6. **Packaging** — CLI + MCP server + Cursor/Claude plugin bundle (skills, agents, commands). The CLI is
   also the human client for every role in self-hosted and SaaS mode, so it needs standalone binaries for
   SMEs and approvers ([17 §7](17-human-interfaces.md#7-distribution)).
7. **Workspace repo hosting** — *decided:* GitHub Enterprise is the first supported git server for engagement
   workspace repos in self-hosted mode. Git operations (clone, push `tasks/<id>` branches, merge) use plain git
   against `deployment.workspace_repo`; everything host-specific (credentials, creating the repo, opening a
   review pull request, commit status) sits behind one small `GitHost` interface, so GitLab and Azure DevOps
   are added as further implementations without touching the engine. Gitea serves local testing next to Keycloak.
