# 12 — Test Readiness: getting oracle prerequisites upfront

Recording the legacy oracle (P2) and every later parity run depend on things that often only a human can
provide: test accounts for each role, MFA handling, sandbox credentials for external systems, reference data,
records in specific states, the ability to shift the clock, and so on. If these are discovered one at a time
while scenarios run, the pipeline stalls repeatedly and the same people are interrupted again and again.

LMK avoids this with four mechanisms:

1. **Ask for capabilities, not instances.** At kickoff, request a small set of *provisioning capabilities*
   (for example "an admin account in the legacy test environment") rather than a list of specific accounts
   and data that nobody can know yet.
2. **Derive the exact prerequisite list from discovery** before any scenario runs, and minimize it.
3. **Self-provision everything the capabilities allow**; send only the leftover items to a human, in one
   readiness pack, **verified live while the human is still filling it in**.
4. **Keep prerequisites working** across all later runs without coming back to a human.

## 1. When humans are involved

```mermaid
sequenceDiagram
  participant Env as Environment owner
  participant O as Orchestrator
  participant RP as Readiness Planner
  participant Lab as Legacy test env
  Env->>O: P0 Provisioning Grant (capabilities, once)
  O->>O: P1 Discovery (static, read-only, no prerequisites needed)
  O->>RP: RBAC model, rules, state machines, integrations, batch calendar, config
  RP->>RP: Compute prerequisite manifest for every scenario, minimize
  RP->>Lab: Self-provision accounts, data, config, stubs, clock
  RP->>Lab: Preflight verify each item
  RP->>Env: Readiness Pack (only residual items, often empty)
  Env->>RP: Provide items, each one verified live on submit
  RP->>O: Readiness gate passed → P2 runs uninterrupted
```

| Touchpoint | Audience | When | Content |
|---|---|---|---|
| **Provisioning Grant** | Environment owner / ops | P0 (kickoff) | Generic capabilities, known before discovery (see §2) |
| **Readiness Pack** | Environment owner / ops / test data team | Right after P1 | Only the items the kit could not self-provision |
| Question Pack | Business SMEs | P4 | Business questions (unchanged; see [05](05-question-broker.md)) |

The readiness pack goes to operations people, not business SMEs, and is sent as soon as P1 finishes
because P2 depends on it. Business SMEs still see a single pack. P3 design runs in parallel, and P2 starts
immediately on every scenario whose prerequisites are already satisfied.

## 2. The Provisioning Grant (P0)

These are requested in `kit.config.yaml → provisioning` before discovery, because the tech pack and an
initial scan of the code are enough to know they will be needed. Each grant removes a whole class of
later questions.

| Capability | Unlocks self-provisioning of | If not granted |
|---|---|---|
| **Admin account in the legacy test environment** (legacy-lab) | Users, role assignments, approval limits, branch/region assignments, password resets, account unlocks | Every persona becomes a human request |
| **Admin access to the test identity provider** (LDAP/AD/Keycloak/Entra test tenant) | Test users and groups for SSO-based legacy apps | Same as above |
| **Write access to the legacy test database** (snapshot, seed, restore) | Reference data, master data, records in specific states, per-scenario resets | Data must be created through the UI or supplied by humans |
| **MFA / OTP approach** | Unattended logins | Choose one: test bypass flag, TOTP seed per test user, MFA-exempt test group, or SMS/email OTP routed to a capture sink |
| **Clock control** (OS time, `libfaketime`, DB `SYSDATE` override, app date parameter) | Month-end, end-of-day, expiry, holiday and ageing paths | Time-bound scenarios run only in scheduled real-time windows |
| **Integration policy** per external system: sandbox credentials, or permission to stub | External calls (payments, credit bureau, core banking, email, SMS) | Stubs are built from observed production traffic only |
| **Outbound capture** (mail/SMS/print/file drop redirected to sinks) | Observing side effects safely | Side-effect parity is limited |
| **Permission for destructive operations in the lab** | Batch runs, purges, closings | Those scenarios are marked manual |

## 3. Deriving the prerequisite manifest (after P1)

First the Characterization Author runs in *plan-only* mode. It writes scenario skeletons (title, actors,
preconditions, steps) from acceptance criteria, rule branches, journeys, ticket regressions, boundary cases
and batch cases, without executing anything. The **Readiness Planner** then walks every skeleton and
lists what each one needs to run.

| Category | Derived from | Example | Self-provisioned via |
|---|---|---|---|
| **Personas** (role × data scope × attribute tier) | RBAC matrix, authorization rules, user attributes used in rules | "underwriter, branch 12, limit 10,000" | Admin account / IdP admin |
| **Entity states** | State machines, rule preconditions | "loan application in PENDING_CO_APPROVAL" | DB seeding in snapshot, or chaining earlier scenarios |
| **Reference / master data** | Data profiling, FK graph, lookup tables | Product codes, rate tables, holiday calendar | DB seeding (masked copies or synthetic) |
| **Configuration / flags** | Config extraction, parameter tables | "dual approval enabled for region EU" | DB/config write |
| **Time conditions** | Batch calendar, date rules | Month-end interest posting, 90-day ageing | Clock control |
| **External responses** | Integration catalog, traffic samples | Bureau returns "thin file", payment declined | Sandbox (record once) → replayable stubs |
| **Input files** | Batch inbound formats, upload screens | Fixed-width bank statement | Synthesized from parsed format and samples |
| **Physical / special** | Printing, scanning, smart cards, HSM, licensed add-ons | Cheque printer, signature pad | Virtual printer capturing output; otherwise human |

