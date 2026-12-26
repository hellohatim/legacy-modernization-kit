# 16 · Local mode: run the kit on your machine

Local mode is the first runnable slice of the kit: a Python CLI (`lmk`) that drives headless agent CLIs
(GitHub Copilot CLI, OpenAI Codex CLI, Claude Code) through **intake → discovery → question pack**, and - when a
`modernization:` section is configured - on through **readiness → characterization → design → plan → build → parity →
release readiness → retrospective** for a slice of the app (§7). No servers: state is files + a git repository on your disk;
the only container is a throwaway PostgreSQL holding synthetic test data.
It implements the "local" column of [docs/14](14-hosting-and-deployment.md) and the CLI adapters of
[docs/15](15-agent-runtimes-and-progress.md).

| Phase | What happens | Model calls |
|---|---|---|
| **P0 Intake** | Pinned (commit-hash) snapshot of the app, filtered and redacted; estate sizing report | none |
| **P1 Discovery** | Deterministic harvest (entry points, guards, entities, import graph) → feature inventory *(critique)* → one as-is spec per feature *(critique)* → entity files, app model, `reports/as-is-spec.md` | cartographer, spec-synthesizer, critic |
| **P4 Question pack** | Candidates (ambiguities, low-confidence rules, escalated findings) → question broker *(critique)* → deterministic triage → SME pack with defaults | question-broker, critic |

| **P1b–P11** | Modernization of a configured slice to a configured target stack - see §7 | fixture-author, characterization-author, solution-architect, foundation/feature-builder, critic |

Java Struts and legacy Angular harvest, the Datadog connector, CSM seed, and the React/NestJS scaffold
are available; see [docs/18](18-e2e-java-angular.md). Still later (see the [roadmap](11-roadmap.md)): UI crawl,
ticket/doc mining, UI (page) parity, mutating scenarios, shadow traffic and real deployments (P9 produces a readiness report only). P10 records each `incidents/INC-*.yaml` as a
regression scenario and marks the linked feature stale. The harvest targets **TypeScript + Next.js (App Router) + Prisma** today;
other stacks need their own harvester (the LLM stages are stack-agnostic).

## 1. Quick start

```powershell
pip install -e .                       # from the kit repo; gives `lmk` (or use `python -m lmk`)
lmk init C:\path\to\your\app           # creates ~/lmk-workspaces/<name> (outside the app) with config + git repo
cd ~/lmk-workspaces/<name>
lmk doctor --smoke                     # verifies git, both runtimes, and one trivial agent task on each
lmk run --until P1 --detach            # background run; or `lmk run` to go through P4
lmk watch                              # live event stream  (lmk status = snapshot, lmk logs = agent transcript)
```

Open `reports/as-is-spec.md` when P1 finishes; `questions/packs/pack-001.md` after P4. Answer with
`lmk answer Q-3 --option B --comment "…"` (or fill `questions/packs/answers.yaml` and `lmk answer --file …`); answered questions mark
the affected features **stale** and `lmk run` re-derives only those, citing the answer (`Q-3`) as SME evidence.

If `lmk` is not found after `pip install -e .`, add the user Scripts directory to `PATH`
(`python -c "import sysconfig;print(sysconfig.get_path('scripts','nt_user'))"`) or use `python -m lmk`.

## 2. Safety model

- **Your app is never written.** The workspace must live outside it; agents only see a snapshot copied into `evidence/raw/source/<repo>/`.
- **Secrets stay out.** `.env*` (except `.env.example`-style files), key/cert files, lockfiles, binaries, build output and files > 400 KB are
  excluded; remaining text is scanned and secret-looking values (private keys, cloud/API keys, DB URL credentials, `*_SECRET=`/`*_TOKEN=` lines)
  are replaced with `[REDACTED:…]`. Counts are in `evidence/reports/source-manifest-<repo>.json`.
- **Committed code only by default** (`discovery.snapshot: head`) so results are tied to one commit; uncommitted work is listed in the
  manifest and the sizing report. Use `working-tree` to include it.
- **What leaves your machine:** the snapshot's text, sent to whichever providers you configured (Copilot, Codex, Claude). If your policy does
  not allow that, set both runtimes to `manual` (prompts are written to files; you run them wherever you may) or change `llm_data_policy`.
