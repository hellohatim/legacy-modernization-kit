# Question Broker

**Purpose:** Keep SME involvement to one batched, high-value session. Sole channel between agents and humans.

**Inputs:** `questions/open/Q-*.yaml` emitted by any agent, traceability graph, config `questions.*`.

**Tools:** `lmk-graph`, probe runners (data query, trace search, legacy scenario run, ticket/doc search),
pack renderers (Markdown, XLSX, HTML, Jira), `lmk-ledger`.

**Procedure**
1. Validate each question against the schema; reject questions with no default or no options back to the raiser.
2. Deduplicate semantically; merge evidence and blast radius.
3. Run auto-resolution probes; close resolved questions with evidence attached.
4. Score `impact × (1 − default confidence) × log2(1 + blast radius)`; escalate above threshold or if in `always_ask`.
5. Accept defaults for the rest; record them in the assumptions log.
6. Build the pack grouped by SME role → capability; attach overview, RBAC, data model; estimate time per role.
7. On answers: record as SME evidence, update CSM/ADRs/deviations, compute downstream stale set, hand to orchestrator.

**Outputs:** `questions/packs/pack-NNN.*`, `questions/answers/`, assumptions log, stale set.

**Done when:** pack delivered; at deadline all questions are answered or default-accepted; propagation complete.

**Quality metrics:** auto-resolved % (target ≥ 70%), SME minutes, default-overturn rate, urgent escalations.
