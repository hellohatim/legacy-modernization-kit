# 02 — Workflow

The modernization runs as a phase graph (`workflow/pipeline.yaml`). Phases are idempotent and resumable;
the orchestrator only re-runs what is stale.

## 1. Phase overview

```mermaid
flowchart TD
  P0[P0 Intake & Connect<br/>+ Provisioning Grant] --> P1[P1 Discovery<br/>evidence → features → as-is specs]
  P1 --> P1b[P1b Test Readiness<br/>derive, self-provision, verify prerequisites]
  P1b --> P2[P2 Characterization<br/>golden scenarios vs LEGACY]
  P1 --> P3[P3 Design<br/>target arch + ADRs + open questions]
  P2 --> P4
  P3 --> P4{{P4 Question Pack<br/>SINGLE SME touchpoint}}
  P4 --> P5[P5 Plan<br/>foundation + waves]
  P5 --> P6[P6 Foundation + Pilot<br/>blueprint + project skills]
  P6 --> P7[P7 Feature Factory<br/>parallel vertical slices]
  P7 --> P8[P8 Parity Verification<br/>same scenarios vs TARGET]
  P8 -- diffs --> P7
  P8 --> P9{{P9 Release<br/>strangler cutover approval}}
  P9 --> P10[P10 Operate<br/>incident → repro → spec delta → fix]
  P10 --> P8
  P0 & P1 & P2 & P3 & P4 & P5 & P6 & P7 & P8 & P9 & P10 --> P11[P11 Kit Retrospective<br/>self-improvement]
```

Hexagons are the only **planned** business-SME touchpoints. Kickoff configuration and the Provisioning
Grant (P0), plus a usually small Readiness Pack after P1b, are handled by a delivery engineer and the
environment owner rather than business SMEs (see [12](12-test-readiness.md)).

Every human touchpoint can be handled in the web console or with the `lmk` CLI; both call the same Control
API ([17](17-human-interfaces.md)):

| Touchpoint | Who | CLI |
|---|---|---|
| P1b Readiness Pack | Environment owner | `lmk readiness list --mine`, `lmk readiness provide RDY-004` |
| P3 architecture review (`L2-supervised` only) | Architecture approver | `lmk approve GATE-P3-design` |
| P4 Question Pack | SMEs | `lmk questions list --mine`, `lmk answer Q-017 --option ...`, `--accept-defaults` |
| Parked unit or halted phase | Delivery engineer | `lmk units --parked`, `lmk unit resume FEAT-017`, `lmk phase resume P6` |
| P9 Release approval | Release approver | `lmk approvals show REL-wave-1`, `lmk approve REL-wave-1` |

## 2. Phase details

Before its exit gate, every phase from P1 to P10 runs a **critique loop**: deterministic checks, then an
independent critic scores the output against the phase rubric, and the producing agent fixes or disputes
blocking findings until none remain or the loop's round/budget limit is hit. A failing gate re-enters the
loop. See [13](13-critique-loops.md).

