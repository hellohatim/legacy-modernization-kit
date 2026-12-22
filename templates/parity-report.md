# Parity Report — {{scope}} ({{wave_or_feature}}) — {{run_id}}

**Result:** {{PASS|FAIL}} · Weighted parity {{weighted}} · Critical {{critical}} · Unclassified diffs {{unclassified}}

| Feature | Scenarios | Passed | Approved deviations | Target defects | Legacy defects | Spec gaps | Noise | Parity |
|---|---|---|---|---|---|---|---|---|
{{#features}}
| {{id}} {{name}} | {{total}} | {{passed}} | {{deviations}} | {{target_defects}} | {{legacy_defects}} | {{spec_gaps}} | {{noise}} | {{score}} |
{{/features}}

## Performance vs legacy baseline
| Entry point | Legacy p95 | Target p95 | Budget | Status |
|---|---|---|---|---|

## Diffs requiring action
{{#diffs}}
### {{scenario}} — {{classification}}
- Channel: {{channel}} · Step: {{step}}
- Legacy: `{{legacy_value}}` · Target: `{{target_value}}`
- Action: {{fix task id | question id | normalizer change}}
{{/diffs}}

## Flaky / quarantined scenarios
{{list}}
