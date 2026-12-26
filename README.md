# LMK — Legacy Modernization Kit

An agent-driven framework that takes one or more legacy GitHub repositories, **reverse-engineers their
specifications from every available source of truth** (code, data, runtime traffic, observability, tickets,
docs), and then **rebuilds the application feature-by-feature on a modern stack with proven behavioural
parity** — with the smallest possible amount of human (SME) time.

```text
 legacy repos ─┐
 databases ────┤                                                                     ┌─► target app (React/NestJS/Mongo by default)
 traffic/APM ──┼─► Evidence Graph ─► Specs (Spec Kit / OpenSpec / Kiro) ─► Design ─► Plan ─► Pilot ─► Feature Factory
 logs ─────────┤         │                       │                          │                         │
 tickets ──────┤         │                       └──► ONE consolidated SME Question Pack ◄────────────┘
 docs/wiki ────┘         │
                         └─► Golden E2E scripts recorded against LEGACY ──► replayed against TARGET ──► Parity score
```

## Core ideas

| Idea | What it means in practice |
|---|---|
| **Evidence first** | Every spec statement cites evidence (file+line, table, trace, ticket) and carries a confidence score. |
| **Legacy is the oracle** | Golden E2E scenarios are executed against the legacy app first; the same scenarios must pass against the target. |
| **Assume and proceed** | Agents never block on a human. Every uncertainty becomes a question *with a default assumption*; work continues on the default. |
| **One question pack** | Questions are deduplicated, auto-answered from evidence where possible, ranked, and sent to SMEs in a single batch. |
| **Vertical slices** | Each feature is built end-to-end (UI → API → domain → data → integration → tests), starting with a *pilot* that extracts the project's blueprint and generates project-specific skills. |
| **Everything as code** | Specs, diagrams, decisions, parity scenarios, and kit state live in git and are regenerated, never hand-maintained. |
| **The kit learns** | Every run emits telemetry; a curator agent proposes kit improvements, validated against a benchmark of reference legacy apps. |

## Documentation

| # | Document | Covers |
|---|---|---|
| 01 | [Architecture](docs/01-architecture.md) | Principles, components, agent roster, runtime, workspace layout, traceability |
| 02 | [Workflow](docs/02-workflow.md) | Phases P0–P11, gates, autonomy model, human touchpoints |
| 03 | [Discovery & Evidence Graph](docs/03-discovery.md) | Connectors, knowledge graph, triangulation, feature/rule/RBAC/NFR extraction |
| 04 | [Spec Model & Adapters](docs/04-spec-model.md) | Canonical spec model, Spec Kit / OpenSpec / Kiro / BMAD rendering |
| 05 | [Question Broker](docs/05-question-broker.md) | How SME questions are minimized and consolidated |
| 06 | [Parity Harness](docs/06-parity-harness.md) | Golden scripts, dual adapters, comparators, shared-DB isolation, scoring |
| 07 | [Design, Plan, Pilot & Build](docs/07-design-plan-build.md) | Open design questions, foundation, pilot + blueprint, project skills, feature factory |
| 08 | [Target Stacks & Data Strategy](docs/08-stacks-and-data.md) | Stack profiles, shared DB patterns, strangler-fig cutover |
| 09 | [Human Artifacts](docs/09-human-artifacts.md) | Overview, RBAC, data model, C4, sequence, deployment and other diagrams |
| 10 | [Operate & Self-Improve](docs/10-operate-and-improve.md) | Post-production bug fixing, kit feedback lifecycle |
| 11 | [Implementation Roadmap](docs/11-roadmap.md) | How to build LMK itself, in increments, and open decisions |
| 12 | [Test Readiness](docs/12-test-readiness.md) | Getting test accounts, data, sandboxes and other oracle prerequisites upfront |
| 13 | [Critique Loops](docs/13-critique-loops.md) | Independent critic + fix rounds per phase before its gate; stop rules, disputes, escalation |
| 14 | [Hosting & Deployment](docs/14-hosting-and-deployment.md) | Kit vs engagement control planes; local, self-hosted and SaaS (split-plane) modes; storage and model endpoint choices |
| 15 | [Agent Runtimes & Progress](docs/15-agent-runtimes-and-progress.md) | Runtime adapters (Cursor, Claude, OpenAI, Codex, Copilot), background execution, how users follow the workflow |
| 16 | [Local Mode](docs/16-local-mode.md) | **Runnable today**: the `lmk` CLI driving Copilot/Codex/Claude CLIs from intake and discovery through characterization, browser flows, design, build and parity for a slice of the app, with critique loops |
| 17 | [Human Interfaces](docs/17-human-interfaces.md) | Web console and `lmk` CLI parity for operators, SMEs, environment owners and approvers; roles, sign-in, exposure, audit |
| 18 | [Java Struts + Angular e2e](docs/18-e2e-java-angular.md) | Run the kit on a Struts/JSP + legacy Angular estate, target React/NestJS, and e2e-test the path |

## Scaffold

```text
kit.config.example.yaml         # per-engagement configuration (sources, stack, thresholds, autonomy)
workflow/pipeline.yaml          # phase graph: agents, inputs, outputs, critique loops, gates
workflow/critique-rubrics.yaml  # per-phase critique criteria
schemas/                        # JSON Schemas: canonical spec model (feature), question, parity scenario
templates/                      # Spec Kit spec extension, question pack, ADR, project skill, parity report
stacks/                         # target stack profiles (react-nestjs-mongo is the default)
agents/                         # agent role cards (prompts + tools + contracts)
```

## Try it now (local mode, implemented)

```bash
pip install -e .                             # installs the `lmk` command (Python 3.10+)
lmk init C:\path\to\your\app                 # workspace outside the app; the app is never written
lmk doctor --smoke                           # checks git + Copilot/Codex/Claude CLIs with a trivial agent task
lmk run --until P1 --detach && lmk watch     # intake + discovery with critique loops, background, live progress
```

Today this covers P0–P11 for a configured slice of a TypeScript/Next.js/Prisma app, with critique loops: discovery,
golden scenarios and browser flows recorded against legacy, design, the question pack, parity-driven builds, a final parity
report, incident-to-scenario operate, and a retrospective. P9 writes a go/no-go report instead of deploying. Details, safety
model and limits: [16](docs/16-local-mode.md). Self-hosted mode (Postgres, Control API, console, `k8s-job` workers) is on the
`self-hosted` branch; see the [roadmap](docs/11-roadmap.md) and [14](docs/14-hosting-and-deployment.md).

## Quick start (target CLI experience)

```bash
lmk init --config kit.config.yaml            # P0: connect sources, verify read-only access
lmk run --until questions                    # P1–P4: discover, characterize, design → emits ONE question pack
lmk answer questions/pack-001.xlsx           # SME answers ingested; affected artifacts auto-invalidated
lmk run --until release                      # P5–P8: plan, foundation, pilot, feature factory, parity
lmk release --wave 1                         # P9: strangler cutover (human approval gate)
lmk operate                                  # P10: incident → repro vs legacy → spec delta → fix
lmk retro                                    # P11: kit self-improvement proposals
```

Self-hosted and SaaS engagements use the same commands in remote mode against the engagement's Control API.
Every console action has a CLI counterpart, for SMEs and approvers too ([17](docs/17-human-interfaces.md)):

```bash
lmk login https://lmk.acme.internal          # client SSO (device code)
lmk inbox                                    # what is waiting on me
lmk answer Q-017 --option add-senior-tier    # SME answers one question
lmk approve REL-wave-1 --comment "go"        # release approver signs off wave 1
```

## License

This repository is released under the MIT License. See [LICENSE](LICENSE).

