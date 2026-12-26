# 18 — Running LMK on a Java Struts + legacy Angular estate

This is the end-to-end path for an industrial legacy estate whose backend is Java Struts/JSP and whose
UI is legacy Angular (AngularJS or Angular 2+). The target stack is React + NestJS.

Work from the self-hosted kit checkout. The live application folders stay read-only.

## 1. Install

```bash
pip install -e ".[server,agents]"
```

`claude-agent-sdk` needs a signed-in Claude environment. `microsoft-copilot-sdk` needs Python 3.11+ and a
Copilot subscription (or BYOK). The existing CLI adapters `claude` and `copilot` remain available if you
prefer the headless CLIs.

## 2. Create the engagement

Point `lmk init` at a folder that contains the Struts app and the Angular app (or init once and add a
second repo under `sources.repos`). Then set the runtimes and the Datadog connector:

```yaml
agent_runtime:
  provider: claude-agent-sdk      # or copilot-sdk, claude, copilot
  critic_provider: copilot-sdk    # keep the critic on a different family when you can

sources:
  repos:
    - id: loan
      path: D:/legacy/loan-estate
      tech_packs: [java-struts, angular]
  observability:
    - kind: datadog
      api_key: env://DD_API_KEY
      app_key: env://DD_APP_KEY
      site: datadoghq.com
      # offline / CI: fixture: tests/fixtures/datadog
```

```bash
lmk doctor
lmk run --until P1
```

P0 snapshots the repos and, when Datadog is configured, writes `evidence/raw/datadog/`. P1 harvests
Struts actions, `struts-config.xml` / `struts.xml`, `web.xml`, JSP screens, Angular routes, Angular HTTP
calls, and Hibernate entities, then attaches Datadog traces onto matching routes.

## 3. Inspect the graph, CSM, and target skeleton

```bash
lmk graph
lmk graph EP-loan:struts:/loans
lmk csm build
lmk specs render
lmk stack generate
lmk-api --workspace <workspace> --port 8080
```

Open `http://127.0.0.1:8080/` for the web console. The same operations are on the Control API
(`/v1/engagements/<name>/graph`, `/harvest`, `/ingest/datadog`, `/csm/build`, `/stack/generate`).

The orchestrator (`lmk-orchestrator`) still owns the run: it claims the job, executes P0–P11, and
dispatches agent units to the configured runtime. People use the CLI or the console; both call the
operations layer.

## 4. Parity harness

Write golden GET scenarios under `parity/scenarios/<group>.yaml`, record them against the running
legacy app, then replay them against the NestJS target:

```bash
lmk env up --target
lmk parity loans --legacy http://127.0.0.1:3200 --target http://127.0.0.1:3201
```

A feature is done only when the same scenarios that passed on legacy pass on the target, ignoring
fields listed in the scenario (`ignore`) and approved deviations.

## 5. Automated e2e (no live Datadog, no model quota)

The kit ships a tiny Struts+Angular fixture and a Datadog fixture. The suite runs harvest, P0–P1 with
a fake agent, CSM build, React/NestJS generation, console/API smoke, and a live HTTP parity replay:

```bash
python -W ignore -m unittest tests.test_legacy_estate -v
python -W ignore -m unittest discover -s tests
```

Use this suite after every kit change. Use the commands in §§2–4 against the real estate once doctor
reports the chosen runtime as available.
