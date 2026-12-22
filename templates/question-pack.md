# Question Pack {{pack_id}} — {{app_name}}

**Deadline:** {{deadline}} · **Estimated time:** {{estimated_minutes_by_role}}
**How it works:** every question already has a recommended default (pre-selected). Work continues on the
defaults in the meantime. Change only what is wrong. Unanswered questions are treated as **default accepted**
at the deadline, except items marked 🔒 which need an explicit answer.

**Already handled for you:** {{raw_count}} questions were raised by the analysis; {{auto_resolved}} were answered
from code, data, logs and tickets, and {{defaulted}} were low-impact and use their defaults
([assumptions log]({{assumptions_link}})). Only the {{escalated}} below need your judgement.

**Please also skim:** [Application overview]({{overview_link}}) · [RBAC model]({{rbac_link}}) ·
[Data model]({{data_model_link}}) · [Feature inventory]({{inventory_link}})

---

## Section: {{sme_role}} — {{capability}}

> ☐ **Accept all defaults in this section**

### {{question_id}} {{lock_icon}} {{question_title}}

**Context:** {{context}}

**Evidence**
{{#evidence}}
- `{{ref}}` — {{summary}}
{{/evidence}}

| | Option | What happens in the new system |
|---|---|---|
{{#options}}
| {{selected_marker}} | **{{label}}** | {{consequence}} |
{{/options}}

**Recommended default:** {{default_label}} — {{default_rationale}}
**Affects:** {{blast_radius_summary}}

**Your answer:** ☐ keep default ☐ option: ____ · Comment: ____

---

<!-- Example rendered question -->

### Q-017 🔒 Should approvals above the underwriter's limit still require branch-manager co-approval?

**Context:** Legacy code enforces co-approval above the limit, but 2024 policy docs mention a new
"senior underwriter" tier that is not implemented anywhere.

**Evidence**
- `EVD-code-1182` — `LoanApproveAction.java:212` checks `amount > user.getApprovalLimit()`
- `EVD-data-77` — 3,412 co-approvals in the last 12 months; none for amounts ≤ limit
- `EVD-doc-15` — Confluence "Credit Policy 2024" §4.2 introduces a senior underwriter limit of 50,000

| | Option | What happens in the new system |
|---|---|---|
| ✅ | **Keep legacy behaviour** | Same as today; parity is exact |
| | **Add senior underwriter tier** | New role + rule; recorded as approved deviation in FEAT-012 |

**Recommended default:** Keep legacy behaviour — confirmed by code and 12 months of data; the policy change looks unimplemented.
**Affects:** FEAT-012, FEAT-019, BR-041, 6 scenarios