- **Agents are fenced:** Copilot runs with shell denied (read/search/write only); Codex runs in a workspace-write sandbox with approvals off;
  Claude Code with an explicit tool allow-list. The engine additionally reverts writes to the source snapshot/config and removes stray files.
  Text inside source files is treated as data in every prompt.

## 3. How the critique loops work here

Each critiqued unit (the feature inventory, every feature spec, the question draft) runs the loop of [docs/13](13-critique-loops.md):

1. **Deterministic checks first** (cheap, never raised again by the critic): evidence ids resolve against the snapshot with a ≤ 80-line range (D1),
   every entry point belongs to exactly one feature and coverage ≥ 95 % (D4), every entry point is represented in its feature's spec (D10),
   question schema and always-ask coverage (Q1, Q6). While a blocking deterministic finding is open the critic is not called.
2. **Critic** (a *different* runtime than the producer, default Codex vs Copilot) re-reads the cited code and judges the remaining criteria
   (D2, D3, D6, D9, D11, Q2–Q5). It writes findings with evidence; later rounds rule on fixes and disputes.
3. **Fixer** = the producing agent edits its file in place and writes fix notes (`fixed` or `disputed` with evidence). If the fixer cannot
   produce a valid file, the previous version is restored.
4. Stop rules: no open blocker/major → **passed**; `critique.max_rounds` (default 3) or a round that closes nothing → **escalated**
   (findings stay visible in the report, and become candidate questions in P4). Findings are in `critique/<phase>/<unit>/findings.yaml`.

Confidence is **computed**, not self-reported: `1 − Π(1 − weight·quality)` over the *distinct source types* a rule cites
(code, test, schema, doc, SME answer). The agent's own number is kept as `confidence_stated`. Rubric D7 is therefore satisfied by construction.

## 4. Workspace layout

```
kit.config.yaml            engagement config (runtimes, repo path, thresholds)
evidence/raw/source/<id>/  read-only redacted snapshot            evidence/graph/<id>/   harvest outputs (+ graph.sqlite)
evidence/reports/          sizing, manifests, entry-point digest  evidence/packs/        per-feature evidence packs
model/                     feature-inventory.yaml, features/FEAT-*.yaml, entities/*.yaml, app.yaml
reports/as-is-spec.md      human-readable specification           questions/             candidates, questions.yaml, packs/
critique/<phase>/<unit>/   findings, critic reviews, fix notes    .lmk/                  state.json, ledger.jsonl, runs/RUN-*/ (prompt, transcript)
```

The workspace is a git repository; each finished unit is a commit, so `git log` is the audit trail and `git diff` shows what a critique round changed.

