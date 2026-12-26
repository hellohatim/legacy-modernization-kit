# 15 — Agent Runtimes, Background Execution and Progress Visibility

LMK does not run agents itself. It drives an **agent runtime** through a thin adapter (see
[01 §4](01-architecture.md#4-components)), selected in `kit.config.yaml → agent_runtime`. This document
defines the adapter contract, the supported runtimes (now including GitHub Copilot), how agents run in the
background, and how a user follows the workflow.

## 1. Adapter contract

Every adapter implements the same small interface, so phases, critique loops and the ledger do not care which
runtime is underneath:

| Operation | Purpose |
|---|---|
| `start(role, context, tools, budget) → RunHandle` | Start one agent run from a role card plus phase context. Returns immediately. |
| `events(run) → stream<RunEvent>` | Normalized event stream (see §4). Adapters poll when the runtime has no stream. |
| `wait(run) → RunResult` | Terminal status, output artifacts, usage, cost, duration. |
| `cancel(run)` / `resume(run, input)` | Stop a run; continue a run that asked for input or lost its worker. |
| `capabilities()` | Declares what the runtime can do (below). The orchestrator routes phases accordingly. |

Capability flags: `execution` (`local` or `cloud`), `streaming`, `structured_output`, `mcp`, `custom_agents`,
`private_model_endpoint` (BYOK / VPC), `can_reach_internal_network`, `native_background`, `resumable`.

A runtime that cannot reach the client's internal network (`can_reach_internal_network: false`) is only
eligible for phases that need nothing but the target repo and specs (P7), as in
[14 §5](14-hosting-and-deployment.md#5-saas-split-plane).

## 2. Supported runtimes

| Provider id | Runtime | Executes | Notes |
|---|---|---|---|
| `cursor-sdk` | Cursor SDK (`@cursor/sdk`, Python) | **Local** (on the worker) or **Cloud** (vendor VM) | One `run.stream()` consumer works for both. Known gaps in SDK 1.6.1: `EXPIRED` surfaces as `error` and `WAITING_FOR_BACKGROUND_WORK` is not streamed; the adapter polls `GET /v1/agents/{id}/runs/{runId}` for the raw status. |
| `claude-agent-sdk` | Claude Agent SDK (`claude-agent-sdk`) | Local (worker process) | Implemented: `query()` with `ClaudeAgentOptions(cwd, permission_mode=acceptEdits)`. Streams messages; runs wherever the worker runs. |
| `openai-agents` | OpenAI Agents SDK | Local (worker process) | Streamed runs; in-process loop. |
| `codex` | Codex CLI / SDK | Local; cloud tasks optional | Local mode behaves like the other local SDKs. |
| `copilot-sdk` | **GitHub Copilot SDK** (Node, Python, Go, .NET, Java, Rust) | **Local**: drives the Copilot CLI in server mode over JSON-RPC | Technical preview. Supports custom tools, MCP, custom agents, skills, streaming, multi-turn sessions, model choice, and BYOK (bring your own key) so it can use a private endpoint. Needs a Copilot subscription unless BYOK. Treat as a first-class local runtime. |
| `copilot-cloud-agent` | **GitHub Copilot cloud agent** (agent tasks API, issue assignment) | **Cloud** (GitHub-hosted, background by design) | Public preview. Starts a task against a GitHub repo, works in the background, pushes to a branch or draft PR. Takes a custom agent (`.github/agents/*.agent.md`) and model. Requires user-to-server tokens (not GitHub App installation tokens), so use a dedicated service user. Repo-only context: P7 burst only. |
| *(client, not a runtime)* | **VS Code with Copilot** | Interactive IDE | See §3. |

Verify package names and API shapes against the vendor's current docs when building each adapter. The
Copilot SDK is in preview and is being moved under the Microsoft Copilot SDK name.

Different phases may use different runtimes:

```yaml
agent_runtime:
  provider: copilot-sdk            # default for all phases
  overrides:
    P7-feature-factory: { provider: copilot-cloud-agent }   # only if deployment allows cloud burst
    P8-parity:          { provider: claude-agent-sdk }      # second model family for the critic/judge
```

The critic is always run on a different runtime or model family than the agent it checks where possible
([13](13-critique-loops.md)); a mixed setup such as Copilot builders with a Claude critic satisfies that.

## 3. VS Code Copilot: an interactive client, not an autonomous runtime

VS Code Copilot chat and agent mode are interfaces for a person. LMK supports them in two ways:

1. **The engagement as tools and agents inside VS Code.** The kit ships an MCP server (`lmk-graph`,
   `lmk-questions`, `lmk-ledger`, `lmk-critique`, `lmk-parity`) and generates `.github/agents/<role>.agent.md`
   custom agents from the cards in `agents/`. A delivery engineer can then run one role interactively, inspect
   the evidence graph, or answer a question pack from the editor.
2. **The workspace as the shared surface.** Everything LMK produces is files in git, so the same artifacts
   open in VS Code, Cursor or any other editor.

The autonomous loop (phases, fan-out, critique rounds) still runs through `copilot-sdk` or
`copilot-cloud-agent`, because those can be started and monitored programmatically.

## 4. Do agents run in the background?

Yes, but the answer depends on the layer. There are three:

| Layer | What it is | Runs in the background? |
|---|---|---|
| **Orchestrator** | Executes the phase graph: hands out tasks, runs critique loops, enforces gates | Always. A long-lived service per engagement with its state in Postgres (self-hosted, SaaS; [14 §11](14-hosting-and-deployment.md#11-orchestrator-state-and-tasks)) or a detached process with its state in `.lmk/state/` (`lmk run --detach`, local). It survives the user closing the terminal and resumes from that state after a crash. |
| **Worker** | A process or pod that runs one task: an agent run through the adapter, or a check | Always. Started by the orchestrator's dispatcher: a git worktree locally, a Kubernetes Job when self-hosted. |
| **Agent runtime** | The SDK's agent loop | **Local SDKs** (Copilot SDK, Claude Agent SDK, OpenAI Agents, Codex, Cursor local): the loop runs inside the worker process, so it is background because the worker is. **Cloud runtimes** (Cursor cloud agents, Copilot cloud agent): detached on vendor infrastructure by design; LMK starts a task, then streams or polls for status. |

What the user never has to do: keep a chat open or watch an agent. Humans are only pulled in at the gates
(question packs, release approval, readiness pack) and when a unit is parked, and each of those can be
handled from the web console or the `lmk` CLI ([17](17-human-interfaces.md)).

Per runtime:

| Runtime | How a run is monitored | If the worker dies mid-run |
|---|---|---|
| Cursor local / Claude / OpenAI / Codex / Copilot SDK | Adapter consumes the SDK's event stream | Worker restarts the task from the last committed checkpoint; runs are idempotent per unit |
| Cursor cloud agent | `run.stream()` or REST `GET /v1/agents/{id}/runs/{runId}` (+ SSE); statuses `CREATING`, `RUNNING`, `WAITING_FOR_BACKGROUND_WORK`, `FINISHED`, `ERROR`, `CANCELLED`, `EXPIRED` | The cloud run continues; the adapter reattaches by run id |
| Copilot cloud agent | Agent tasks API (status polling), the draft PR and its session logs | Same: reattach by task id; work is visible on the branch/PR |

Local and cloud agents write results the same way: files and commits in the workspace repo (or the target
repo for P7), so the orchestrator treats a finished run the same regardless of where it ran.

## 5. Following progress

### 5.1 One event stream

Adapters translate each runtime's events into one `RunEvent` (`schemas/run-event.schema.json`) and append it
to the event log: `.lmk/ledger.jsonl` in local mode, the `events` table in Postgres in self-hosted and SaaS
mode. The orchestrator adds its own events (phase and unit transitions, critique rounds,
gates, questions, budget). Everything the user sees is a projection of this one log.

```text
engagement ▸ phase ▸ unit (feature / wave / incident) ▸ critique round ▸ agent run ▸ tool call
```

Each event carries the engagement, phase, unit, round, agent role, runtime, run id, timestamp, token and cost
usage. The ledger keeps summaries only. Full transcripts stay in `.lmk/runs/<run-id>/` inside the client
boundary under a retention policy, because they can contain evidence and must respect `llm_data_policy`.

### 5.2 Where the user looks

| Surface | Mode | Shows |
|---|---|---|
| `lmk status` / `lmk watch` / `lmk inbox` | All (embedded CLI in local mode, remote CLI through the Control API otherwise) | Live phase and unit table, active agents, critique rounds, open questions, budget, next human action; `inbox` lists what is waiting on the caller |
| `lmk logs <unit>` / `lmk show <id>` | All | Event timeline for a unit, with links to artifacts, findings and PRs; any artifact by id |
| Docs-site dashboard (static, rebuilt from git) | All | Phase progress, feature inventory with status and parity score, critique summaries, question pack status |
| Web console | Self-hosted, SaaS | Live version of the above, the SME portal, approval queue, budget controls. Every console action also has a CLI command ([17 §4](17-human-interfaces.md#4-action-map)) |
| Cluster and database tooling | Self-hosted | Pods, jobs and Postgres health, platform operators only (no engagement content) |
| Pull requests and commits | All | Each feature and wave is a PR; the PR list is a coarse progress view anyone with repo access can follow |
| Notifications (Slack, Teams, email) | All | Push only for events that need a person (below) |

Example `lmk status`:

```text
loan-origination-modernization   kit 0.1.0   L3-autonomous            cost $1,840 / $5,000

P1  Discovery            done      48/48 features   critique: 2 rounds, 0 open
P1b Readiness            done      coverage 97%     residual pack sent to env-owner (1 item)
P2  Characterization     running   31/48 features   critique: 4 units in round 2, 1 parked
P3  Design               done      critique: 3 rounds, 1 known issue
P4  Question pack        waiting   pack-001 sent, 11 of 38 answered, deadline in 3 days
P5+ not started

Agents running: 6/6 (copilot-sdk 6)    Needs a person: 1 parked unit (FEAT-017), 1 readiness item
```

### 5.3 What triggers a notification

Only items that need a human or change the plan: a question pack or readiness pack is ready or nearing its
deadline, a unit is parked or escalated, a phase halted (`on_exhausted: halt`), a release approval is waiting,
the budget is at 80% or exhausted, a runtime or credential failure persists after retries. Routine progress
is never pushed; it is only visible on demand.

### 5.4 Metrics shown

Phase and unit completion, critique rounds and open findings by severity, parity score per feature and wave,
questions answered vs default-accepted, agent concurrency in use, cost against budget (per feature and total),
and an ETA based on recent unit throughput.

## 6. Deployment modes

| Mode | Orchestrator background model | Progress surfaces |
|---|---|---|
| Local | `lmk run --detach` background process; state in `.lmk/state/` | Embedded CLI, docs-site, git |
| Self-hosted | Orchestrator service per engagement with state in Postgres; workers as Kubernetes Jobs in the client cluster | Web console and remote CLI (same Control API, internal ingress, client SSO), notifications |
| SaaS | Vendor-hosted orchestrator, runner in the client VPC | Hosted console and remote CLI (client content decrypted through the client codec), notifications |

In SaaS mode the console and the CLI show statuses, counts and artifact pointers from the vendor side. Any
text that could contain client content is decrypted on the viewer's machine (browser or CLI) through the
client's codec, as described in [14](14-hosting-and-deployment.md).
