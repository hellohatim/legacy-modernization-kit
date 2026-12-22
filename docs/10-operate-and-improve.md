# 10 — Operate (post-production bug fixing) & Kit Self-Improvement

## 1. Post-production bug-fix lifecycle (P10)

The spec stays the source of truth after go-live, and — while it still exists — **legacy remains the oracle**.

```mermaid
flowchart TD
  I[Incident / ticket / alert<br/>Jira, ServiceNow, APM] --> T[Triage agent<br/>link to FEAT/BR via graph, logs, traces]
  T --> C{Classify}
  C -- parity regression --> P[Generate scenario from incident;<br/>run vs LEGACY → oracle]
  C -- new-behaviour bug --> S[Check spec: is behaviour specified?]
  C -- legacy-carried bug --> Q[Question: fix or preserve?<br/>default per policy]
  C -- infra/config --> O[Ops runbook / IaC fix]
  P --> F[Failing test reproduces bug vs TARGET]
  S -- spec wrong/missing --> D[Spec delta<br/>OpenSpec-style change / CSM patch]
  S -- spec right --> F
  Q --> D
  D --> F
  F --> X[Fix via feature-builder loop<br/>with blueprint + project skills]
  X --> V[Full parity suite for affected features + new regression scenario]
  V --> R[PR → review → release]
  R --> K[Ledger: root cause, which kit step missed it]
```

Key properties:

- **Every fix adds a golden scenario**, so the parity suite grows with real-world failure modes.
- **Spec delta before code.** Fixes that change behaviour update the CSM (and rendered specs) first; the
  diff is reviewable by humans.
- **Escape analysis:** each incident records *which kit phase should have caught it* (discovery missed a
  rule, scenario missing, normalizer too lenient, skill pitfall, …). This is the main input to self-improvement.
- **Spec drift detection:** a scheduled job compares target code behaviour (contract tests, route
  inventory, RBAC config) with the CSM and opens tasks on drift caused by manual changes.
- After legacy decommissioning, the recorded oracle results and the scenario suite become the oracle.

## 2. Kit self-improvement lifecycle (P11)

Two learning loops: **project level** (within an engagement, fast) and **kit level** (across engagements,
gated by benchmarks).

```mermaid
flowchart LR
  subgraph Engagement
    L[Ledger + telemetry] --> RET[Kit Curator<br/>retrospective]
    INC[Escape analysis] --> RET
    ANS[Overturned defaults] --> RET
    PS[Patched project skills] --> RET
  end
  RET --> PROP[Improvement proposals<br/>prompt, skill, heuristic, tech-pack pattern,<br/>normalizer, threshold, template]
  PROP --> BENCH[Benchmark suite<br/>reference legacy apps with known truth]
  BENCH -- improves, no regression --> PR[Kit PR → human maintainer review → release]
  BENCH -- regresses --> REJ[Rejected + recorded]
  PR --> KIT[(Kit registry<br/>versioned packs + skills)]
  KIT --> Engagement
```

### Telemetry captured per run (`.lmk/ledger.jsonl`)

| Area | Metrics |
|---|---|
| Discovery | entry-point coverage, corroboration rate, features later split/merged, rules found later (escapes) |
| Questions | raw count, auto-resolved %, escalated count, SME minutes, **default-overturn rate**, urgent escalations |
| Build | first-pass parity per feature, fix iterations, reviewer rejection reasons, token/cost per feature, wall time |
| Skills | usage count, success rate, patches applied |
| Parity | flaky rate, noise diffs, spec-gap count |
| Critique | rounds per unit, findings by criterion/severity, stop reason, dispute outcomes, cost share, escapes per phase |
| Operate | incidents per feature, escape phase attribution, MTTR |

### What can be improved automatically

- **Prompts / agent cards** — e.g. Spec Synthesizer misses a rule kind repeatedly.
- **Tech-pack pattern catalogs** — new legacy idioms discovered in projects.
- **Project skills → kit skills promotion:** a project skill that appears (in similar form) in ≥ N
  engagements is generalized into the relevant tech pack × stack profile pair.
- **Default-answer heuristics** — learned from overturn history by question category.
- **Normalizers and comparators** — from noise classifications.
- **Critique rubrics** — escapes attributed to a phase become new criteria or probes for that phase's critic.
- **Thresholds** — confidence/escalation thresholds tuned to minimize SME time without raising escape rate.

### Benchmark suite (kit-level regression tests)

A set of reference legacy applications with a hand-verified ground truth (features, rules, RBAC, data model)
and golden scenarios — for example open-source legacy-style apps such as AWS CardDemo (COBOL/CICS),
Spring PetClinic (older versions), a Struts 1 sample, a .NET WebForms sample, plus anonymized internal apps.

Scored on: feature recall/precision, rule recall, RBAC accuracy, questions escalated, default-overturn rate
(simulated SME answering from ground truth), parity achieved, cost and time. A kit change is accepted only if
the aggregate score improves and no benchmark regresses beyond tolerance.

### Governance

- Kit changes are PRs to the kit repository; humans approve releases of the kit (not individual engagements).
- Engagements pin a kit version; upgrades mid-engagement are opt-in and re-run only stale phases.
- Client data never flows into the kit: only anonymized patterns, metrics and generalized skills.