Local mode needs no server or database for its own state: progress is in `.lmk/state/state.json` and events in `.lmk/ledger.jsonl`
(`deployment.workflow_backend: git-local`). Self-hosted engagements keep the same state in Postgres instead
([14 §11](14-hosting-and-deployment.md#11-orchestrator-state-and-tasks)); `lmk migrate` moves a local engagement there.
The PostgreSQL container started in P1b is unrelated: it holds synthetic test data for the legacy and target apps.

## 5. Operating it

| Command | Purpose |
|---|---|
| `lmk run [--until P1] [--only P4] [--detach]` | Run/resume. Finished units are skipped; failed or interrupted ones retry. |
| `lmk status [-v]` | Phases, units (critique result, rounds, confidence), agents in flight with their last tool call, items needing you. |
| `lmk watch [--all] [-v]` | Live ledger stream (`-v` includes every tool call). `Ctrl+C` leaves a background run untouched. |
| `lmk logs [RUN-0007]` | Transcript tail, command line and stderr of an agent run (full prompt: `.lmk/runs/RUN-0007/prompt.md`). |
| `lmk stop [--now]` | Graceful stop after in-flight agents finish, or kill the tree and reset running units to pending. |
| `lmk retry P1 [--unit FEAT-x]` | Start a phase/unit over (its critique history is discarded; git keeps the old one). |
| `lmk reopen P7 [--unit people]` | Resume finished units (default: the escalated ones) keeping their work and findings - e.g. after a kit upgrade. |
| `lmk questions` / `lmk answer …` | List questions; record answers (re-derives affected features). |
| `lmk doctor [--smoke]` | Preflight. |
| `lmk env status\|up [--target]\|down` | Local test environment (database container, legacy and target servers) - §7. |
| `lmk e2e prod-setup` / `lmk e2e run people [--system target]` | Production test building; replay a group's end-to-end flows - §7. |

Runtimes (`agent_runtime.provider` / `critic_provider` in `kit.config.yaml`): `copilot`, `codex`, `claude`, `manual`.
Copilot and Codex adapters were verified against the installed CLIs (Copilot CLI 1.0.x, Codex CLI 0.179); the Claude Code adapter follows
`claude --help` but has not run against a logged-in session. `manual` writes prompts and pauses (`waiting`), accepting the output files on the next `lmk run`.
Budgets: `agent_runtime.max_agent_runs` (default 400), `timeout_s` per run, `retries` per run (validation failures are retried with the errors fed back).

## 6. Known limits

- Harvest is Next.js/Prisma-specific and heuristic: guard detection follows direct calls, same-file helpers and layouts; guards applied through
  other indirection (HOFs defined elsewhere, middleware matchers) appear as "session lookup" signals for the agents to resolve, and
  `reports/as-is-spec.md` lists entry points without a recognised guard so you can check them.
- Discovery uses code, schema and tests only. No UI crawl, runtime traces, tickets or docs yet, so rubric items D5/D8 are not evaluated and
  usage/retirement scoring is absent.
- The critic is an LLM: it raises the quality bar but is not proof. Review escalated findings and low-confidence rules, and spot-check
  the evidence of rules you care about (`path:lines` in every table row).
- Detached runs survive closing the terminal but not a reboot; `lmk run` resumes from the last finished unit.

## 7. Modernizing a slice (P1b–P11)

Add `modernization:` and `environment:` to `kit.config.yaml` (see `kit.config.example.yaml`): which entry points are in scope (route
prefixes, grouped into units), the target stack and its build/run contract, and how to build and run the legacy app locally.

| Phase | What happens | Checked mechanically | Judged by the critic |
|---|---|---|---|
| **P1b Readiness** | Throwaway PostgreSQL container (tmpfs, own port); legacy app built from the **pinned commit** into `env/legacy/` (secret files left out; executed locally only, never sent to a model); the *fixture author* writes a synthetic dataset and test tokens | SQL loads on the migrated schema; every token gets its expected status from the running legacy app | - |
| **P2 Characterization** | Per endpoint group the *characterization author* writes golden scenarios (`parity/scenarios/`); the kit replays them 3× against legacy and stores the oracle (`parity/oracle/`) | C1 endpoint coverage (success + failure per endpoint), C2 no business field masked, C7 expected status / no server errors / deterministic | C3 business outcomes, C4 negative paths, C5 normalizers |
| **P2e End-to-end flows** | Per group the *e2e author* writes browser journeys (`parity/flows/<group>.yaml`) that open its pages and trigger its server actions as a user would; the kit runs them 2× on the local legacy copy and, for eligible owner flows, once on production inside a test building | E1 every page/action covered or `not_testable` with a reason, E4 flows pass on legacy, E5 production guard never triggered | E2 business outcomes asserted, E3 validation errors and role differences, E6 `not_testable` only where a browser genuinely can't |
| **P3 Design** | *Solution architect* writes `design/architecture.md`, `design/mapping.yaml`, ADRs | A1 every endpoint/entity/concern mapped, A7 ADR sections | A2 security, A3 consistency, A5 shared-schema strategy |
| **P5 Plan** | Work units: pilot group (foundation) first, then one unit per group | every in-scope endpoint in exactly one unit | - |
| **P6 Foundation + pilot** | *Foundation builder* creates the target project (it may run only the configured `agent_commands`, e.g. `cargo`) | F5: builds, starts, every pilot scenario identical to legacy | F1 cross-cutting completeness |
| **P7 Build** | *Feature builder* per remaining group; each unit also re-runs earlier groups (regression) | B1 build, B2 parity files untouched, B7 every scenario identical | B3 matches spec/RBAC/data, B4 follows design |
| **P8 Parity** | Legacy and target replayed at the same moment; oracle-mutation check proves the comparator catches money/status/permission changes | - | - |
| **P9 Release readiness** | Go/no-go report: build, tests, parity, open findings, SME questions still on defaults; an open blocker against the target code means NO-GO | - | - |
| **P11 Retrospective** | Kit metrics from the ledger: runs/rejections per phase, findings per criterion, improvement candidates | - | - |

Build loops use the same critique engine: compiler errors and scenario differences are deterministic findings fed to the builder
(`critique.overrides.P7-build.max_rounds`, default 3; 6 recommended); the critic only reviews code once it builds and matches legacy.
When a P7 unit ends with an open B3 finding (the reviewer saw a difference from legacy that no scenario exercises), the
*characterization author* appends scenarios reproducing it, the kit records them against legacy (dropping any legacy does not answer
deterministically as expected), seals them, and the build loop runs again - so the gap becomes a non-disputable parity failure.
This happens once per unit automatically; `lmk reopen` allows one more round.
Builders get a shell restricted to `agent_commands`: Copilot refuses other commands that change anything, but auto-approves ones it
classifies as read-only, so the kit also denies network and publishing tools (`curl`, `Invoke-WebRequest`, `ssh`, `git push`, `gh`, `cargo publish`, ...).
Scenarios are read-only GET requests against one shared dataset (mutating scenarios need per-scenario database resets - not yet supported).

**Full applications: two layers of evidence.** Exact golden scenarios cover the read APIs selected by
`modernization.scenarios.include_routes`; pages and server actions are covered by end-to-end flows. Slice groups can then name whole
features: `people: {routes: ["/api/v1/rooms"], features: [FEAT-room-and-inventory-management]}`. A flow is YAML: a `role`
(`owner`, `admin`, `tenant` from `e2e.sessions`, or `anonymous`), the entry points it `covers`, and one-key steps (`goto`, `fill`, `select`,
`check`, `click`, `upload`, `expect_url`, `expect_text`, `expect_no_text`, `expect_visible`, `expect_hidden`, `expect_field`, `save_url`).
Elements are found the way a user finds them - role and accessible name, label, text or placeholder; CSS selectors are rejected - so the
same flow runs unchanged against legacy and the rebuilt UI. `{{run}}` gives each run unique names. Flows are sealed like scenarios, run
against the target in every build check (each failure is a non-disputable B8/F6 finding with the page's accessibility tree attached), and
again in P8; P9 is NO-GO unless every flow passes on the target. The local database is restored from its seeded template before and after
each flow suite.

Local sessions are minted for the fixture users with the legacy app's dummy secret (Auth.js v5 JWE today). Production
(`e2e.production`) is optional and treated as hostile territory: the owner's session cookie is read from a file outside the workspace
(`session_file`) and never enters a prompt; `lmk e2e prod-setup` creates the test building (also done automatically on first use) and every
production flow is pinned to it. A guard aborts requests to other hosts and any `blocked` path (pages with global effects, other
buildings' data or outgoing messages), and fails the flow if the selected building changes. E-mail addresses and phone numbers are
masked in page excerpts shown to models. Without the session file, flows run on the local copy only and the reports say so.
`lmk e2e run <group> [--system legacy-local|legacy-prod|target]` replays a group's flows by hand (screenshots of failures under
`parity/results/screenshots/`).
Outputs that depend on today's date are handled by re-recording the legacy oracle whenever it was recorded on another day.

`lmk env up [--target]` starts the database, legacy and (optionally) target servers so you can try them by hand with the tokens in
`parity/fixtures/tokens.yaml`; `lmk env down` removes everything. Reports: `reports/readiness.md`, `reports/parity.md`,
`reports/release-readiness.md`, `reports/kit-retrospective.md`.

Toolchains on Windows: the GNU Rust toolchain needs `dlltool` from MinGW-w64 (e.g. `winget install BrechtSanders.WinLibs.POSIX.UCRT`); the kit
adds `~/.cargo/bin` and the WinLibs `bin` directory to `PATH` for its own processes and agents.
