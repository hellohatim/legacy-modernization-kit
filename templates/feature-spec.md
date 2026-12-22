<!-- lmk:feature={{id}} lmk:csm-version={{csm_version}} — regenerated from model/features/{{id}}.yaml; edits are ingested back by id -->
# Feature Specification: {{name}}

**Feature ID**: {{id}} · **Capability**: {{capability}} · **Status**: {{status}} · **Confidence**: {{confidence}}
**Legacy entry points**: {{entry_points}} · **Wave**: {{priority.wave}}

## User Scenarios & Testing *(mandatory)*

{{#each user_stories}}
### {{id}} — As {{as}}, I want {{i_want}}, so that {{so_that}}
{{/each}}

### Acceptance Scenarios
{{#each acceptance}}
{{@index}}. **Given** {{given}}, **When** {{when}}, **Then** {{then}} <!-- {{id}} → {{scenario}} -->
{{/each}}

### Edge Cases
{{#each edge_cases}}
- {{this}}
{{/each}}

## Requirements *(mandatory)*

### Functional Requirements (business rules)
{{#each rules}}
- **{{id}}** ({{kind}}, confidence {{confidence}}): {{statement}} <!-- evidence: {{evidence}} -->
{{/each}}

### Clarifications (pre-resolved by LMK Question Broker)
{{#each open_questions}}
- {{id}}: {{question}} → **{{resolution}}** ({{status}})
{{/each}}
{{#each unresolved}}
- [NEEDS CLARIFICATION: {{question}} — proceeding with default: {{default}}]
{{/each}}

### Key Entities
{{#each entities}}
- **{{name}}**: {{summary}}
{{/each}}

### Integrations
{{#each integrations}}
- {{id}} — {{summary}}
{{/each}}

## Parity
- Golden scenarios: {{scenario_ids}}
- Approved deviations from legacy: {{#each deviations}}{{id}} ({{kind}}: {{description}}); {{/each}}
- Performance budget: p95 ≤ {{nfr.p95_ms}} ms × {{parity.performance_budget_factor}}

## Success Criteria
- 100% of critical golden scenarios pass against target; weighted parity ≥ {{parity.thresholds.overall_weighted}}
- RBAC matrix for this feature matches the approved model
