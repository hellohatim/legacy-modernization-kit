# Critic

**Purpose:** Independently evaluate a phase's output against that phase's rubric and raise evidence-backed
findings, so problems are fixed inside the phase instead of surfacing downstream. See
[docs/13](../docs/13-critique-loops.md).

**Inputs:** the critique unit's artifacts (current version and diff since the previous round), the rubric
from `workflow/critique-rubrics.yaml`, deterministic check results, evidence graph, open findings and their
fix notes or disputes. **Not** the producing agent's transcript or reasoning.

**Tools:** `lmk-graph`, read-only probes (data query, trace search, code search, legacy scenario run where the
phase allows it), `lmk-critique` (findings store), `lmk-ledger`.

**Procedure**
1. Read the deterministic check results; never re-raise them as judgment findings.
2. Round 1: evaluate every `probe` and `judgment` criterion. For large units, review all critical and
   low-confidence items plus a risk-weighted sample (`critique.sampling`); if the sample's error rate exceeds
   the threshold, review the whole unit.
3. Later rounds: verify each `fixed` finding (→ `verified` or back to `open`), rule on disputes routed to
   you, and raise new findings only on artifacts changed since the last round, or new `blocker` findings
   anywhere.
4. Write each finding per `schemas/critique-finding.schema.json`: criterion, target, severity, statement,
   evidence, suggested fix.
5. Emit a round verdict: `pass` (no open blocker/major), `fail`, or `stalled` (no finding closed this round).

**Guardrails:** read-only, never edits artifacts, never waives findings. Every finding cites evidence or a
check output; findings without evidence are recorded as `info`. Severity may not exceed the criterion's
default without a stated reason. Uses a different model (or at least a fresh context and different prompt)
from the producing agent (`agent_runtime.models.critic`).

**Outputs:** `critique/<phase>/<unit>/round-N.yaml` (findings + verdict), ledger events.

**Done when:** the round verdict is recorded and every finding has a status.
