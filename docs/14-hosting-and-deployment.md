# 14 — Hosting and Deployment

LMK is deployed in one of three modes. All three run the same kit code; they differ in where the
**engagement control plane** (orchestrator, question broker, approvals) and the **execution plane** (agent
workers, connectors, stores, parity lab) live relative to the client's security boundary.

## 1. Two control planes

| Plane | Owner | Holds | Never holds |
|---|---|---|---|
| **Kit control plane** | Kit vendor, multi-tenant | Versioned kit releases (tech packs, stack profiles, agent cards, rubrics, skills), benchmark runner, Kit Curator, anonymized telemetry intake | Any client code, data, evidence, specs or questions |
| **Engagement control plane** | Per engagement | Control API, orchestrator, Question Broker, approvals, budgets, web console + SME portal, workspace git repo | — |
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
| Engagement control plane | `lmk` CLI (embedded) + file-based state machine, artifacts in git | Control API + orchestrator service + Postgres + console in client cluster | Vendor-hosted Control API + orchestrator service + Postgres + console |
| Execution plane | Local subprocesses, git worktrees | Ephemeral K8s Job pods in client VPC | `lmk-runner` + worker pods in client VPC |
| Stores (evidence, graph, vectors) | Local disk, embedded | Client object store + embedded/Neo4j graph | Client VPC only |
| Human interfaces ([17](17-human-interfaces.md)) | `lmk` CLI (embedded); SMEs get Markdown / Excel pack files | Web console + SME portal and `lmk` CLI (remote), both through the Control API on internal ingress, client SSO | Hosted console and `lmk` CLI (remote); client content decrypted via the client codec |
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

- **Orchestrator:** custom state machine (`workflow_backend: git-local`): progress in `.lmk/state/state.json`,
  events in `.lmk/ledger.jsonl`, artifacts committed to the workspace git repo. No daemon and no database.
- **Human interfaces:** the CLI runs in embedded mode: it calls the same operations as the Control API
  (§7), in-process, against the workspace on disk. There is no server or console. Packs are written to `questions/packs/` as Markdown/Excel files for SMEs, and answers are ingested
  with `lmk answer`. Approvals (`lmk approve`) are recorded with the git identity.
- **Stores:** embedded Kùzu (graph) and, if enabled, LanceDB or sqlite-vec (vectors). Both are rebuildable
  from `evidence/raw/` and `model/`.
- **Secrets:** `env://` or the developer's Vault CLI session.
- **Limits:** concurrency bound by the machine; a laptop is not a place to keep client data long term, so use
  masked evidence only and follow the engagement's `llm_data_policy`.

## 4. Self-hosted (single tenant in the client's account)

```mermaid
flowchart LR
  subgraph Users["Client network / VPN"]
    PPL[Operators, SMEs, approvers<br/>browser or lmk CLI]
    PLAT[Platform operators]
  end
  subgraph Client["Client cloud account / VPC"]
    ING[Internal ingress<br/>client SSO]
    subgraph CP["Engagement control plane"]
      API[Control API<br/>RBAC, audit]
      CON[Web console + SME portal]
      ORC[Orchestrator service<br/>one per engagement]
      PG[(Postgres<br/>state, events, job queue)]
      QB[Question Broker]
      GIT[(Workspace git repo<br/>client git server)]
    end
    subgraph EP["Execution plane (K8s)"]
      W[Worker pods<br/>one Job per task, egress allowlist]
      MCP[MCP / connector pods]
      ST[(Object store, graph, vectors, Vault)]
      LAB[Parity lab<br/>check pods with database + legacy sidecars]
    end
    SRC[Legacy estate]
    LLM[Private model endpoint]
  end
  PPL --> ING --> CON --> API
  ING --> API
  PLAT -- Helm, kubectl --> CP
  API --> ORC
  API --> QB
  ORC <--> PG
  W --> PG
  REG[Kit registry<br/>vendor] -- pull pinned release --> ORC
  ORC -. opt-in anonymized metrics .-> TEL[Telemetry<br/>vendor]
  ORC --> W --> MCP --> SRC
  W --> LLM
  W --> ST
  W --> LAB
  ORC <--> GIT
  W <--> GIT
```

- **Install:** one Terraform module (network, object store, Postgres, KMS, workload identity) plus one Helm
  chart (Control API, console/portal, orchestrator, broker, worker controller, MCP gateway).
