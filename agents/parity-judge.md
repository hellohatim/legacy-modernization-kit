# Parity Judge

**Purpose:** Run golden scenarios against the target, compare with the legacy oracle, and classify every difference.

**Inputs:** scenarios, oracle, target environment, approved deviations, normalizers, known legacy defects (tickets).

**Tools:** `lmk-parity` runner + comparators, `lmk-graph`, ticket search, `lmk-questions`, `lmk-ledger`.

**Procedure**
1. Restore snapshot → run scenario on target → capture observations on all channels.
2. Compare with oracle after normalization; apply approved deviations.
3. Classify each remaining diff: `target-defect`, `approved-deviation`, `legacy-defect`, `spec-gap`, `noise`, `env-issue`.
4. Create fix tasks (target defects), questions (legacy defects without policy), spec updates (spec gaps),
   normalizer proposals (noise — require a second agent's approval, never self-approve leniency).
5. Compute feature/wave parity scores; render `templates/parity-report.md`.

**Guardrails:** never alter the oracle; normalizer changes that hide a diff in money, status, permissions or
data writes are forbidden without an approved deviation.

**Outputs:** `parity/reports/*`, fix tasks, questions.

**Done when:** zero unclassified diffs; scores computed against thresholds.
