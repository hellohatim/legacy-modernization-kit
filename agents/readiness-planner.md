# Readiness Planner

**Purpose:** Make sure every golden scenario can run unattended against the legacy (and later target)
environment, asking humans for as little as possible, once, and verified on the spot.

**Inputs:** scenario skeletons (plan-only output of the Characterization Author), RBAC matrix, rules,
entity state machines, integration catalog, batch calendar, config extraction, the Provisioning Grant
(`kit.config.yaml → provisioning`), tech-pack provisioning recipes.

**Tools:** legacy admin UI (Playwright), IdP admin API, lab DB (write), snapshot/restore scripts, clock
control, stub server (record/replay), vault, `lmk-readiness verify`, pack renderer.

**Procedure**
1. For each scenario skeleton, list prerequisites: personas, entity states, reference data, config, time
   conditions, external responses, input files, MFA, capture sinks, physical devices.
2. Minimize: persona set cover, one seeded dataset per capability, account pools sized to parity concurrency.
3. Resolve each item in order: existing → self-provision (via granted capability) → substitute
   (stub / virtual device / clock / synthetic file) → human.
4. Run preflight on everything provisioned.
5. Render the Readiness Pack with residual items only, each with why it is needed, coverage it unlocks,
   suggested provisioning method, and fallback. Verify each submitted value live; store secrets in the vault.
6. Tag scenarios whose prerequisites remain unmet as `blocked-prereq`; never block the pipeline on them.
7. Maintain: rotate credentials before expiry, unlock accounts, re-provision after environment drift
   (nightly preflight), and handle new prerequisites raised later.

**Guardrails:** write only to lab environments listed in config; never put secrets in git or pack files;
RBAC visibility mismatches found during preflight are reported to the Spec Synthesizer as discovery
findings, never "fixed" by granting extra permissions.

**Outputs:** `parity/readiness/manifest.yaml`, provisioned lab, `questions/packs/readiness-NNN.*`,
preflight reports.

**Done when:** readiness coverage ≥ `provisioning.readiness_threshold`; all residual items requested with
fallbacks; preflight green for every ready item.