- **Human access:** operators, SMEs and approvers use the web console or the `lmk` CLI in remote mode. Both
  go through the Control API on one internal hostname (for example `lmk.acme.internal`) behind the client's
  private ingress and SSO, with the same RBAC, and every console action has a CLI command. Nothing is
  exposed publicly, and nothing calls in from the vendor. Platform operators manage the cluster and Postgres
  with their own tooling (Helm, `kubectl`) and have no engagement endpoint. See [17](17-human-interfaces.md).
- **Orchestrator:** one orchestrator process per engagement, with its state in the client's Postgres (§11).
  Engagements run for weeks with 4–16 parallel agents; a lease in Postgres ensures only one orchestrator drives
  an engagement, and a restarted orchestrator resumes from Postgres. The workspace repo on the client's git
  server stays the source of truth for artifacts; Postgres holds progress, events, the job queue and human
  decisions.
- **Workers:** short-lived sandboxed pods, one Kubernetes Job per task (an agent run or a check, §11). Egress
  limited to the model endpoint, the MCP gateway, the workspace repo and the target repo. Read-only source
  credentials; lab write credentials only for the capabilities in the Provisioning Grant.
- **Worker image:** the worker runs the selected agent runtime itself, so the image contains the `lmk` worker
  entrypoint, git, the target stack's toolchains and the runtime for every provider in
  `agent_runtime` (including overrides): the headless CLI binary for CLI-driven runtimes (Copilot CLI, Codex
  CLI, Claude Code) or the SDK package for in-process ones. Runtimes are configured for the private model
  endpoint (BYOK), since worker egress does not allow the vendor's default endpoint. Runtimes authenticate
  headlessly with API keys or tokens from the secret store: the interactive sign-in used on a laptop does not
  work in a pod, and per-person subscription quotas do not fit a shared cluster. Cloud runtimes need nothing
  in the image. A base image carries the runtimes, git and Playwright; one image per target stack adds its
  toolchain. Images are versioned and signed with the kit release.
- **Secrets:** client Vault or cloud secret manager via workload identity; `vault://` references resolved on
  the worker, never in the control plane.
- **Parity lab:** checks (build, scenario replay, browser flows) run in a pod with the throwaway test database
  and the legacy app as sidecar containers. The legacy image is built once per pinned commit by a build Job and
  pushed to the client registry, so every check gets an isolated copy and checks need no shared lock. Where the
  legacy lab must stay on-prem, the runner needs a private link to it and to the ephemeral target namespaces.
- **Air-gapped clients:** mirror the kit registry (including worker images and the `lmk` CLI packages) into
  an internal OCI registry, package repository and git remote; telemetry is off.

## 5. SaaS (split-plane)

A pure SaaS, where workers run in the vendor's cloud, conflicts with the design: workers could not reach
`*.acme.local` sources and raw evidence would leave the boundary. The SaaS mode therefore hosts only the
**control plane**; a lightweight runner executes everything that touches client systems.

```mermaid
flowchart LR
  subgraph Vendor["LMK cloud (multi-tenant)"]
    CPV[Control API + orchestrator + Postgres]
    UI[Console + SME portal]
    CLI[lmk CLI, remote mode]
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
  UI --> CPV
  CLI --> CPV
  UI -. decrypt via client codec .-> RUN
  CLI -. decrypt via client codec .-> RUN
  BURST -. P7 only, if code policy allows .-> CPV
```

- **What the vendor sees:** phase graph, unit status, budgets, artifact pointers (`FEAT-012@sha`,
  `CRT-044`) and ciphertext. Job payloads and any client content stored in the vendor's Postgres are
  envelope-encrypted by a payload codec running in the client VPC with a client-held key; the SME portal
  decrypts in the browser through that codec.
