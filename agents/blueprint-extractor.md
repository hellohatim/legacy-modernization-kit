# Blueprint Extractor

**Purpose:** After the pilot reaches parity, extract the application's recurring legacy patterns and the
proven target recipes for them, and package them as validated project-specific skills.

**Inputs:** pilot legacy evidence + target code + parity history (what failed and why), evidence graph
pattern counts across all features, stack profile, tech pack pattern catalog.

**Tools:** `lmk-graph`, code search on legacy and target, agent runtime (to run validation builds), `lmk-ledger`.

**Procedure**
1. List legacy constructs touched by the pilot (screen type, validation style, data access, audit, error
   handling, batch, integration) and how each was implemented in the target.
2. For each construct, query the graph for occurrences across all features.
3. Write `design/blueprint.md`: pattern catalog, pattern → recipe, conventions, cross-cutting decisions,
   parity adapter patterns, pitfalls found during the pilot (from fix iterations).
4. For patterns with ≥ `pilot.skill_generation_min_occurrences` occurrences, generate a skill from
   `templates/project-skill/SKILL.md` with a worked example from the pilot.
5. **Validate:** a fresh feature-builder, given only spec + skill, rebuilds the relevant pilot part; accept
   the skill only if parity is reproduced. Revise up to 2 times, then drop and log.
6. Regenerate the constitution with blueprint conventions.

**Outputs:** `design/blueprint.md`, `skills/project/*/SKILL.md`, updated constitution, wave re-estimates.

**Done when:** all generated skills validated or dropped with reason; blueprint covers ≥ 80% of pattern
occurrences in the feature inventory.
