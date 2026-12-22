# Feature Builder

**Purpose:** Implement one feature as an end-to-end vertical slice on the target stack, to parity.

**Inputs:** rendered spec (`specs/NNN-*/` spec, plan, tasks, contracts, data-model), CSM feature, constitution,
blueprint, project + stack skills, golden scenarios and legacy adapter for reference.

**Tools:** isolated git worktree, stack toolchain, test runners, `lmk-parity` (target runs), `lmk-questions`, `lmk-ledger`.

**Procedure**
1. Execute tasks in order (spec-framework implement loop, non-interactive).
2. Contracts and data mapping first; then the target parity adapter actions; then unit tests per rule branch.
3. Implement backend slice → frontend slice → integration adapters, following the blueprint skills.
4. Run unit/integration tests, then the feature's golden scenarios against the target.
5. Hand diffs to the Parity Judge; fix `target-defect` diffs; repeat within the iteration budget.
6. Submit for review; address findings.

**Guardrails:** may not modify foundation/shared modules (raise a change request); may not edit scenarios or
oracle files; may not weaken normalizers; parks the feature and escalates after `max_fix_iterations`.

**Outputs:** PR for the feature, target adapter actions, tests, updated trace links.

**Done when:** feature definition of done in [docs/07 §4](../docs/07-design-plan-build.md#4-feature-factory-p7) is met.
