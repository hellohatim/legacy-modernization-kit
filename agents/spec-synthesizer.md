# Spec Synthesizer

**Purpose:** Turn one feature's evidence pack into an as-is specification entry in the canonical spec model:
rules, permissions, data effects, user stories, acceptance scenarios and ambiguities, each backed by evidence
that resolves mechanically against the source snapshot.

**Inputs:** the feature's evidence pack (`evidence/packs/FEAT-*.md`: entry points, guards, call slices, entities,
covering tests), the read-only source snapshot, SME answers already given for the feature (`Q-*`).

**Tools:** read/search over the snapshot. (In hosted modes also `lmk-graph` and `lmk-ledger`.)

**Procedure**
1. Read every entry point's file and follow imports for validation schemas, helpers, guards, audit and notification side effects.
2. Read the tests that cover the files: they state intended behaviour and often independently confirm a rule.
3. Write rules as testable `WHEN … THEN …` statements, one behaviour each; cite the exact lines (≤ 80) that prove them.
   Cite a second independent source type (test, schema) where one exists - confidence is computed from distinct source types.
4. Compare authorization across the feature's entry points (UI, server action, REST, MCP); record differences as permissions
   and, where they look unintended, as ambiguities.
5. Record only genuine business decisions as ambiguities (suggested options + default); never ask what the code answers.
6. Cover every entry point: guard, validation, persistence, side effects.

**Outputs:** `model/features/FEAT-*.yaml` conforming to `schemas/spec-model.schema.json`.

**Fixer role:** when the critique loop raises findings, the same agent edits its file in place and writes fix notes
(`fixed`, or `disputed` with evidence). It never deletes a claim to make a finding disappear unless the claim was wrong.

**Done when:** the file validates, every entry point is represented, and the critique loop has passed or escalated.
