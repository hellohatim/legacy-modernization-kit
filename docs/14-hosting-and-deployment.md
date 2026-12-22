# 14 — Hosting and Deployment

LMK is deployed in one of three modes. All three run the same kit code; they differ in where the
**engagement control plane** (orchestrator, question broker, approvals) and the **execution plane** (agent
workers, connectors, stores, parity lab) live relative to the client's security boundary.

## 1. Two control planes

| Plane | Owner | Holds | Never holds |
|---|---|---|---|
| **Kit control plane** | Kit vendor, multi-tenant | Versioned kit releases (tech packs, stack profiles, agent cards, rubrics, skills), benchmark runner, Kit Curator, anonymized telemetry intake | Any client code, data, evidence, specs or questions |
| **Engagement control plane** | Per engagement | Orchestrator, Question Broker + SME portal, approvals, budgets, workspace git repo | — |
| **Execution plane** | Per engagement, in the client boundary | Agent workers, connectors / MCP servers, evidence lake, graph, vector index, parity lab | — |

Why the split:

- Raw evidence and PII must not leave the client boundary ([01 §8](01-architecture.md#8-security-and-compliance)),
  and client data never flows into the kit ([10](10-operate-and-improve.md)).
- Legacy databases, APM, ticketing and UAT environments sit on private networks, so workers must run inside
  them.
- The only links to the kit control plane are **outbound from the client**: pull a pinned kit release, push
  opt-in anonymized metrics. Nothing from the vendor side calls into the client.

## 2. Mode overview

| | Local | Self-hosted (default for real engagements) | SaaS (split-plane) |
|---|---|---|---|
| Engagement control plane | `lmk` CLI + state machine on git | Temporal + Postgres + portal in client cluster | Vendor-hosted Temporal + console + portal |
| Execution plane | Local subprocesses, git worktrees | Ephemeral K8s Job pods in client VPC | `lmk-runner` + worker pods in client VPC |
| Stores (evidence, graph, vectors) | Local disk, embedded | Client object store + embedded/Neo4j graph | Client VPC only |
| SME interaction | Markdown / Excel packs, `lmk answer` | Portal behind client SSO | Hosted portal, payloads decrypted via client codec |
| Concurrency | 2–4 worktrees | 4–16 pods | Runner pods (+ optional P7 burst) |
| Inbound firewall rules | None (developer VPN) | None | None (outbound TLS 443 only) |
| Client ops burden | None | Medium (Helm, Terraform, Postgres, K8s) | Low (one runner deployment) |
| Use when | Kit development, benchmarks, M0–M3, small PoCs | Regulated or large engagements | Faster onboarding where the client accepts a vendor-hosted control plane |

## 3. Local

```mermaid
flowchart LR
  subgraph WS["Developer workstation"]
    CLI[lmk CLI + git state machine]
    W[Local agent subprocesses<br/>one git worktree each]
    ST[(evidence/ + Kùzu + LanceDB<br/>embedded files)]
    TG[Local target: Docker Compose / kind]
  end
  CLI --> W --> ST
  W --> TG
  W -- VPN, read-only --> SRC[Legacy repos, DBs, APM, tickets, UAT]
  W -- HTTPS --> LLM[Model endpoint]
  REG[Kit registry] -- pull pinned release --> CLI
```

- **Orchestrator:** custom state machine over `.lmk/state/` and git commits. No daemon.
- **Questions:** Markdown/Excel packs written to `questions/packs/`; answers ingested with `lmk answer`.
- **Stores:** embedded Kùzu (graph) and, if enabled, LanceDB or sqlite-vec (vectors). Both are rebuildable
  from `evidence/raw/` and `model/`.
- **Secrets:** `env://` or the developer's Vault CLI session.
- **Limits:** concurrency bound by the machine; a laptop is not a place to keep client data long term, so use
  masked evidence only and follow the engagement's `llm_data_policy`.

## 4. Self-hosted (single tenant in the client's account)

```mermaid
flowchart LR
  subgraph Client["Client cloud account / VPC"]
    subgraph CP["Engagement control plane"]
      ORC[Orchestrator<br/>Temporal + Postgres]
      QB[Question Broker + SME portal<br/>client SSO]
      GIT[(Workspace git repo)]
    end
    subgraph EP["Execution plane (K8s)"]
      W[Worker pods<br/>one worktree each, egress allowlist]
      MCP[MCP / connector pods]
      ST[(Object store, graph, vectors, Vault)]
      LAB[Parity lab<br/>legacy-lab + ephemeral target namespaces]
    end
    SRC[Legacy estate]
    LLM[Private model endpoint]
  end
  REG[Kit registry<br/>vendor] -- pull pinned release --> ORC
  ORC -. opt-in anonymized metrics .-> TEL[Telemetry<br/>vendor]
  ORC --> W --> MCP --> SRC
  W --> LLM
  W --> ST
  W --> LAB
  ORC <--> GIT
```

- **Install:** one Terraform module (network, object store, Postgres, KMS, workload identity) plus one Helm
  chart (orchestrator, broker/portal, worker controller, MCP gateway).
- **Orchestrator:** Temporal on client Postgres; engagements run for weeks with 4–16 parallel agents and need
  durable retries. Git stays the source of truth; Temporal holds leases and retry state, which can be rebuilt
  from git plus `.lmk/state/`.
- **Workers:** short-lived sandboxed pods, one per agent task. Egress limited to the model endpoint, the MCP
  gateway and the target repo. Read-only source credentials; lab write credentials only for the capabilities
  in the Provisioning Grant.
- **Secrets:** client Vault or cloud secret manager via workload identity; `vault://` references resolved on
  the worker, never in the control plane.
- **Parity lab:** the legacy lab often sits on-prem, so the runner needs a private link to it and to the
  ephemeral target namespaces.
- **Air-gapped clients:** mirror the kit registry into an internal OCI registry and git remote; telemetry is
  off.

## 5. SaaS (split-plane)

A pure SaaS, where workers run in the vendor's cloud, conflicts with the design: workers could not reach
`*.acme.local` sources and raw evidence would leave the boundary. The SaaS mode therefore hosts only the
**control plane**; a lightweight runner executes everything that touches client systems.

```mermaid
flowchart LR
  subgraph Vendor["LMK cloud (multi-tenant)"]
    CPV[Control API + managed Temporal]
    UI[Console + SME portal]
    RELAY[Job relay]
    REG[Kit registry + curator + benchmarks]
    BURST[Optional P7 cloud sandboxes]
  end
  subgraph Client["Client VPC"]
    RUN[lmk-runner + payload codec server<br/>holds client KMS key]
    W[Worker + MCP pods]
    ST[(Object store, graph, vectors, Vault, git)]
    LAB[Legacy sources, parity lab, model endpoint]
  end
  RUN -- outbound TLS 443, poll --> RELAY
  CPV <--> RELAY
  RUN --> W --> ST
  W --> LAB
  UI -. decrypt via client codec .-> RUN
  BURST -. P7 only, if code policy allows .-> CPV
```

- **What the vendor sees:** phase graph, unit status, budgets, artifact pointers (`FEAT-012@sha`,
  `CRT-044`) and ciphertext. Workflow payloads are envelope-encrypted by a payload codec running in the
  client VPC with a client-held key; the SME portal decrypts in the browser through that codec.
- **What stays in the client VPC:** raw evidence, DB samples, oracle recordings, source repos, secrets, graph
  and vector stores, parity lab, and the model endpoint for any phase that touches them.
- **Runner:** polls for jobs over outbound TLS only, spawns worker pods, reports status. No inbound rules.
- **P7 burst (optional):** feature building needs only the target repo, a spec slice, the blueprint and the
  project skills. When `llm_data_policy.code: allowed` and `deployment.p7_cloud_burst: true`, P7 may run in
  vendor-hosted sandboxes for extra parallelism. Parity verification of those builds still runs on the
  client runner against the lab.
- **Phases that never burst:** P0–P6, P8–P10 (discovery, readiness, characterization, parity, release,
  operate).

## 6. Where each phase runs

| Phases | Touches | Local | Self-hosted | SaaS |
|---|---|---|---|---|
| P0–P1 Intake, discovery, critique | Repos, DBs, APM, tickets, raw evidence | Laptop | In-VPC workers | In-VPC runner |
| P1b–P2 Readiness, characterization | Lab admin, lab DB, clock, sinks | Laptop → lab over VPN | In-VPC workers | In-VPC runner |
| P3–P5 Design, question pack, plan | Spec model, graph, SME portal | Laptop + Excel/Markdown | In-VPC workers + portal | In-VPC runner + hosted portal |
| P6 Foundation + pilot | Target repo, ephemeral env, oracle | Laptop + Docker | In-VPC workers | In-VPC runner |
| P7 Feature factory | Target repo, spec slice, blueprint | 2–4 worktrees | 4–16 pods | In-VPC pods, or P7 burst |
| P8–P10 Parity, release, operate | Ephemeral target, oracle, shadow traffic | Laptop runner | In-VPC pods | In-VPC runner + hosted approval gate |

## 7. One codebase, four seams

To avoid forking the kit per mode, code against four interfaces and select implementations in
`kit.config.yaml → deployment`:

| Interface | Local | Self-hosted / SaaS |
|---|---|---|
| `WorkflowBackend` | `git-local` | `temporal` |
| `WorkerDispatcher` | `local-worktree` | `k8s-job` (self-hosted), `runner-queue` (SaaS) |
| `GraphStore` | `kuzu-embedded` | `kuzu-embedded`, or `neo4j` for very large estates |
| `SecretResolver` | `env://` | `vault://` (resolved on the worker) |

## 8. Storage choices

Ingestion itself needs no database: connectors write masked raw evidence to `evidence/raw/` (or an object
store) and build code indexes as files.

- **Graph (required from discovery on):** the design relies on relationship queries (call slicing,
  triangulation, clustering, cross-repo links, stale propagation). Use an embedded store (Kùzu, or SQLite with
  recursive queries) by default; move to Neo4j/Memgraph only for very large estates or concurrent users. The
  graph is an index, rebuildable from `evidence/raw/` and `model/`.
- **Vector index (optional):** useful for tickets and docs (linking to features, glossary, semantic dedupe in
  the Question Broker, incident triage). For code, the graph, code indexes and text search are better. Use an
  embedded store (LanceDB or sqlite-vec) plus BM25 keyword search. Embedding is sending data to a model, so
  `llm_data_policy` applies: embed only masked text, or use a locally hosted embedding model.

## 9. Choosing a model endpoint

Independent of the deployment mode, each engagement picks one of:

| Endpoint | Fits |
|---|---|
| Vendor API directly | Local mode, non-sensitive sources |
| Private cloud endpoint (Bedrock, Azure OpenAI, Vertex) in the client VPC | Self-hosted and SaaS in regulated settings |
| Corporate LLM gateway | Clients that mandate a proxy for audit and DLP |

Configure a second model family for the critic (`agent_runtime.models.critic`, see [13](13-critique-loops.md))
on the same endpoint class.

## 10. Packaging

Container images (orchestrator, broker/portal, worker, runner, MCP gateway), a Helm chart, a Terraform
module, the `lmk` CLI, and the plugin bundle (skills, agents, commands). All artifacts are signed and
versioned with the kit; engagements pin a kit version.
