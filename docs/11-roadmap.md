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
| **M11 Hosted control plane** | Control API (OpenAPI, RBAC, audit), web console + SME portal, CLI remote mode with OIDC device-code login, Helm chart + Terraform module, worker image per runtime ([14](14-hosting-and-deployment.md), [17](17-human-interfaces.md)) | Console/CLI parity check green in CI; clean self-hosted install in an empty account; an SME, an approver and an operator complete a pack, a release approval and a parked-unit resume using only the CLI |

> **Status:** a first vertical slice of M1–M3 runs today as [local mode](16-local-mode.md): git-local state machine, CLI adapters for
> Copilot/Codex/Claude, P0 intake, P1 discovery (Next.js/Prisma harvester, feature inventory, per-feature as-is specs), P4 question pack,
> and critique loops on each. Remaining M1–M3 items (other stacks, UI crawl, runtime/ticket sources, Excel packs) are open.

## Open decisions for the kit owner

These are the choices this design leaves open; the design works with any option.

1. **Agent runtime** — Cursor SDK (local + cloud agents for parallel feature builds) vs Claude Agent SDK vs
   GitHub Copilot SDK vs multi-runtime from day one. The adapter contract, per-phase overrides and the
   background/progress model are in [15](15-agent-runtimes-and-progress.md).
2. **Orchestrator engine** — Temporal (durable, heavier) vs LangGraph vs a custom state machine on git.
   Proposed in [14](14-hosting-and-deployment.md): custom git state machine for local mode, Temporal for
   self-hosted and SaaS, behind a `WorkflowBackend` interface.
3. **Graph store** — Neo4j vs embedded (Kùzu/SQLite) for zero-infra local runs. Proposed: embedded Kùzu by
   default, Neo4j only for very large estates; the vector index is optional (embedded LanceDB/sqlite-vec).
4. **First legacy tech pack** — which legacy platform is the first target engagement?
5. **Default spec format** — Spec Kit (assumed) vs OpenSpec for brownfield deltas.
6. **Packaging** — CLI + MCP server + Cursor/Claude plugin bundle (skills, agents, commands). The CLI is
   also the human client for every role in self-hosted and SaaS mode, so it needs standalone binaries for
   SMEs and approvers ([17 §7](17-human-interfaces.md#7-distribution)).