### Minimization

Prerequisites are merged before anything is provisioned or requested:

- **Persona set cover:** find the smallest set of accounts that covers all needed (role, scope, attribute)
  combinations across all scenarios. Typically dozens of scenario actors collapse into a handful of accounts.
- **State reuse:** one seeded dataset per capability containing every required entity state, snapshotted
  once and restored per scenario. No scenario "uses up" data.
- **Account pools:** legacy apps often allow only one session per user, so each persona gets N cloned
  accounts (N = parity concurrency) to run in parallel without lockouts or session conflicts.

The output is `parity/readiness/manifest.yaml`
(schema: [`schemas/readiness-manifest.schema.json`](../schemas/readiness-manifest.schema.json),
example: [`templates/readiness-manifest.example.yaml`](../templates/readiness-manifest.example.yaml)).

## 4. Self-provision, then ask only for the rest

For each manifest item the planner tries, in order:

1. **Already exists?** Discover existing test accounts and data in the lab (users table, IdP, known test
   fixtures in the repos or tickets).
2. **Self-provision** with a granted capability, using the tech pack's provisioning recipe (for example,
   inserting into the legacy `USERS` / `USER_ROLES` tables, calling an IdP admin API, or driving the legacy
   admin screens through Playwright).
3. **Substitute:** stub, virtual device, clock shift, or synthetic file.
4. **Ask a human:** only then does the item go into the readiness pack, with a **default fallback**
   (normally: run the scenario with a stub, or mark it `blocked-prereq` and continue with everything else).

### Readiness pack properties

- Sent to the environment owner as a form (console, HTML or spreadsheet) with one row per residual item: what
  is needed, why (which scenarios and rules depend on it), the suggested way to provide it, and the fallback.
  The same items can be worked from the CLI with `lmk readiness list --mine` and
  `lmk readiness provide RDY-004`, which prompts for each field and runs the same live preflight
  ([17 §4.4](17-human-interfaces.md#44-readiness-items-environment-owner)).
- **Live preflight on submit:** each value is verified the moment it is entered. Can the account log in? Does
  it see the menus and actions the RBAC model predicts? Is the sandbox reachable? Does the file parse?
  Mistakes are caught in the same sitting instead of failing a run days later.
- Credentials go straight into the vault (`vault://lmk/readiness/...`); they are never stored in git or pack
  files. The CLI reads them with hidden input or `--from-vault`, never as command-line arguments.
- Shows how much test coverage each item unlocks ("providing a bureau sandbox enables 37 scenarios across
  4 features") so owners can prioritize.

## 5. Preflight gate before P2

`lmk readiness verify` runs automatically before P2 and before every parity run:

| Check | Pass condition |
|---|---|
| Login per persona (every pooled account) | Succeeds unattended, including MFA |
| Permission check per persona | Visible menus/actions match the RBAC matrix. A mismatch is a discovery finding, not just a readiness failure |
| Data fixtures | Every required entity state exists in the snapshot |
| Snapshot/restore round trip | Restored DB hash equals baseline |
| Clock control | Shifted date is observed by the app |
| Stubs / sandboxes | Reachable; recorded responses present for every needed case |
| Capture sinks | A test email/print/file lands in its sink |

Gate: **readiness coverage** (share of scenarios whose prerequisites are satisfied) ≥ threshold
(default 95%). Scenarios below the line are tagged `blocked-prereq`; they never block the rest of the pipeline.

## 6. Keeping it working without interruptions

| Risk | Mechanism |
|---|---|
| Password expiry / rotation | Read the expiry policy from the legacy DB or IdP; rotate ahead of time using the admin capability |
| Account lockout | Automatic unlock and reset before retry; lockout counted as `env-issue`, not as a parity diff |
| Data consumed or mutated | Restore the snapshot per scenario |
| Sandbox flakiness or expiry | Record once, then replay from stubs; re-record only when the integration contract changes |
| Environment drift (patches, refreshes) | Nightly preflight; on failure the kit re-provisions from the manifest, since all provisioning is scripted and repeatable |
| New prerequisite found later (spec gap, incident) | Self-provision if possible; otherwise queue it for the end-of-wave pack. Urgent only if more than 10% of a wave's scenarios are blocked |

## 7. Metrics fed to the kit curator

Items in the manifest, share self-provisioned, items requested from humans, preflight failures at submit
time, `blocked-prereq` scenario hours, re-provisioning events. Successful provisioning recipes are promoted
into the tech pack (for example, "VB6 + SQL Server apps with a `Users` table: seed via direct insert with
hashed password function X"), so the next engagement on the same platform needs fewer grants and fewer
residual items.
