# 07 — Design, Plan, Pilot & Build

## 1. Design (P3)

The Solution Architect produces:

- **Target architecture** from the selected stack profile (see [08](08-stacks-and-data.md)), shaped by the
  capability map. Capabilities become bounded contexts / NestJS modules; features become vertical slices
  inside them.
- **Mapping tables** in `design/mapping/`: legacy component → target module, legacy entity/table → target
  entity/collection, legacy endpoint/screen → target route/page, batch job → target job/event handler,
  integration → target adapter.
- **ADRs with open design questions.** Each ADR follows [`templates/adr.md`](../templates/adr.md):
  context, options, **default decision** (so the build can proceed), open questions (sent to the broker),
  consequences. Typical ADRs: data strategy, authentication/SSO, session & state handling, batch → event
  conversion, reporting engine, file handling, integration patterns, multi-tenancy, i18n, audit logging.
- **Human artifacts v1** (see [09](09-human-artifacts.md)).

Design questions go to the broker together with the discovery questions, which is how a *single* pack
becomes possible.

## 2. Plan (P5)

```mermaid
gantt
  dateFormat X
  axisFormat %s
  section Foundation
  Scaffold, CI/CD, IaC, observability       :f1, 0, 3
  AuthN/AuthZ (RBAC model), audit, errors    :f2, 0, 4
  Shared entities + data access layer        :f3, 1, 4
  Strangler router + parity harness wiring   :f4, 2, 4
  section Pilot
  Pilot feature e2e                          :p1, 4, 7
  Blueprint + project skills                 :p2, 6, 8
  section Wave 1
  Features (parallel)                        :w1, 8, 12
  section Wave 2
  Features (parallel)                        :w2, 12, 16
```

**Foundation epic** (always first; owned by one platform agent):
scaffold from stack profile, CI/CD pipelines, IaC, environments, observability (OTel), authentication +
RBAC engine seeded from the discovered RBAC model, error handling and error-code mapping, audit logging,
shared/core entities and data access (shared-DB repositories or new schema + migration/CDC), strangler-fig
router, parity harness wiring in CI, design system / component library baseline.

**Wave planning:** features are ordered by a dependency graph (shared entities, integrations, navigation)
and scored by `value × confidence ÷ risk`. Low-confidence features go to later waves so that answers and
blueprint maturity arrive first. Retirement candidates are excluded unless answered *Keep*.

Each feature gets its spec-framework plan and task list (e.g. Spec Kit `plan.md` + `tasks.md`) with tasks
that trace to rules and acceptance criteria.

## 3. Pilot feature and blueprint (P6)

### Pilot selection

The pilot is chosen automatically by maximizing **coverage of architectural concerns** at moderate risk:

```text
pilot_score = Σ concern_coverage (UI form, list/search, validation rules, RBAC, state transition,
              write to core entity, integration call, batch/async, report/export, audit)
              × representativeness (how many other features share its patterns)
              ÷ (risk × size)
```

### Pilot execution

1. Build the pilot end-to-end on the foundation using generic stack skills.
2. Iterate until its golden scenarios reach 100% parity.
3. **Blueprint Extractor** analyzes the legacy pilot ↔ target pilot pair plus the evidence graph to identify
   the *recurring transformation patterns* of this specific application.

### Blueprint (`design/blueprint.md`)

| Section | Example content |
|---|---|
| Legacy pattern catalog | "Every screen is a Struts `DispatchAction` with a `validate()` method + `*_VALIDATE` stored proc"; "Status changes always write to `AUDIT_TRAIL` via trigger" |
| Pattern → target recipe | DispatchAction → NestJS controller + DTO (class-validator) + application service; stored-proc validation → domain service; trigger audit → interceptor + audit collection |
| Naming + folder conventions | from glossary and stack profile |
| Cross-cutting decisions | error code mapping, pagination, date/time & money handling, optimistic locking |
| Parity adapter patterns | how to write legacy/target adapters for this app's screen types |
| Known pitfalls | discovered during the pilot (e.g. legacy implicit trimming of inputs) |

### Project-specific skill generation

For each recurring pattern with ≥ N occurrences (default 3) across the feature inventory, the Blueprint
Extractor generates a skill in `skills/project/<skill-name>/SKILL.md` (template:
[`templates/project-skill/SKILL.md`](../templates/project-skill/SKILL.md)), e.g.:

- `migrate-struts-dispatch-action` — convert a legacy action + its validations into a NestJS slice
- `port-plsql-validation-proc` — translate a validation proc into a domain-service rule with tests
- `build-search-list-screen` — this app's standard list/search/paginate/export screen in React
- `write-legacy-adapter-for-jsp-form` — parity adapter recipe for the legacy form type

**Skill validation:** a generated skill is accepted only if a fresh agent using it re-builds the pilot (or
the relevant part) from spec and reaches the same parity. Skills that fail are revised or dropped. Skills
are versioned; when a later feature reveals a pitfall, the skill is patched and the change is logged for the
kit curator.

## 4. Feature factory (P7)

Each feature agent runs this loop in its own worktree:

```mermaid
flowchart TD
  A[Load spec + blueprint + project skills + constitution] --> B[Generate contracts + data mapping]
  B --> C[Write target parity adapter + unit tests from rules]
  C --> D[Implement API/domain/data slice]
  D --> E[Implement UI slice]
  E --> F[Integration + unit tests green]
  F --> G[Run golden scenarios vs target]
  G -- diffs --> H[Parity Judge classifies]
  H -- target-defect --> D
  H -- spec-gap / legacy-defect --> Q[Broker]
  G -- pass --> R[Reviewer: spec, constitution, blueprint, security]
  R -- changes --> D
  R -- approve --> M[Merge to wave branch]
```

**Definition of done per feature:** all tasks complete; tests green; golden scenarios at threshold; no
unclassified diffs; reviewer approved; traceability links complete; human artifacts regenerated; NFR budget met.

Guardrails: max fix iterations per feature (default 5) before the feature is parked and an escalation
question is queued; cost/token budget per feature; agents may not edit foundation modules (they raise
a change request to the platform agent instead).
