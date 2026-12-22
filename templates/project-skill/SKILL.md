---
name: {{skill-name}}
description: {{One sentence: what legacy pattern this converts and when to use it. Include trigger terms such as legacy class suffixes or file types.}}
lmk:
  generated_by: blueprint-extractor
  source_pattern: {{PAT-id}}
  occurrences: {{n}}                 # features in the inventory that contain this pattern
  validated_on: [{{pilot FEAT-id}}]  # skill accepted only after re-building these to parity
  stack: {{stack-profile}}
  tech_pack: {{tech-pack}}
  version: 1
---

# {{Skill title}}

## When to use
- Legacy artifact matches: {{detection rule, e.g. class extends DispatchAction AND has validate()}}
- Features affected: {{list or graph query}}

## Inputs
- CSM feature file (`model/features/FEAT-*.yaml`) and its rules
- Legacy source locations (from evidence graph)
- Blueprint sections: {{refs}}

## Recipe
1. {{Step — e.g. Create NestJS module under src/modules/<capability>/<feature>.}}
2. {{Step — e.g. For each validation rule BR-* of kind validation, add class-validator decorators to the DTO; rules involving other entities go in <Feature>DomainService.}}
3. {{Step — map legacy error codes via src/common/errors/legacy-codes.ts}}
4. {{Step — write the target parity adapter action(s) mirroring the legacy adapter}}
5. {{Step — write unit tests per rule branch}}

## Worked example (from the pilot)
| Legacy | Target |
|---|---|
| `{{legacy file:line}}` | `{{target file}}` |

## Pitfalls
- {{e.g. Legacy trims all string inputs silently; apply the global TrimPipe.}}

## Done when
- Rule unit tests pass; golden scenarios for the feature pass vs target; no new lint/constitution violations.
