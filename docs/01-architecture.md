# 01 — Architecture

## 1. Goals and non-goals

**Goals**

1. Reverse-engineer a complete, evidence-backed functional + technical specification of a legacy system
   spanning one or more repositories.
2. Rebuild it on a selectable modern stack with **measurable behavioural parity**.
3. Keep SME involvement to a small number of batched, high-value decisions.
4. Produce human-grade documentation (overview, RBAC, data model, C4, sequence, deployment, …) as a by-product.
5. Remain useful after go-live: bug fixing, spec maintenance, and continuous self-improvement of the kit.

**Non-goals**

- Line-by-line transpilation. LMK re-implements *behaviour*, not code structure.
- Replacing SMEs for genuinely business-level decisions (e.g. "should this legacy bug be preserved?").
- Running against production with write access. All harvesting is read-only; parity runs use isolated environments.

## 2. Design principles

| # | Principle | Consequence |
|---|---|---|
| P1 | **Evidence-first** | No spec element exists without ≥1 evidence link. Confidence is computed, not asserted. |
| P2 | **Spec is the source of truth** | Code is generated from specs; bugs are fixed in the spec first, then code. |
| P3 | **Legacy is the oracle** | Expected results come from running the legacy app, not from an agent's interpretation. |
| P4 | **Assume and proceed** | Uncertainty produces a `Question` with a default; nothing blocks on a human. |
| P5 | **Batch the humans** | All questions flow through one broker and are released in as few packs as possible (target: one). |
| P6 | **Vertical slices** | The unit of delivery is a feature, end-to-end, with its own parity suite. |
| P7 | **Pilot before factory** | One representative feature is built first to derive the blueprint and project-specific skills. |
| P8 | **Idempotent, resumable phases** | Every phase reads/writes the workspace in git; any phase can be re-run after an upstream change. |
| P9 | **Pluggable everything** | Sources, legacy tech packs, spec formats, target stacks and agent runtimes are plugins. |
| P10 | **Measured self-improvement** | Kit changes are accepted only if they improve benchmark scores without regressions. |
| P11 | **Interface parity** | Every human action in the web console has an `lmk` CLI command, for every role; both are clients of one Control API. |

## 3. Logical architecture

```mermaid
flowchart LR
  subgraph Sources
    GH[GitHub repos]
    DB[(Legacy DBs)]
    RT[Runtime traffic / HAR / proxy]
    OBS[Logs / APM / traces]
    TK[Tickets: Jira / ServiceNow / GH Issues]
    DOC[Docs: Confluence / wiki / PDFs]
    UI[Live legacy UI crawl]
  end

  subgraph Harvest["Harvest layer (connectors + legacy tech packs)"]
    C1[Code indexers<br/>tree-sitter, SCIP, tech-pack parsers]
    C2[Schema + data profilers<br/>PII-masked sampling]
    C3[Traffic + trace ingestors]
    C4[Ticket + doc miners]
    C5[UI crawler<br/>Playwright]
  end

  subgraph Knowledge["Knowledge layer"]
    RAW[(Raw evidence lake)]
    KG[(Evidence knowledge graph)]
    VEC[(Vector index)]
  end

  subgraph Synthesis["Synthesis layer"]
    CSM[Canonical Spec Model]
    QB[Question Broker]
    ART[Human artifact generator]
  end

  subgraph Delivery["Delivery layer"]
    DES[Design + ADRs]
    PLN[Plan + waves]
    PIL[Pilot + blueprint + project skills]
    FAC[Feature factory<br/>parallel agents in worktrees]
  end

  subgraph Verify["Verification layer"]
    GLD[Golden scenarios<br/>recorded vs legacy]
    PAR[Parity runner + comparators]
  end

  subgraph Ops["Operate & learn"]
    INC[Incident → repro → spec delta → fix]
    CUR[Kit curator + benchmark]
  end

  Sources --> Harvest --> RAW --> KG
  RAW --> VEC
  KG --> CSM
  CSM --> QB
  CSM --> ART
  CSM --> GLD
  CSM --> DES --> PLN --> PIL --> FAC
  DES --> QB
  FAC --> PAR
  GLD --> PAR
  PAR --> QB
  PAR --> INC
  INC --> CSM
  QB -. answers invalidate .-> CSM
  Ops --> CUR
  FAC --> CUR
  QB --> CUR
```

## 4. Components

