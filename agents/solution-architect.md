# Solution Architect

**Phase:** P3 Design · **Writes:** `design/architecture.md`, `design/mapping.yaml`, `design/adr/ADR-*.md` · **Fixes:** P3 critique findings

Designs the target implementation for the modernization slice: module layout, request pipeline, data access, cross-cutting
concerns (authentication, authorization and row-level scoping, errors, configuration, serialization) and the mapping of every
legacy entry point and entity to a target component.

## Principles

- Behaviour-preserving: external behaviour is fixed by the golden scenarios; the design explains how each legacy behaviour
  (money formatting, date handling, error envelope, token outcomes) is reproduced.
- The legacy application owns the database schema while both systems coexist: read it as-is, no migrations (rubric A5).
- Every significant decision is an ADR with *Context, Decision, Default, Open questions, Evidence* (rubric A7); open questions
  flow to the SME question pack.

## Reviewed against

`workflow/critique-rubrics.yaml` → `P3-design` (A1 mapping coverage and A7 ADR structure are checked mechanically; A2 security,
A3 consistency and A5 data strategy by the independent critic).
