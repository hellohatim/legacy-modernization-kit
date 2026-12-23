# 05 — Question Broker: minimizing SME involvement

The broker is the only channel between agents and humans. Its job is to make sure SMEs see **few, well-framed,
high-impact questions, once**.

## 1. Question lifecycle

```mermaid
flowchart LR
  A[Agent emits Question<br/>with DEFAULT assumption] --> B[Normalize + dedupe<br/>semantic clustering]
  B --> C{Auto-resolvable?}
  C -- yes --> D[Run probe<br/>data query / trace search / legacy run / ticket search]
  D --> E{Resolved with<br/>confidence ≥ τ?}
  E -- yes --> F[Close as auto-answered<br/>evidence attached]
  E -- no --> G
  C -- no --> G[Score: impact × uncertainty × blast radius]
  G --> H{Above escalation<br/>threshold?}
  H -- no --> I[Accept default<br/>log as assumption]
  H -- yes --> J[Queue for next pack]
  J --> K[Pack builder<br/>group by SME role + capability]
  K --> L[SMEs answer / accept defaults]
  L --> M[Ingest + propagate<br/>invalidate downstream]
```

## 2. The question record

Schema: [`schemas/question.schema.json`](../schemas/question.schema.json).

Every question **must** carry:

- a **default answer** and the rationale for it (so work proceeds),
- **options** (multiple-choice wherever possible; free text is a last resort),
- **evidence** shown inline (code excerpt, data distribution, trace counts, ticket quotes),
- **impact** (`blocking`, `high`, `medium`, `low`) and **blast radius** (# features/rules/scenarios downstream),
- the **SME role** best placed to answer (`business`, `ops`, `security`, `data`, `architecture`),
- what happens on each answer (which artifacts change).

## 3. Auto-resolution probes (before any human sees a question)

| Question type | Probe |
|---|---|
| "Is rule X still enforced?" | Query data for violations; search traces for the rejection path in the last N days. |
| "Is feature Y used?" | Runtime/APM call counts, last ticket activity. |
| "What is the legacy behaviour when …?" | **Run the legacy app** with a generated scenario and observe. Legacy is the oracle. |
| "Which value is correct, docs vs code?" | Data and runtime decide what *actually happens*; only escalate if the business intent is also needed. |
| "What does term Z mean?" | Glossary, tickets, docs, UI labels. |
| "Who owns integration W?" | Config, CODEOWNERS, ticket assignees, git history. |

Target: ≥ 70% of raw questions auto-resolved or closed by default without escalation.

## 4. Scoring and escalation

```text
priority = impact_weight × (1 − confidence_of_default) × log2(1 + blast_radius)
escalate if priority ≥ escalation_threshold (config)  OR  category ∈ always_ask
```

`always_ask` defaults to: feature retirement, preserving vs fixing a known legacy bug that changes
customer-facing outcomes, security/RBAC relaxations, data retention/deletion, and regulatory calculations.

## 5. Pack design

- **One pack per engagement phase at most**; default plan is a single pack after P3 plus a tiny
  end-of-wave pack only if new escalations appeared.
- Grouped **by SME role**, then by capability, so each SME only sees their section.
- Each question fits on one card: context (2–3 lines), evidence, options, default pre-selected.
  **"Accept all defaults in this section"** is a one-click action in the portal and one command in the CLI
  (`lmk answer --pack pack-001 --section business --accept-defaults`).
- Channels: the SME portal and the `lmk` CLI (`lmk questions list --mine`, `lmk questions show Q-017`,
  `lmk answer Q-017 --option ...`) offer the same actions ([17 §4.2](17-human-interfaces.md#42-questions-smes)).
  File formats for offline work: Markdown (git-reviewable), Excel/Google Sheet (business users), HTML form, or
  pushed as Jira/ServiceNow sub-tasks. All formats round-trip back through `lmk answer`.
- **Deadline + silent consent:** unanswered questions at the deadline are recorded as *default accepted*
  (configurable per category; `always_ask` items can be set to require explicit answers).
- Estimated SME time is shown at the top (target: < 2 hours per SME role for a mid-size application).

Template: [`templates/question-pack.md`](../templates/question-pack.md).

## 6. Answer propagation

On ingestion the broker:

1. records the answer as evidence (`source: sme`, highest weight) and updates affected CSM elements,
2. converts approved behaviour changes into `deviations[]` + ADR updates,
3. asks the traceability graph for downstream artifacts and marks them stale,
4. hands the stale set to the orchestrator for targeted re-runs (see [02 §4](02-workflow.md)).

## 7. Metrics fed to the kit curator

Raw questions generated, auto-resolved %, escalated count, SME minutes, **default-overturn rate**
(the most important: a high rate means agents' defaults are poor and the kit needs improving), and urgent
(out-of-pack) escalations.