| Phase | Purpose | Key agents | Outputs | Exit gate (automatic unless noted) |
|---|---|---|---|---|
| **P0 Intake** | Validate config, connect sources, size the estate, choose tech packs, obtain the Provisioning Grant. | Orchestrator | Connection report, estate sizing (LOC, languages, entry points, tables), selected tech packs, verified provisioning capabilities | All mandatory sources reachable read-only; granted capabilities verified |
| **P1 Discovery** | Build the evidence graph; cluster into capabilities/features; synthesize as-is specs. | Archaeologist, Data/Runtime/Ticket/UI analysts, Feature Cartographer, Spec Synthesizer | Evidence graph, capability map, feature inventory, `model/features/*.yaml`, glossary, RBAC + data model draft | Entry-point coverage ≥ 95%; each feature has confidence score; low-confidence items converted to questions |
| **P1b Test Readiness** | Derive every scenario's prerequisites (personas, data states, time, external systems, files); minimize; self-provision; request only the residual items, verified live. | Readiness Planner | `parity/readiness/manifest.yaml`, provisioned lab, Readiness Pack (residual only) | Readiness coverage ≥ 95%; rest tagged `blocked-prereq` (never blocks the pipeline) |
| **P2 Characterization** | Encode legacy behaviour as executable golden scenarios; record oracle results. | Characterization Author | `parity/scenarios`, legacy adapter, `parity/oracle` | Every in-scope feature has ≥1 happy path + rule-driven negative paths; scenarios deterministic (3 consecutive identical legacy runs) |
| **P3 Design** | Target architecture, legacy→target mapping, ADRs; human artifacts. | Solution Architect, Diagram Author | `design/`, ADRs (each with *Decision / Default / Open questions*), docs-site v1 | Every feature mapped to target components; every ADR has a default decision |
| **P4 Question Pack** | Consolidate and send questions; ingest answers; propagate. | Question Broker | `questions/packs/pack-001.*`; answers; invalidation list | **Human:** SMEs answer (or accept defaults by deadline) |
| **P5 Plan** | Foundation epic + feature waves + per-feature plans/tasks in chosen spec format. | Planner | `plan/`, `specs/*/plan.md`, `specs/*/tasks.md`, constitution | Task graph is acyclic; each task traces to spec elements |
| **P6 Foundation + Pilot** | Build platform foundation, then the pilot feature e2e; extract blueprint; generate project skills. | Foundation Builder, Feature Builder, Blueprint Extractor | Running skeleton, pilot feature at 100% parity, `skills/project/*`, blueprint.md | Pilot parity = 100% (or approved deviations); generated skills reproduce pilot when re-run |
| **P7 Feature Factory** | Build remaining features in parallel waves. | Feature Builders, Reviewer | Feature PRs | Unit/integration tests green; reviewer approves vs spec/constitution/blueprint |
| **P8 Parity** | Run golden scenarios against target; classify diffs; loop fixes. | Parity Judge | Parity reports per feature + wave | Parity ≥ threshold (default 100% of critical, 98% overall), remaining diffs classified as *approved deviation* |
| **P9 Release** | Strangler-fig routing, shadow traffic, cutover. | Release Manager | Routing config, shadow comparison report, runbook | **Human:** release approval per wave |
| **P10 Operate** | Post-production bug fixing with legacy as oracle. | Incident Fixer, Parity Judge | Spec deltas, fixes, new golden scenarios | Fix passes parity + new regression scenario |
| **P11 Retro** | Kit learns from the engagement. | Kit Curator | Kit improvement PRs with benchmark results | Benchmark non-regression |

## 3. Autonomy model

Configured per engagement in `kit.config.yaml → autonomy`.

| Level | Behaviour | Typical use |
|---|---|---|
| `L3-autonomous` (default) | Agents proceed on default assumptions; humans see one question pack and release approvals. | Most engagements |
| `L2-supervised` | Additionally pauses after P3 for architecture review. | Regulated domains, first engagement with a new tech pack |
| `L1-assisted` | Pauses after every phase. | Kit development / benchmarking |

Exceptions never interrupt work immediately. They become questions, are queued, and are released either:

- in the **next scheduled pack** (default: packs are released only at P4 and at the end of each wave), or
- as an **urgent pack** only if `impact = blocking` *and* no safe default exists (expected to be rare;
  tracked as a kit-quality metric).

## 4. Stale-propagation and re-runs

```mermaid
sequenceDiagram
  participant SME
  participant QB as Question Broker
  participant G as Traceability Graph
  participant O as Orchestrator
  SME->>QB: answers pack-001 (Q-017 overturns default)
  QB->>G: record answer, find downstream of Q-017
  G-->>QB: FEAT-008, BR-041, ADR-006, SCN-077, TASK-311
  QB->>O: mark stale
  O->>O: re-run P1(synthesis) → P2 → P5 → P7 → P8 for FEAT-008 only
```

Answers that *confirm* defaults cost nothing; only overturned defaults trigger rework, which is why
default quality is a key metric the kit tries to improve (see [10](10-operate-and-improve.md)).

## 5. Parallelism

- **P1:** one archaeologist per repo × tech pack; data, runtime, ticket and UI analysts run concurrently.
- **P2 and P3** run in parallel after P1.
- **P7:** features are scheduled in waves by dependency (shared entities, shared integrations). Each feature
  runs in its own git worktree / cloud agent; the foundation and shared modules are owned by a single
  "platform" agent to avoid merge conflicts. Default concurrency: 4–8 feature agents.
