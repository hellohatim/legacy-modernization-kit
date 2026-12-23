# 13 — Critique Loops: evaluate and fix each phase before its gate

Phase gates (see [02](02-workflow.md)) measure *how much* was produced: entry-point coverage, scenarios per
feature, ADRs with defaults. They do not tell whether the output is *right*. A rule that misreads the code
in P1 becomes a wrong scenario in P2, a wrong task in P5 and wrong code in P7, and is only found by a parity
diff or an incident. Each phase therefore runs a **critique loop** before its gate: an independent critic
evaluates the phase output against a rubric, the producing agent fixes what is found, and the loop repeats
until no blocking issue remains or the loop's budget is spent.

## 1. The loop

```mermaid
flowchart TD
  S[Phase steps produce artifacts] --> D[Deterministic checks<br/>schema, links, coverage, mutation]
  D --> C[Critic round<br/>rubric: probe + judgment criteria]
  C --> V{Open blocker/major<br/>findings or failed checks?}
  V -- no --> G[Phase gate]
  V -- yes --> T{Round limit, no progress,<br/>oscillation or budget hit?}
  T -- no --> F[Fixer: fix, or dispute with evidence]
  F --> D
  T -- yes --> E[on_exhausted:<br/>park_and_escalate / continue_degraded / halt]
  G -- fails --> F
```

Configured per phase in [`workflow/pipeline.yaml`](../workflow/pipeline.yaml) (`critique:` block) with
criteria in [`workflow/critique-rubrics.yaml`](../workflow/critique-rubrics.yaml) and defaults in
`kit.config.yaml → critique`.

A **round** is:

1. **Deterministic checks first.** Anything a script or query can decide (schema validity, evidence links
   resolve, every rule branch has a scenario, no secrets in files) is never left to an LLM. Failures become
   findings directly.
2. **Critic.** The [critic](../agents/critic.md) evaluates the `probe` and `judgment` criteria of the rubric
   and writes findings (`schemas/critique-finding.schema.json`), each with a severity and evidence.
3. **Fixer.** The agent named in the rubric (normally the agent that produced the artifact) addresses every
   open `blocker` and `major` finding: it fixes it, or disputes it with evidence. `minor` and `info`
   findings are logged and never block.
4. **Verify.** The next round confirms each fix (`verified`) or reopens it.

The **unit** of critique follows the phase's fan-out: one loop per feature in P1, P2 and P7, per wave in
P8 and P9, per incident in P10, once for the app in P1b, P3, P4, P5 and P6. Units run in parallel, and a
unit that passes moves on without waiting for the others.

## 2. Keeping the critic independent

| Rule | Why |
|---|---|
| Different model family from the producer where the runtime offers one (`agent_runtime.models.critic`); otherwise a fresh context and different prompt | Same-model critics tend to agree with their own mistakes |
| The critic sees artifacts, evidence and the rubric, not the producer's transcript or reasoning | Judges the output, not the argument for it |
| The critic is read-only and cannot waive findings; the producer cannot close a finding, only the critic's verification can | Neither side can declare victory alone |
| Every finding cites evidence or a check output; uncited findings are downgraded to `info` | Keeps findings actionable and prevents opinion loops |
| High-stakes phases use two critics (P3) or pair the critic with the reviewer (P6); findings are merged by fingerprint | Reduces single-critic blind spots where errors are most expensive |

## 3. Stopping: "until resolved", bounded

The loop runs until no `blocker` or `major` finding is open and all deterministic checks pass. It also
stops, and applies `on_exhausted`, when any of these happens:

| Stop condition | Default | Purpose |
|---|---|---|
| Round limit | 3 (P6 and P7: `parity.max_fix_iterations`, default 5) | Bounded cost and wall time |
| No progress | A round closes no finding | The fixer cannot resolve what remains |
| Oscillation | A finding with the same fingerprint is reopened after being verified | Fixer and critic are undoing each other |
| Budget | Critique exceeds `critique.budget_share` of the phase's cost (default 15%) | Critique must stay cheaper than the rework it prevents |

**No moving goalposts:** after round 1 the critic may raise new findings only on artifacts changed since the
previous round, plus new `blocker` findings anywhere. Without this rule a critic can keep finding fresh
`major` nitpicks forever.

An unbounded "fix until every issue is resolved" loop is deliberately not offered: two agents can churn
indefinitely, or the fixer can quietly weaken the artifact (delete the failing scenario, soften the rule) to
make the critic stop. Guardrails in the agent cards forbid the known shortcuts (the feature builder may not
edit scenarios, oracle or normalizers; the parity judge may not self-approve leniency), and the critic checks
for them explicitly (criteria B2, PA2).

## 4. Disputes

A fixer that believes a finding is wrong marks it `disputed` with an argument and evidence. With
`critique.disputes: second-critic` (default), a second critic on another model rules on it
(`dispute-upheld` closes the finding, `dispute-rejected` reopens it). With `question`, or if the second critic
cannot decide, the dispute becomes a question for the Question Broker with the producer's position as the
default, so the work continues per the *assume and proceed* principle.

## 5. When the loop is exhausted

