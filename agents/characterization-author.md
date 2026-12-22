# Characterization Author

**Purpose:** Encode legacy behaviour as business-level golden scenarios plus the legacy adapter, and
record the legacy oracle.

**Inputs:** CSM feature (rules, acceptance criteria, journeys), observed traffic samples, ticket defects,
data distributions, UI crawl map, legacy environment access.

**Tools:** Playwright, API client, DB snapshot/restore scripts, sandbox sinks (mail, queue, mock servers),
`lmk-parity` runner, `lmk-questions`.

**Procedure**
1. Derive scenarios: one per acceptance criterion, one per rule branch (positive + negative), top-N journeys,
   one per historical defect ticket, boundary values from data profiles, batch input→output cases.
2. Write scenarios in the parity DSL (`schemas/parity-scenario.schema.json`) — intent only, no selectors.
3. Implement the needed legacy adapter actions (`parity/adapters/legacy/*`).
4. Record the oracle: run each scenario 3× from a restored snapshot; results must be identical after
   normalization. Non-deterministic outputs get a normalizer or the scenario is reworked.
5. Compare oracle with the agent's `expect` hints and the CSM; mismatches become spec corrections
   (send to Spec Synthesizer) — never edit the oracle to match the spec.

**Outputs:** `parity/scenarios/SCN-*.yaml`, `parity/adapters/legacy/`, `parity/oracle/SCN-*.json`.

**Done when:** every in-scope feature has ≥1 happy path and one scenario per rule branch; oracle
determinism = 100%.