| Component | Responsibility | Implementation notes |
|---|---|---|
| **Orchestrator** | Executes the phase graph as a durable state machine; hands out tasks (agent runs and checks); enforces gates; resumes after failure. | One custom engine in every mode. Local: state in `.lmk/state/` and `.lmk/ledger.jsonl`, artifacts committed to the workspace git repo. Self-hosted and SaaS: the same engine as a service, one per engagement, with state, events and the job queue in Postgres ([14 §11](14-hosting-and-deployment.md#11-orchestrator-state-and-tasks)). The phase graph is specified in `workflow/pipeline.yaml`; local mode currently encodes it in `lmk/pipeline.py`. |
| **Control API** | The only write path for people: answers, readiness items, approvals, run control, budgets. Enforces RBAC and audits every action. | Self-hosted and SaaS. Every action is a function in the shared operations layer (`lmk.ops`); the API adds sign-in, RBAC and audit, and in local mode the CLI calls the same functions in-process. OpenAPI-defined; each human action maps to a console route and a CLI command. See [17](17-human-interfaces.md). |
| **Web console + SME portal** | Progress, inbox, question cards, readiness forms, approval queue, budget controls. | Self-hosted (internal ingress, client SSO) and SaaS. Client of the Control API only. |
| **`lmk` CLI** | Same actions as the console for every role (operators, SMEs, environment owners, approvers), plus local runs. | Embedded mode (local, over the workspace) or remote mode (Control API, OIDC device-code login). See [17](17-human-interfaces.md). |
| **Agent runtime adapter** | Runs an agent role with a prompt, tools and a contract (inputs/outputs schema). | Adapters for Cursor SDK (local + cloud agents), Claude Agent SDK, OpenAI Agents, Codex, GitHub Copilot SDK (local) and Copilot cloud agent. VS Code Copilot is supported as an interactive client via MCP + custom agents. Selected per engagement or per phase in config. See [15](15-agent-runtimes-and-progress.md). |
| **Tool plane (MCP)** | Uniform tool access for agents. | MCP servers: GitHub, Jira/ServiceNow, Datadog/Splunk/ELK/OTel, read-only SQL, Mongo, Playwright, diagram renderer, LMK graph query. |
| **Connectors** | Pull raw evidence from each source. | Read-only credentials, incremental sync, PII masking at ingestion. |
| **Legacy tech packs** | Parsers, pattern catalogs and extraction skills for a legacy platform. | e.g. `java-spring-mvc`, `java-struts`, `dotnet-webforms`, `dotnet-wcf`, `cobol-cics-jcl`, `oracle-forms-plsql`, `php-laravel`, `vb6`, `powerbuilder`. |
| **Evidence graph** | Normalized, queryable model of the legacy system with provenance. Needed from discovery onward; ingestion itself only writes files. | Embedded Kùzu (or SQLite) by default; Neo4j / Memgraph for very large estates. Rebuildable from `evidence/raw/` + `model/`. Schema in [03](03-discovery.md). |
| **Vector index (optional)** | Semantic search over tickets and docs: feature linking, glossary, Question Broker dedupe, incident triage. Not used for code. | Embedded LanceDB / sqlite-vec + BM25. Embedding counts as sending data to a model (`llm_data_policy`). See [14](14-hosting-and-deployment.md). |
| **Canonical Spec Model (CSM)** | Format-neutral spec: features, rules, entities, roles, integrations, NFRs, scenarios. | JSON Schema in `schemas/spec-model.schema.json`; stored as YAML per feature. |
| **Spec adapters** | Render CSM into Spec Kit, OpenSpec, Kiro, BMAD; parse back edits. | Round-trip safe via stable IDs. See [04](04-spec-model.md). |
| **Question Broker** | Collects, dedups, auto-resolves, ranks, batches SME questions; propagates answers. | See [05](05-question-broker.md). |
| **Parity harness** | Golden scenarios, dual adapters (legacy/target), comparators, scoring. | See [06](06-parity-harness.md). |
| **Critique engine** | Runs each phase's critique loop (deterministic checks → independent critic → fix/dispute) before its gate. | Rubrics in `workflow/critique-rubrics.yaml`. See [13](13-critique-loops.md). |
| **Stack profiles** | Target scaffolds, conventions, skills, deployment templates. | See [08](08-stacks-and-data.md). |
| **Artifact generator** | Diagrams and human documents from the graph + CSM. | Mermaid, C4-PlantUML / Structurizr DSL, rendered into a docs site. See [09](09-human-artifacts.md). |
| **Kit curator** | Mines telemetry and corrections; proposes and evaluates kit changes. | See [10](10-operate-and-improve.md). |

## 5. Agent roster

Each role has a card in `agents/<role>.md` with: purpose, inputs, outputs (schema), tools, guardrails,
and "done" criteria. Agents never talk to humans directly — only via the Question Broker.

| Phase | Agent | Main output |
|---|---|---|
| All | **Orchestrator** | Run state, gate decisions, escalations |
| P1–P10 | **Critic** | Rubric-based findings per phase unit; verifies fixes ([13](13-critique-loops.md)) |
| P1 | **Code Archaeologist** (per repo / tech pack) | Entry points, call graphs, rules, data access, dead-code candidates |
| P1 | **Data Analyst** | Physical + logical data model, constraints, enums, implicit rules from data |
| P1 | **Runtime Analyst** | Observed journeys, endpoint usage, NFR baselines, integration traffic |
| P1 | **Ticket & Doc Miner** | Known defects, edge cases, business vocabulary, rule hints |
| P1 | **UI Cartographer** | Screen inventory, navigation map, field/validation catalog |
| P1 | **Feature Cartographer** | Capability map + feature inventory (clusters entry points into features) |
| P1 | **Spec Synthesizer** | As-is CSM per feature with evidence + confidence |
| P1b | **Readiness Planner** | Prerequisite manifest, self-provisioned test env, residual Readiness Pack |
| P2 | **Characterization Author** | Golden scenarios + legacy adapter; records legacy oracle results |
| P3 | **Solution Architect** | Target architecture, mapping legacy→target, ADRs with open questions |
| P3 | **Diagram Author** | All human artifacts |
| P4 | **Question Broker** | Question pack, answer ingestion, invalidation |
| P5 | **Planner** | Foundation epic, waves, task graph, spec-format plans/tasks |
| P6 | **Foundation Builder** | Scaffold, auth/RBAC, cross-cutting concerns, CI/CD, IaC |
| P6 | **Blueprint Extractor** | Blueprint + generated project-specific skills |
| P7 | **Feature Builder** (N parallel) | Vertical slice implementation in an isolated worktree |
| P7 | **Reviewer** | Code review vs spec, constitution, blueprint |
| P8 | **Parity Judge** | Diff classification, parity score, fix tasks |
| P9 | **Release Manager** | Routing config, shadow traffic, cutover plan |
| P10 | **Incident Fixer** | Repro vs legacy, spec delta, fix, new golden scenario |
| P11 | **Kit Curator** | Kit improvement proposals with benchmark evidence |

## 6. Modernization workspace layout

One workspace repository per engagement (the target code may live inside it or in separate repos).

```text
modernization-<app>/
├── kit.config.yaml
├── .lmk/
│   ├── state/                 # orchestrator run state (local mode; Postgres in self-hosted and SaaS)
│   ├── ledger.jsonl           # append-only run/phase/critique event log (schemas/run-event.schema.json)
│   ├── runs/                  # per-run transcripts (stay in the client boundary, retention-limited)
│   └── cache/
├── evidence/
│   ├── raw/                   # harvested, masked raw evidence (git-lfs or object store pointer)
│   ├── graph/                 # graph export (for diffing / reproducibility)
│   └── reports/               # per-source harvest reports, coverage stats
├── model/                     # Canonical Spec Model (source of truth)
│   ├── app.yaml               # app-level: actors, roles, glossary, NFRs, integrations
│   ├── entities/ENT-*.yaml
│   └── features/FEAT-*.yaml
├── specs/                     # rendered spec-framework output (Spec Kit by default)
├── .specify/memory/constitution.md
├── design/
│   ├── target-architecture.md
│   ├── mapping/               # legacy→target component, entity, endpoint maps
│   └── adr/ADR-*.md
├── questions/
│   ├── open/Q-*.yaml
│   ├── packs/pack-001.{md,xlsx,html}
│   └── answers/
├── approvals/                 # gate decisions (release, architecture, budget): approver, time, comment
├── plan/                      # waves, task graph, foundation epic
├── parity/
│   ├── scenarios/SCN-*.yaml   # business-level golden scenarios
│   ├── adapters/{legacy,target}/
│   ├── oracle/                # recorded legacy results
│   └── reports/
├── critique/<phase>/<unit>/   # critique rounds, findings, stop reasons
├── skills/project/            # generated project-specific skills
├── docs-site/                 # generated human artifacts (MkDocs/Docusaurus)
└── target/                    # target app (or git submodules / separate repos)
```

## 7. Traceability

Every artifact has a stable ID and typed links. The graph lets any change be traced forwards (impact) and
backwards (justification).

```text
EVD-* (evidence) ──supports──► BR-* / ENT-* / ROLE-* / INT-* / NFR-*
                               │
                               └──part-of──► FEAT-* ──verified-by──► SCN-* ──result──► PAR-*
                                               │
                                               ├──decided-by──► ADR-* ◄──answers── Q-*
                                               └──implemented-by──► TASK-* ──► commit / PR
```

Consequences:

- **Answer propagation:** when an SME answers `Q-017`, every artifact downstream of it is marked stale and the
  orchestrator re-runs only the affected phases for only the affected features.
- **Coverage reporting:** % of legacy entry points mapped to features, % of features with golden scenarios,
  % of rules with ≥2 corroborating evidence sources, % of scenarios passing parity.
- **Audit:** every line of target code can be traced to a spec element and the legacy evidence behind it.

## 8. Security and compliance

Where the components run (local, self-hosted, SaaS split-plane) is described in
[14 — Hosting and Deployment](14-hosting-and-deployment.md).

- Read-only credentials for all sources; secrets via vault references in config, never committed.
- PII/PCI masking at ingestion (column classifiers + log scrubbers); raw data never leaves the configured boundary.
- Option to run models in a private endpoint / VPC; per-source "may be sent to LLM" policy flags.
- Parity environments use masked or synthetic data snapshots.
- Every agent action is logged to `.lmk/ledger.jsonl` (who/what/why/evidence) for audit.
- People act only through the Control API, whether from the console or the CLI: same RBAC (roles mapped to
  client IdP groups), the same audit record with actor and channel, separation of duties for release
  approvals, and no service token can answer questions or approve gates ([17](17-human-interfaces.md)).
- In self-hosted mode the console and Control API sit behind the client's internal ingress and SSO only;
  platform operators manage the cluster and Postgres with their own tooling and have no engagement access.
