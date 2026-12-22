# 03 — Discovery & Evidence Graph

Discovery turns heterogeneous sources into a single, queryable **evidence graph**, then derives features,
rules, data model, RBAC and NFRs from it — with a confidence score based on how many independent sources agree.

## 1. Sources and what each contributes

| Source | Harvested via | Contributes |
|---|---|---|
| **Source code** (multi-repo) | tree-sitter / SCIP indexes, tech-pack parsers (e.g. Struts config, web.xml, JCL, copybooks, WebForms markup), build files | Entry points, call graph, validations, business rules, data access (SQL/ORM), integrations, auth checks, config flags, dead code |
| **Database** | Schema introspection, stored procs/triggers/views, statistics, PII-masked sampling | Physical model, constraints, implicit enums, state machines (status columns), derived rules (e.g. "amount is never negative"), volumes |
| **Runtime traffic** | Reverse proxy / HAR capture / service mesh mirroring, DB query logs | Real request/response pairs, actual usage frequency, journeys, payload shapes |
| **Observability** | OTel traces, APM (Datadog, Dynatrace, AppDynamics), logs (Splunk, ELK) | Execution paths actually taken, p50/p95 latency, throughput, peak windows, error rates, batch schedules, integration dependencies |
| **Ticketing** | Jira / ServiceNow / GitHub Issues / Azure Boards | Known defects, edge cases, business vocabulary, change history of rules, components → feature hints, "won't fix" legacy quirks |
| **Docs** | Confluence, SharePoint, wikis, PDFs, runbooks | Intent, glossary, roles, SLAs, operational procedures |
| **Live UI** | Playwright crawler (authenticated per role) | Screen inventory, navigation map, fields, client-side validations, role-based visibility |
| **SCM history** | git log / blame / PRs | Hotspots, recently changed rules, ownership (who to ask), co-change coupling |

## 2. Evidence graph schema (core)

**Nodes**

| Node | Examples of properties |
|---|---|
| `Repo`, `Module`, `File`, `Symbol` | language, path, LOC, last-changed, churn |
| `EntryPoint` | kind (`ui_route`, `http_endpoint`, `soap_op`, `batch_job`, `mq_consumer`, `cron`, `db_trigger`, `cli`), path/name, observed_calls_90d |
| `Screen`, `Field`, `Action` | role visibility, validations |
| `Table`, `Column`, `StoredProc`, `View` | types, constraints, row counts, classification (PII, …) |
| `Entity` (logical) | name, attributes, lifecycle states |
| `Rule` | kind (`validation`, `calculation`, `authorization`, `state_transition`, `derivation`, `constraint`), expression |
| `Role`, `Permission` | |
| `Integration` | direction, protocol, counterparty, volume |
| `Journey` | ordered entry points observed in traces / sessions |
| `Ticket`, `Doc` | type, status, component, text |
| `Evidence` | source, locator (file:line, trace id, ticket key), excerpt hash, harvested_at |

**Edges** (selection): `CALLS`, `READS`, `WRITES`, `GUARDS` (auth check → entry point), `VALIDATES`,
`TRANSITIONS`, `INVOKES_INTEGRATION`, `RENDERS` (entry point → screen), `OBSERVED_IN` (entry point → journey),
`MENTIONS` (ticket/doc → any node), `SUPPORTS` (evidence → claim), `CONTRADICTS` (evidence → claim).

## 3. Triangulation and confidence

Every derived claim (rule, entity attribute, permission, feature boundary, NFR) gets a confidence score:

```text
confidence = 1 − Π (1 − w_s · q_e)        over supporting evidence e from source s
             then × penalty for each CONTRADICTS edge
```

- `w_s` = source weight (default: code 0.6, runtime/trace 0.7, data 0.6, ticket 0.4, docs 0.3, UI 0.5).
  Runtime is weighted highest because it shows what *actually happens*.
- `q_e` = extraction quality (parser-derived = 1.0, LLM-inferred = 0.6–0.9 depending on self-check result).
- A claim backed by **two independent source types** is "corroborated"; claims below the configured
  threshold (default 0.7) automatically become questions for the Question Broker — *unless* an
  auto-resolution probe can settle them (see [05](05-question-broker.md)).

Contradictions are first-class findings: "docs say approval limit is 10k, code says 5k, data shows max
approved = 4,999.99" usually reveals a real business question.

## 4. Feature discovery algorithm

1. **Enumerate entry points** from code, UI crawl and runtime (union; mark those only seen in one source).
2. **Slice** each entry point forward through the call graph to the data it reads/writes and the
   integrations it calls (bounded depth, tech-pack-aware for frameworks with indirection such as DI,
   reflection, XML configs, JCL steps).
3. **Build a similarity matrix** between entry points from:
   shared entities written, shared screens/navigation, co-occurrence in observed journeys,
   ticket component labels, package/module proximity, co-change history, vocabulary similarity.
4. **Cluster** (community detection, e.g. Leiden) → candidate **features**; cluster again at a coarser
   level → **capabilities** (business-domain groupings).
5. **Name and describe** each cluster with an LLM using the glossary, screen titles and ticket language;
   produce the capability map.
6. **Score** each feature: usage (runtime calls), complexity (rules, entities, integrations), risk (defect
   density from tickets, churn), and **retirement candidacy** (no runtime calls in N days + no recent tickets).
7. **Emit** `model/features/FEAT-*.yaml` with entry points, entities, rules, roles, integrations, journeys,
   and evidence links.

Retirement candidates are a significant cost lever: they go into the question pack as
"Retire / Keep / Keep-but-defer" with usage evidence attached, defaulting to *Keep-but-defer*.

## 5. Specialised extractions

| Extraction | Method |
|---|---|
| **Business rules** | Tech-pack patterns (validators, if-chains on domain fields, stored procs, triggers, COBOL `EVALUATE`), then LLM normalisation into declarative form (`WHEN … THEN …`); verified against data (does any row violate it?) and traffic (do observed rejections match?). |
| **Data model** | Physical schema → logical entities (merge lookup tables into enums, detect polymorphic tables, soft deletes, audit columns, implicit FKs from join patterns in SQL/logs) → lifecycle state machines from status columns + transitions found in code. |
| **RBAC** | Auth checks in code (annotations, role checks, menu configs, DB permission tables) × UI crawl per role (what each role can see/do) × runtime (which principals call which endpoints) → Role × Permission × Feature matrix, including data-level rules (row-level filters such as "branch = user.branch"). |
| **Integrations** | Outbound calls in code + network/trace dependencies + config endpoints → integration catalog with protocol, payload samples, volume, error rates, and owner. |
| **NFR baselines** | From APM/logs: latency percentiles per entry point, throughput, peak windows, batch durations, availability. These become target NFRs and performance parity budgets. |
| **Batch & scheduling** | JCL / cron / Quartz / SQL Agent / Control-M definitions + observed schedule → job catalog with inputs/outputs and dependencies. |
| **Glossary** | Terms from UI labels, tickets, docs, identifiers → canonical vocabulary used in all specs and target code naming. |

## 6. Discovery outputs

- `evidence/graph/` export + `evidence/reports/coverage.md` (entry point coverage, corroboration rates)
- `model/app.yaml` — actors, roles, glossary, NFRs, integrations
- `model/entities/*.yaml`, `model/features/*.yaml` — as-is canonical spec
- Capability map, feature inventory with scores, retirement candidates
- Seed questions for the Question Broker
