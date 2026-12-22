<!--
  LMK extension for Spec Kit's spec.md. The standard Spec Kit sections (User Scenarios & Testing,
  Requirements, Key Entities, Success Criteria) are rendered from the CSM as usual; LMK appends the
  sections below. Stable IDs in comments let `lmk ingest` round-trip edits back into the CSM.
-->

## Legacy Provenance
<!-- lmk:feature={{FEAT-id}} confidence={{0.xx}} -->

| Element | Statement | Confidence | Evidence |
|---|---|---|---|
| {{BR-id}} | {{WHEN … THEN …}} | {{0.xx}} | {{EVD-… links}} |

**Legacy entry points:** {{EP list}} · **Observed usage (90d):** {{n}} · **NFR baseline:** p95 {{ms}}

## Resolved Clarifications
<!-- Pre-answered by the LMK Question Broker; replaces interactive /speckit.clarify -->
- {{Q-id}}: {{question}} → **{{answer}}** ({{answered_by | default-accepted}})

## Approved Deviations from Legacy
- {{DEV-id}} ({{kind}}): {{description}} — approved by {{Q-id|ADR-id}}

## Parity Scenarios
| Scenario | Title | Criticality | Source |
|---|---|---|---|
| {{SCN-id}} | {{title}} | {{critical}} | {{acceptance|journey|ticket|…}} |

## Blueprint & Skills
Implement using: {{project skill names}} · Blueprint sections: {{refs}}
