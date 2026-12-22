# 06 — Parity Harness

**Rule:** a feature is done only when the *same* golden scenarios that were recorded against the legacy app
pass against the target app, with every remaining difference classified as an approved deviation.

## 1. Architecture

```mermaid
flowchart LR
  SCN[Golden scenarios<br/>business-level DSL] --> RUN[Parity runner]
  RUN --> LA[Legacy adapter<br/>page objects / API clients / batch triggers]
  RUN --> TA[Target adapter<br/>page objects / API clients / job triggers]
  LA --> LEG[Legacy env<br/>isolated snapshot]
  TA --> TGT[Target env<br/>same snapshot]
  LEG --> OBS1[Observations:<br/>UI state, responses, DB delta,<br/>side effects, timings]
  TGT --> OBS2[Observations]
  OBS1 --> CMP[Comparators + normalizers]
  OBS2 --> CMP
  DEV[Approved deviations] --> CMP
  CMP --> JUDGE[Parity Judge agent<br/>classify diffs]
  JUDGE --> REP[Parity report + score]
  JUDGE --> FIX[Fix tasks → Feature Factory]
  JUDGE --> Q[Questions → Broker]
```

## 2. Scenarios are written once, at business level

Because the target UI and API will differ from the legacy one, scenarios do **not** contain selectors or URLs.
They describe intent; per-app **adapters** translate intent into actions.

```yaml
id: SCN-077
feature: FEAT-012
title: Underwriter approval above limit requires co-approval
tags: [critical, rule:BR-041]
fixtures:
  dataset: loans-baseline-v3
  clock: 2026-03-02T10:00:00Z
  actors:
    u1: { role: ROLE-underwriter, approval_limit: 10000 }
steps:
  - as: u1
    do: loan.openApplication
    with: { applicationRef: "$fixtures.app_12000" }
  - as: u1
    do: loan.approve
expect:
  ui:      { status_label: "Pending co-approval" }
  data:
    - entity: ENT-loan-application
      where: { ref: "$fixtures.app_12000" }
      equals: { status: PENDING_CO_APPROVAL }
    - entity: ENT-task
      created: { assignee_role: ROLE-branch-manager }
  side_effects:
    - channel: email
      to_role: ROLE-branch-manager
      template_semantic: co-approval-request
```

The `expect` block is **not** written by hand for legacy: the runner executes the scenario against
legacy, captures observations, and stores them in `parity/oracle/SCN-077.json`. Agent-authored
expectations are only hints that are checked against the oracle (a mismatch means the agent misunderstood
legacy — which is itself a discovery finding).

Adapters are actions such as `loan.approve`, implemented once per app:
`parity/adapters/legacy/loan.ts` (drives the legacy JSP screen) and `parity/adapters/target/loan.ts`
(drives the React screen or calls the NestJS API). The Characterization Author writes the legacy adapter in
P2; the Feature Builder writes the target adapter as part of the vertical slice.

## 3. Scenario sources

| Source | Produces |
|---|---|
| Feature acceptance criteria (CSM) | Happy paths and rule-driven negative paths (one per rule branch) |
| Runtime traffic / journeys | Top-N real user journeys by frequency; API replay suites (sanitized) |
| Tickets | Regression scenarios for every historical defect (fixed or "won't fix") |
| Data boundaries | Boundary-value scenarios from observed data distributions (limits, nulls, max lengths, special characters) |
| Batch catalog | Input file / table state → job run → output file / table state |
| Integrations | Contract scenarios against recorded stubs |

## 4. Observation channels and comparators

| Channel | Captured | Comparator |
|---|---|---|
| UI | Semantic state (labels, values, messages, enabled actions) via accessibility tree, not pixels | Semantic diff; optional visual diff for reports/printouts |
| API | Responses (legacy captured at its boundary; target at its own) mapped to a common shape via adapter | JSON structural diff with normalizers |
| Data | DB delta (rows inserted/updated/deleted) per scenario | Entity-level diff using the legacy→target entity map |
| Side effects | Emails, files, queue messages, outbound calls — captured by sandbox sinks (MailHog, mock servers, queue taps) | Semantic diff |
| Reports / documents | PDFs, CSVs, fixed-width files | Field-level diff after parsing |
| Performance | Latency per step | Budget check vs legacy baseline (default: target p95 ≤ legacy p95 × 1.2) |

**Normalizers** remove non-determinism: generated IDs (mapped by correlation), timestamps (frozen clock or
tolerance), ordering (when unordered by spec), whitespace/formatting, floating-point tolerance (only where the
spec allows; monetary rounding is compared exactly).

## 5. Environments and the shared database

Determinism requires each scenario to start from a known state.

| Data strategy | Parity approach |
|---|---|
| **Shared DB** (target uses legacy schema) | One snapshot; for each scenario: restore → run legacy → capture delta → restore → run target → capture delta → compare. Snapshot restores via DB-native snapshots, containerized DB images, or transaction rollback where possible. |
| **Separate DB + sync (CDC)** | Restore both from the same baseline; compare deltas through the entity map; additionally verify the sync did not diverge. |
| **New DB, migrated** | Run data migration on the baseline first (also a test of the migration), then compare as above. |

Legacy environments are often hard to containerize; the kit supports a **"legacy lab"** — a reserved legacy
test environment driven remotely with snapshot/restore scripts supplied in the tech pack.

## 6. Diff classification (Parity Judge)

| Class | Meaning | Action |
|---|---|---|
| `target-defect` | Target deviates from legacy and spec | Fix task → Feature Factory (automatic) |
| `approved-deviation` | Matches a recorded deviation | Pass |
| `legacy-defect` | Legacy behaviour looks wrong (e.g. matches a known ticket) | Question (preserve vs fix), default per config |
| `spec-gap` | Scenario exercised behaviour not in spec | Spec Synthesizer updates CSM; re-plan |
| `noise` | Non-determinism | Improve normalizer; rerun; flaky scenarios quarantined and reported |
| `env-issue` | Environment/test infra failure | Retry; escalate to ops if persistent |

## 7. Scoring and gates

```text
feature_parity = passed_scenarios / total_scenarios   (weighted: critical ×3, high ×2, normal ×1)
wave_parity    = weighted mean over features in the wave
```

Defaults: 100% of `critical` scenarios, ≥ 98% weighted overall, zero unclassified diffs.

## 8. Production-grade parity (P9)

- **Shadow traffic:** mirror read-only (and safely idempotent) production requests to the target; compare
  responses with the same comparators; report divergence rate per endpoint.
- **Dual-run for batch:** run target batch jobs on copies of production inputs; diff outputs.
- **Canary routing:** strangler-fig router sends a % of users/features to target; automatic rollback on
  divergence or error-rate breach.