| `on_exhausted` | Behaviour | Used in |
|---|---|---|
| `park_and_escalate` | The unit (feature, incident) is parked with its open findings; an escalation question is queued; all other units continue | P1, P2, P8, P10, and the P7 build loop |
| `continue_degraded` | App-scope phase proceeds; open findings are attached as known issues to the affected artifacts and queued as questions; downstream agents see them | P1b, P3, P4, P5 |
| `halt` | The pipeline stops at this phase and the delivery engineer is notified | P6 (the factory must not build on a broken foundation or blueprint), P9 (release) |

A failing auto gate is treated the same way: its failed metrics become `blocker` findings and re-enter the
loop, so every gate failure has a defined path instead of an implicit stop.

A delivery engineer clears a parked unit or a halted phase from the console or the CLI
(`lmk units --parked`, `lmk unit resume FEAT-017`, `lmk unit skip FEAT-017 --reason ...`,
`lmk phase resume P6`); see [17 §4.6](17-human-interfaces.md#46-run-control-and-escalations-delivery-engineer).

## 6. What each phase is critiqued for

Summary; the full criteria are in [`workflow/critique-rubrics.yaml`](../workflow/critique-rubrics.yaml).

| Phase | Unit | Critic | Fixer | Main questions the critic asks |
|---|---|---|---|---|
| P0 Intake | — | none | — | Deterministic gate only (sources reachable, read-only verified) |
| P1 Discovery | feature | critic | Spec Synthesizer, Feature Cartographer | Does the cited evidence really say this? Overstated claims? Orphaned entry points or unresolved cross-repo calls? Contradictions hidden? RBAC agrees with UI crawl? |
| P1b Readiness | app | critic | Readiness Planner | Secrets kept out of files? Every scenario's prerequisites listed? Residual items have fallbacks? |
| P2 Characterization | feature | critic | Characterization Author | Every rule branch covered? Would the scenarios catch a wrong amount or status (oracle mutation)? Business outcomes asserted? Negative paths? |
| P3 Design | app | 2 critics | Solution Architect, Diagram Author | Everything mapped? Security equivalent to legacy? ADRs consistent? NFRs answered? Diagrams invent nothing? |
| P4 Question Pack | app | critic | Question Broker | Could evidence answer it? Duplicates? Plain language? Parity-preserving defaults? Runs before the pack is sent |
| P5 Plan | app | critic | Planner | Full spec coverage? Tasks sized and testable? Dependencies ordered? Pilot representative? |
| P6 Foundation + Pilot | app | critic + reviewer | Foundation Builder, Blueprint Extractor | Cross-cutting concerns complete? Skills reproduce the pilot? Blueprint grounded in the pilot? |
| P7 Feature Factory | feature | reviewer (inside the existing build loop) | Feature Builder | Spec conformance, constitution, blueprint, meaningful tests, no edits to scenarios/oracle/normalizers |
| P8 Parity | wave | second parity judge on another model | Parity Judge | Every approved deviation backed by an answer or ADR? Does any `noise` classification hide a money, status, permission or data-write difference? |
| P9 Release | wave | critic | Release Manager | Rollback rehearsed? Shadow differences explained? Runbook complete? Findings go to the release owner with the approval request |
| P10 Operate | incident | reviewer | Incident Fixer | Regression scenario added? Spec delta before code? Escape phase recorded? |
| P11 Retro | — | none | — | Already gated by the benchmark suite ([10](10-operate-and-improve.md)) |

Large units (P1 on an estate with thousands of rules) are reviewed by sampling: all critical-feature and
low-confidence items plus a risk-weighted sample of the rest (`critique.sampling`). If the sample's error rate
exceeds the threshold (default 10%), the whole unit is reviewed.

## 7. Storage and traceability

Findings live in the workspace and are versioned with everything else:

```text
critique/
└── <phase>/<unit>/
    ├── round-1.yaml        # deterministic results, findings, verdict
    ├── round-2.yaml
    └── summary.yaml        # final status per finding, stop reason
```

Each finding links to its targets (`BR-*`, `SCN-*`, `ADR-*`, files), so the traceability graph
([01 §7](01-architecture.md#7-traceability)) shows which artifacts were challenged, how they changed, and
which findings were escalated to which questions. When an SME answer or upstream change marks an artifact
stale, its unit's critique re-runs along with the phase.

## 8. Measuring the critics

Critics are part of the kit and are improved like any other part ([10](10-operate-and-improve.md)):

- **Seeded defects in the benchmark suite:** reference apps include planted errors per phase (a misread rule,
  a missing negative path, a normalizer that hides a money difference, an inconsistent ADR). Critic recall on
  seeded defects is a benchmark score.
- **Precision:** share of findings fixed or upheld vs. `dispute-upheld` (critic was wrong).
- **Escapes:** defects found later (parity diffs, incidents) are attributed to the phase whose critic should
  have caught them; these become new rubric criteria or probe improvements.

Ledger metrics per run: rounds per unit, findings by criterion and severity, stop reason, disputes and their
outcomes, escalations, critique cost share, and escapes per phase.
