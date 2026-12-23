# 16 · Local mode: run the kit on your machine

Local mode is the first runnable slice of the kit: a Python CLI (`lmk`) that drives headless agent CLIs
(GitHub Copilot CLI, OpenAI Codex CLI, Claude Code) through the **intake → discovery → question-pack** phases,
with a critique loop on each. No servers, no database: state is files + a git repository on your disk.
It implements the "local" column of [docs/14](14-hosting-and-deployment.md) and the CLI adapters of
[docs/15](15-agent-runtimes-and-progress.md).

| Phase | What happens | Model calls |
|---|---|---|
| **P0 Intake** | Pinned (commit-hash) snapshot of the app, filtered and redacted; estate sizing report | none |
| **P1 Discovery** | Deterministic harvest (entry points, guards, entities, import graph) → feature inventory *(critique)* → one as-is spec per feature *(critique)* → entity files, app model, `reports/as-is-spec.md` | cartographer, spec-synthesizer, critic |
| **P4 Question pack** | Candidates (ambiguities, low-confidence rules, escalated findings) → question broker *(critique)* → deterministic triage → SME pack with defaults | question-broker, critic |

Not in this slice yet (see the [roadmap](11-roadmap.md)): P1b readiness, P2 characterization, P3 design, P5+ build/parity, UI crawl,
runtime/trace inputs, ticket/doc mining. The harvest targets **TypeScript + Next.js (App Router) + Prisma** today; other stacks need
their own harvester (the LLM stages are stack-agnostic).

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

## 5. Operating it

| Command | Purpose |
|---|---|
| `lmk run [--until P1] [--only P4] [--detach]` | Run/resume. Finished units are skipped; failed or interrupted ones retry. |
| `lmk status [-v]` | Phases, units (critique result, rounds, confidence), agents in flight with their last tool call, items needing you. |
| `lmk watch [--all] [-v]` | Live ledger stream (`-v` includes every tool call). `Ctrl+C` leaves a background run untouched. |
| `lmk logs [RUN-0007]` | Transcript tail, command line and stderr of an agent run (full prompt: `.lmk/runs/RUN-0007/prompt.md`). |
| `lmk stop [--now]` | Graceful stop after in-flight agents finish, or kill the tree and reset running units to pending. |
| `lmk retry P1 [--unit FEAT-x] [--fresh]` | Redo a phase/unit (`--fresh` also discards its critique history). |
| `lmk questions` / `lmk answer …` | List questions; record answers (re-derives affected features). |
| `lmk doctor [--smoke]` | Preflight. |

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
