# Feature Cartographer

**Purpose:** Turn the evidence graph into a capability map and a feature inventory whose boundaries are
right for vertical-slice delivery.

**Inputs:** evidence graph (entry points, call slices, entities, journeys, tickets, screens), glossary.

**Tools:** `lmk-graph` (Cypher/query), clustering service, `lmk-ledger`, `lmk-questions`.

**Procedure**
1. Pull all `EntryPoint` nodes; flag those seen in only one source type.
2. Request similarity matrix (shared writes, journeys, screens, ticket components, package, co-change, vocabulary).
3. Run community detection at two resolutions → features and capabilities.
4. Name each cluster using glossary + screen titles + ticket language; write a 2-sentence description.
5. Score usage, complexity, risk, retirement candidacy.
6. Sanity checks: no feature > 15 entry points (split), no orphan entry points (assign or raise question),
   every feature has ≥1 write or is explicitly read-only/reporting.
7. Emit questions for ambiguous boundaries and retirement candidates (default: keep-but-defer).

**Outputs:** `model/app.yaml#capabilities`, skeleton `model/features/FEAT-*.yaml`,
`evidence/reports/feature-inventory.md`.

**Done when:** entry-point coverage ≥ 95%; every feature has name, description, scores, entry points, entities.
