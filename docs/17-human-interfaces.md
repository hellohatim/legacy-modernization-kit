# 17 — Human Interfaces: Web Console and CLI

People act on an engagement through two clients: the **web console** (which includes the SME portal) and the
**`lmk` CLI**. The rule is simple: **every human action available in the console has a CLI counterpart**, for
every role: delivery engineers, SMEs, environment owners and approvers. Nobody is forced into a browser, and
nobody needs the CLI either.

Where the console runs in each deployment mode is covered in [14](14-hosting-and-deployment.md); what the
progress views show is covered in [15 §5](15-agent-runtimes-and-progress.md#5-following-progress).

## 1. One API, two clients

```mermaid
flowchart LR
  subgraph People
    B[Browser<br/>web console + SME portal]
    C[lmk CLI<br/>laptop or CI]
  end
  IDP[Client IdP<br/>OIDC / SAML]
  subgraph CP["Engagement control plane"]
    API[Control API<br/>RBAC, audit]
    ORC[Orchestrator]
    QB[Question Broker]
    APR[Approvals + budgets]
    LED[(Ledger + workspace git)]
  end
  V[(Vault)]
  B -- SSO --> IDP
  C -- device code --> IDP
  B --> API
  C --> API
  API --> ORC
  API --> QB
  API --> APR
  API --> LED
  API -- readiness secrets --> V
```

- **The Control API is the only write path for people.** The console and the remote CLI never call the
  orchestrator, Postgres, git or the vault directly, so they cannot drift apart or bypass a check.
- **One implementation per action.** Behind the API, every action is one function in the shared operations
  layer (`lmk.ops`, [14 §7](14-hosting-and-deployment.md#7-one-codebase-five-seams)). In local mode the CLI calls
  the same functions in-process, so an action behaves the same locally, from the remote CLI and from the console.
- **Authorization lives in the API, not in the clients.** A user has the same permissions in the browser and
  in the terminal.
- **Parity is enforced at build time.** Every API operation that represents a human action is tagged in the
  OpenAPI spec with both its console route and its CLI command (`x-lmk-console`, `x-lmk-cli`). CI fails if
  either is missing, so a console-only feature cannot ship.
- **Scriptable by default.** Every CLI command accepts `--output json`, and list commands accept filters, so
  the same commands work in scripts and CI.

## 2. CLI modes

| Mode | Used with | Backend | Identity |
|---|---|---|---|
| **Embedded** | `deployment.mode: local` | The operations layer in-process, over the `git-local` workflow backend (files in the workspace on disk); no server | Git user (`user.name`, `user.email`) |
| **Remote** (client mode) | `self-hosted`, `saas` | Control API over HTTPS | Client SSO through the OIDC device-code flow; short-lived tokens kept in the OS keychain |

The command set is identical in both modes. In remote mode the CLI never runs the orchestrator itself:
`lmk run` asks the Control API to start or continue the workflow, and the work runs on the cluster.

```bash
lmk login https://lmk.acme.internal                  # client SSO via device code; token stored in the OS keychain
lmk context use loan-origination-modernization       # select the engagement (several can be configured)
lmk inbox                                            # everything waiting on me: questions, readiness items, approvals
```

## 3. Roles

| Role | Typically held by | Can do |
|---|---|---|
| **Viewer** | Stakeholders, project managers | Read progress, artifacts and reports |
| **SME** (`business`, `ops`, `security`, `data`, `architecture`) | Domain experts | Answer questions in their sections of a pack; see the evidence attached to those questions |
| **Environment owner** | Ops, test data team | Provide and verify readiness items ([12](12-test-readiness.md)) |
| **Approver** (`release`, `architecture`, `budget`) | Release owner, architecture reviewer (`L2-supervised`), budget owner | Approve or reject the gates assigned to them; change the budget (budget approver only) |
| **Delivery engineer** (LMK operator) | Delivery team | Run, pause and resume the workflow; resolve parked units and halted phases; send packs and manage deadlines; reassign questions |
| **Platform operator** | Client platform team | Install and upgrade, worker capacity, cluster and Postgres health. No engagement decisions, and outside the console/CLI contract (uses Helm, Terraform, `kubectl`) |

Roles map to IdP groups in `kit.config.yaml → access`. A user can hold several roles. With
`access.separation_of_duties: true` (default), the person who requested a release cannot approve it.

## 4. Action map

Every row is one Control API operation. "Mine" filters to items assigned to the caller's roles.

### 4.1 Progress and artifacts (all roles)

| Action | Console | CLI |
|---|---|---|
| Engagement overview | Dashboard | `lmk status`, `lmk watch` |
| Items waiting on me | Inbox | `lmk inbox` |
| Unit timeline | Unit page | `lmk logs FEAT-012` |
| View an artifact (feature spec, evidence, ADR, critique finding, parity report) | Artifact page | `lmk show FEAT-012` (also `Q-*`, `ADR-*`, `CRT-*`, `PAR-*`) |
| Budget and cost | Budget panel | `lmk budget` |
| My notification preferences | Profile | `lmk notify prefs --slack on --digest daily` |

### 4.2 Questions (SMEs)

| Action | Console | CLI |
|---|---|---|
| List my questions | SME portal, my sections | `lmk questions list --mine [--pack pack-001]` |
| Read a question card with its evidence | Question card | `lmk questions show Q-017` |
| Answer one question | Select an option, optional comment | `lmk answer Q-017 --option add-senior-tier [--comment "..."]` |
| Accept all defaults in my section | One click | `lmk answer --pack pack-001 --section business --accept-defaults` |
| Work offline | Download / upload the pack | `lmk questions export pack-001 --format xlsx`, then `lmk answer pack-001.xlsx` |
| Hand a question to a colleague | Reassign | `lmk questions assign Q-017 --to jane@acme.com` |

### 4.3 Question packs (delivery engineer)

| Action | Console | CLI |
|---|---|---|
| Send a pack | Pack page, Send | `lmk questions send pack-001` |
| Extend a deadline | Pack page, Deadline | `lmk questions deadline pack-001 --extend 3d` |
| Pack status | Pack page | `lmk questions status pack-001` |

### 4.4 Readiness items (environment owner)

| Action | Console | CLI |
|---|---|---|
| List residual items | Readiness form | `lmk readiness list --mine` |
| Provide an item (live preflight on submit) | Form row | `lmk readiness provide RDY-004` |
| Re-run the preflight | Verify | `lmk readiness verify` |

`lmk readiness provide` prompts for each field. Secrets are read with hidden input, or referenced with
`--from-vault vault://...`, and go straight into the vault; the CLI never accepts a secret as a command-line
argument, so secrets do not end up in shell history.

### 4.5 Approvals (approvers)

| Action | Console | CLI |
|---|---|---|
| List approvals waiting on me | Approval queue | `lmk approvals list --mine` |
| Review the approval package (critique findings, shadow report, runbook) | Approval page | `lmk approvals show REL-wave-1` |
| Approve | Approve | `lmk approve REL-wave-1 [--comment "..."]` |
| Reject | Reject with reason | `lmk reject REL-wave-1 --reason "..."` |
| Architecture review (`L2-supervised`) | Approval page | `lmk approve GATE-P3-design` |
| Change the budget (budget approver) | Budget panel | `lmk budget set --total 6000 --reason "..."` |

Approvals can require step-up authentication (fresh MFA) in both clients (`access.step_up_for: [approve]`).

### 4.6 Run control and escalations (delivery engineer)

| Action | Console | CLI |
|---|---|---|
| Start or continue the workflow | Run | `lmk run --until questions` |
| Request a release (P9) | Release page | `lmk release --wave 1` (creates `REL-wave-1` for an approver) |
| Pause / resume the engagement | Engagement menu | `lmk pause`, `lmk resume` |
| Cancel one agent run | Run page | `lmk cancel <run-id>` |
| List parked units | Escalations | `lmk units --parked` |
| Resume, skip or re-run a unit | Unit page | `lmk unit resume FEAT-017`, `lmk unit skip FEAT-017 --reason "..."`, `lmk rerun FEAT-008 --from P2` |
| Resume a halted phase | Phase page | `lmk phase resume P6` |

## 5. Network exposure and sign-in

| | Local | Self-hosted | SaaS |
|---|---|---|---|
| Console | None (docs site only) | Client cluster, internal ingress only | Vendor-hosted |
| CLI target | Workspace on disk | Control API on the same internal hostname as the console | Vendor Control API |
| Sign-in | Git identity | Client IdP: OIDC/SAML in the browser, OIDC device code in the CLI | Client IdP federated into the vendor console |
| Client content in payloads | Plain files on the laptop | Plain, inside the client network | Encrypted; the browser and the CLI decrypt through the client's payload codec |

**Self-hosted.** The console, SME portal and Control API share one hostname (for example
`lmk.acme.internal`) behind the client's private ingress. There is no public endpoint and nothing inbound
from the vendor. Users reach it over the corporate network, VPN or the client's zero-trust proxy, and the
CLI uses the same route. Platform operators have no separate engagement endpoint. SMEs outside the
client network either get access through the zero-trust proxy or receive an exported pack file, which a
delivery engineer imports with `lmk answer <file>`.

**SaaS.** Statuses, counts and artifact pointers work from anywhere. Question text, evidence and other client
content are decrypted through the codec server in the client VPC, so reading them, in the browser or the
CLI, needs a network path to that codec ([14 §5](14-hosting-and-deployment.md#5-saas-split-plane)).

**Identity providers.** Any OpenID Connect provider that supports the device authorization grant (used by
`lmk login`) works; Microsoft Entra ID and Okta are supported targets. Roles come from group claims mapped in
`access.roles`. Entra ID sends group object IDs rather than names, so the mapping accepts IDs as well as names;
Okta needs a groups claim added to the application's tokens. For development and CI, a Keycloak container stands
in for the client's IdP.

**Machine access.** CI pipelines use scoped service tokens (`read`, `run`). Service tokens can never hold
`answer`, `provide` or `approve` scopes; those actions always belong to a named person.

## 6. Audit

Every mutation, from either client, is appended to `.lmk/ledger.jsonl` as a `human.*` event carrying the
actor (IdP subject and email), the role used, the channel (`console`, `cli`, `file-import`, `api`), the
target ids and the comment. Gate decisions are also committed to `approvals/` in the workspace repo, so git
remains the source of truth for who approved what.

## 7. Distribution

The CLI ships with the kit release ([14 §10](14-hosting-and-deployment.md#10-packaging)) as a signed Python
package (installable with `pipx`) and as standalone binaries for Windows, macOS and Linux, so SMEs and
approvers do not need a Python toolchain. Clients mirror it into their internal package repository like the
rest of the kit. On `lmk login` the CLI checks the Control API version and refuses to run mutating commands
across an incompatible version.

The console stays the default for non-technical SMEs. The CLI is an equal alternative, not a requirement.