- **Human interfaces:** the hosted console and the `lmk` CLI in remote mode both call the vendor Control API,
  with the client IdP federated for sign-in. The CLI decrypts client content through the same codec as the
  browser, so reading question text or evidence needs a network path to the client VPC; statuses and counts
  do not ([17 §5](17-human-interfaces.md#5-network-exposure-and-sign-in)).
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
| P3–P5 Design, question pack, plan | Spec model, graph, SME portal / CLI | Laptop + Excel/Markdown | In-VPC workers + portal / CLI | In-VPC runner + hosted portal / CLI |
| P6 Foundation + pilot | Target repo, ephemeral env, oracle | Laptop + Docker | In-VPC workers | In-VPC runner |
| P7 Feature factory | Target repo, spec slice, blueprint | 2–4 worktrees | 4–16 pods | In-VPC pods, or P7 burst |
| P8–P10 Parity, release, operate | Ephemeral target, oracle, shadow traffic | Laptop runner | In-VPC pods | In-VPC runner + hosted approval gate |

## 7. One codebase, five seams

To avoid forking the kit per mode, code against five interfaces and select implementations in
`kit.config.yaml → deployment`:

| Interface | Owns | Local | Self-hosted / SaaS |
|---|---|---|---|
| `WorkflowBackend` | Progress state, events, ID counters, named locks, stop requests, active runs | `git-local` (files in `.lmk/`) | `postgres` |
| `WorkerDispatcher` | Running one task (agent run or check) and returning its commit and result | `inline` (default: in the workspace, guarded by a before/after scan) or `local-worktree` (one git worktree per task) | `k8s-job` (self-hosted), `runner-queue` (SaaS) |
| `ParityLab` | The test database, legacy app and target app a check runs against | `local` (processes and a database container on the machine) | `k8s-pod` (sidecars in the check's pod) |
| `GraphStore` | The evidence graph | `sqlite-embedded` (built) or `kuzu-embedded` | the same, or `neo4j` for very large estates |
| `SecretResolver` | Secret references in config | `env://` | `vault://` (resolved on the worker) |

Above the seams sits one **operations layer** (`lmk.ops`). Every human or operator action (run, stop, status,
answer, retry, reopen, approve, ...) is one function there. In local mode the CLI calls these functions
in-process. In self-hosted and SaaS mode the Control API exposes them, adding sign-in, RBAC and audit, and the
remote CLI and the web console call the API. An action therefore behaves the same from every client, and a test
fails if an operation lacks a CLI command or an API route ([17 §1](17-human-interfaces.md#1-one-api-two-clients)).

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

Which agent runtimes are eligible in each mode (local SDKs vs cloud agents), how agents run in the
background, and how users follow progress are covered in [15](15-agent-runtimes-and-progress.md).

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

Container images (Control API, console/portal, orchestrator, broker, worker, runner, MCP gateway), a Helm
chart, a Terraform module, the `lmk` CLI (signed `pipx` package plus standalone binaries for operators, SMEs
and approvers; embedded and remote modes, see [17 §7](17-human-interfaces.md#7-distribution)), and the
plugin bundle (skills, agents, commands). All artifacts are signed and versioned with the kit; engagements
pin a kit version.

## 11. Orchestrator, state and tasks

The same engine runs in every mode. What changes is where its state lives (`WorkflowBackend`) and where its
tasks run (`WorkerDispatcher`, `ParityLab`).

### 11.1 State

| | Local (`git-local`) | Self-hosted / SaaS (`postgres`) |
|---|---|---|
| Progress: phases, units, ID counters | `.lmk/state/state.json` | `phases`, `units` and `counters` tables |
| Events | `.lmk/ledger.jsonl` | Append-only `events` table; `lmk watch` and the console follow it through `LISTEN/NOTIFY` |
| Questions, answers, approvals | Files under `questions/` and `approvals/` | Tables, also committed to the workspace repo |
| Locks | Lock files under `.lmk/locks/`, held across processes (an `lmk answer` during a run cannot overwrite or be overwritten) | Postgres advisory locks |
| Stop request, active run | `.lmk/STOP`, `.lmk/run.pid` | Columns on the engagement's lease row |
| Job queue | None (tasks run as local processes) | `jobs` table; workers claim jobs with `SELECT ... FOR UPDATE SKIP LOCKED` |
| Artifacts | Workspace git repo on disk | Workspace git repo on the client's git server |

Each engagement keeps its state in exactly one place. `lmk migrate --state-db <url-or-env://NAME>` imports a
local engagement's state, event history and approval files into Postgres and switches the workspace config to
the shared backend. `--workspace-repo` also pushes the workspace to the git server, so an engagement started on
a laptop can move to the shared server without starting over.

The Control API (`python -m lmk.api --workspace <dir>`) exposes the operations layer over HTTP. Sign-in is OIDC
(device code for the CLI); roles come from group claims mapped in `access.roles`. Every mutating call is a
`human.*` event. Approvals are written to `approvals/` and, on Postgres, to the `approvals` table. The remote
CLI uses `lmk login`, `lmk context use`, and the same commands as local mode. For development,
`docker compose -f docker-compose.dev.yml up -d` starts Postgres on port 55441.

Status: the `postgres` backend is built (`lmk/pgbackend.py`) and passes the same backend contract tests and the
same fixture pipeline as the file backend. Select it with `deployment.workflow_backend: postgres` and
`deployment.state_db` (a connection URL, or `env://NAME` / `vault://mount/path#key`) and install the driver with
`pip install "lmk[postgres]"`. Tables: `engagements` (one row per
engagement, carrying the stop request and the active runner's host, process id and heartbeat), `phases`, `units`,
`counters` and `events`. Each change is one atomic statement that merges JSON, so concurrent writers never overwrite
each other. Locks are advisory locks held on their own connection, so a crashed process cannot leave one behind. A
runner on another machine counts as alive while its heartbeat is under 90 seconds old, and `lmk stop --now` refuses
to kill a process that is not on the local machine.

The orchestrator service (`python -m lmk.orchestrator --workspace <dir>`) holds a lease on the engagement row
(`lease_host`, `lease_pid`, `lease_beat`, renewed every 10 seconds, expired after 45). A second orchestrator
refuses to start while the lease is live. `lmk run` on a Postgres engagement enqueues a `jobs` row; the
orchestrator claims it with `FOR UPDATE SKIP LOCKED` and runs the pipeline. If no orchestrator is up, `lmk run`
starts one that exits after a short idle period. Jobs left running by a dead orchestrator are requeued when the
replacement takes the lease. Schema version 3 adds the lease columns, `jobs`, `approvals` and `paused`.

### 11.2 One orchestrator per engagement

An orchestrator process holds a lease row for its engagement and renews it periodically. A second orchestrator
refuses to start while the lease is live. If the process dies, the lease expires and the replacement (restarted
by Kubernetes) resumes from Postgres with the same rules as local mode: finished units are skipped and units in
flight restart from their last valid artifact. Timers such as question-pack deadlines are rows the orchestrator
checks on every loop.

### 11.3 Tasks

Every piece of work the orchestrator hands out is a **task**: an agent run (producer, critic or fixer) or a
check (build, scenario replay, browser flows). A task records the workspace commit it starts from, the paths it
may write, its inputs (prompt, check parameters, runtime and model) and, when done, its status, a commit on the
branch `tasks/<task-id>` and a structured result (findings, parity results, usage).

1. The orchestrator creates the task and the dispatcher starts it: in a git worktree under `.lmk/worktrees/`
   (local) or as a Kubernetes Job (self-hosted).
2. The worker checks out the starting commit, runs the agent or check, commits its changes to
   `tasks/<task-id>` and reports its result and events.
3. The orchestrator merges only the allowed paths into the workspace's main branch. Changes outside them are
   dropped and reported as a scope violation. Units write disjoint paths, so merges do not conflict; state and
   critique findings are written by the orchestrator alone.

Budgets, concurrency and stop requests stay with the orchestrator: the dispatcher never runs more than
`agent_runtime.max_parallel_agents` tasks, and a stop request lets in-flight tasks finish and starts no new ones.
Build caches (Cargo `target/`, `node_modules`) are not in git, so each worktree or pod shares a cache directory
(local) or cache volume (Kubernetes) per engagement instead of building from scratch.

Status: agent runs go through the dispatcher. `k8s-job` with `deployment.k8s_mode: local` runs `lmk.worker` on this
machine (tests and a laptop standing in for a cluster). Cluster mode pushes the starting commit, creates a Job that
clones the workspace repo, and merges `tasks/<id>`. `k8s-pod` uses sidecar URLs in `deployment.lab` when
`k8s_mode: cluster`, and the local processes otherwise. Images, the Helm chart, the Terraform module and the worker
egress NetworkPolicy live under `images/` and `deploy/`. A live-cluster P1–P8 run still needs a reachable cluster.
`worker_dispatcher: local-worktree` starts each run from a
snapshot commit of the working tree, so a run sees files the engine has not committed yet, without moving the
workspace branch. Agents get `CARGO_TARGET_DIR` pointing at `.lmk/cache/cargo-target/`, made writable for them
with `--add-dir`. Files the workspace ignores (`env/`, `.lmk/env/`, build output) do not come back from a
worktree, so `inline` stays the default until a full engagement has run with worktrees.

### 11.4 Why Postgres and not Temporal

Earlier versions of this design proposed Temporal. Postgres was chosen because the engine already works as one
orchestrator per engagement, self-hosted mode needs Postgres anyway, and the client runs one fewer service. What
Temporal adds, durable timers and fast failover, is covered by timer rows and lease expiry for engagements that
run for weeks. Revisit this if failover must be faster than the lease timeout, or if many engagements need
shared scheduling.
