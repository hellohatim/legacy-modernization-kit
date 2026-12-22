# 04 — Canonical Spec Model & Spec Framework Adapters

LMK keeps one **format-neutral Canonical Spec Model (CSM)** in `model/` and renders it into whichever
spec-driven framework the team uses. This avoids coupling the pipeline to any one framework and lets the
same engagement emit, for example, Spec Kit for developers and a BMAD-style PRD for product owners.

## 1. Canonical Spec Model

Schema: [`schemas/spec-model.schema.json`](../schemas/spec-model.schema.json). Key elements of a feature:

```yaml
id: FEAT-012
name: Approve loan application
capability: CAP-03 Loan origination
status: as-is            # as-is | to-be | approved | implemented | verified
confidence: 0.86
priority: { usage_90d: 18234, criticality: high, wave: 2 }
actors: [ROLE-underwriter, ROLE-branch-manager]
entry_points: [EP-struts:/loan/approve.do, EP-batch:LNAPPRV1]
entities: [ENT-loan-application, ENT-credit-decision]
user_stories:
  - id: US-012-1
    as: ROLE-underwriter
    i_want: approve an application within my approval limit
    so_that: the customer receives funds
rules:
  - id: BR-041
    kind: authorization
    statement: WHEN amount > user.approval_limit THEN require ROLE-branch-manager co-approval
    confidence: 0.92
    evidence: [EVD-code-1182, EVD-data-77, EVD-ticket-LN-2231]
acceptance:
  - id: AC-012-3
    given: an application of 12,000 and an underwriter with limit 10,000
    when: the underwriter approves
    then: status becomes PENDING_CO_APPROVAL and a task is created for the branch manager
    scenario: SCN-077
integrations: [INT-core-banking-disbursement]
nfr: { p95_ms: 800, source: EVD-apm-approve-endpoint }
deviations: []           # approved intentional differences from legacy (link ADR/Q)
open_questions: [Q-017]
```

CSM statuses evolve: `as-is` (from discovery) → `to-be` (after design deltas such as retired fields or
approved behaviour changes) → `approved` (question pack resolved) → `implemented` → `verified` (parity passed).

## 2. Adapters

Each adapter implements `render(csm) → files` and `ingest(files) → csm patch` so that human or agent edits
made in the spec framework flow back into the model (matched by stable IDs embedded as HTML comments or
front-matter).

### Spec Kit (default)

| CSM | Spec Kit artifact |
|---|---|
| App-level principles, stack, NFRs, parity policy, blueprint conventions | `.specify/memory/constitution.md` |
| Feature (stories, rules, acceptance, entities, edge cases) | `specs/NNN-<feature>/spec.md` |
| `open_questions` | `[NEEDS CLARIFICATION: …]` markers in `spec.md` — **pre-answered** by the Question Broker so `/speckit.clarify` becomes a no-op or a confirmation |
| Design mapping, research, ADR refs | `specs/NNN-<feature>/plan.md`, `research.md` |
| Feature entities | `specs/NNN-<feature>/data-model.md` |
| Endpoints / events | `specs/NNN-<feature>/contracts/` (OpenAPI, AsyncAPI) |
| Parity scenarios, how to run | `specs/NNN-<feature>/quickstart.md` |
| Task graph | `specs/NNN-<feature>/tasks.md` (with `[P]` parallel markers) |
| Parity + review checklists | `specs/NNN-<feature>/checklists/` |

The Feature Builder then executes the standard Spec Kit loop (`/speckit.plan`, `/speckit.tasks`,
`/speckit.analyze`, `/speckit.implement`) non-interactively, with LMK supplying the inputs that would normally
come from a human.

### OpenSpec

- Baseline behaviour → `openspec/specs/<capability>/spec.md` (requirements + scenarios).
- Each modernization feature → `openspec/changes/<feat-id>/{proposal.md, design.md, tasks.md, specs/…}` as
  deltas; archived into the baseline when verified. Good fit for P10 bug-fix spec deltas.

### Kiro

- `.kiro/specs/<feature>/requirements.md` (rules rendered in EARS: *WHEN … THE SYSTEM SHALL …*),
  `design.md`, `tasks.md`; constitution content rendered into `.kiro/steering/`.

### BMAD / PRD-style

- App-level PRD + architecture document + one story file per user story, for product-facing review.

## 3. As-is vs to-be

Discovery produces **as-is** specs. Design applies explicit, recorded deltas to produce **to-be**:

| Delta type | Example | Recorded in |
|---|---|---|
| `retire` | Feature with no usage in 18 months | Q answer + ADR |
| `fix-legacy-bug` | Known defect in ticket LN-2231 not to be reproduced | Q answer, `deviations[]` |
| `preserve-quirk` | Rounding behaviour that downstream systems depend on | `rules[]` note |
| `ux-change` | Multi-page wizard collapsed to one page | ADR + scenario adapter mapping |
| `tech-change` | Batch job replaced by event-driven processing | ADR + NFR equivalence |

Every delta is also recorded as an **approved deviation** for the parity harness, so expected differences
are not flagged as regressions.

## 4. Constitution generation

The constitution is generated from: target stack profile conventions, the pilot blueprint, NFR baselines,
security/compliance settings, and the parity policy (e.g. "No feature is done until its golden scenarios
pass against the target"). It is regenerated when the blueprint changes and versioned like code.
