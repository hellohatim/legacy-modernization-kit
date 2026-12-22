# 09 — Human Artifacts

All artifacts are **generated from the evidence graph and CSM**, stored as code (Mermaid, C4-PlantUML /
Structurizr DSL, Markdown), rendered into a docs site (`docs-site/`, MkDocs Material or Docusaurus), and
regenerated whenever their inputs change. Each diagram element links back to its evidence and spec IDs.

## 1. Artifact catalog

| Artifact | Legacy (as-is) | Target (to-be) | Generated from |
|---|---|---|---|
| **Application overview** (purpose, users, capabilities, key numbers, risks) | ✔ | ✔ | app.yaml, capability map, runtime stats |
| **Capability map** | ✔ | ✔ | Feature clustering |
| **Feature inventory** (usage, complexity, risk, wave, status, parity) | ✔ | ✔ | CSM + parity reports |
| **System context diagram** (C4 L1) | ✔ | ✔ | Integrations, actors |
| **Container diagram** (C4 L2) | ✔ | ✔ | Repos/modules, deployables, data stores |
| **Component diagrams** (C4 L3) per capability | ✔ | ✔ | Call graph clusters / target modules |
| **Legacy → target mapping diagram** | — | ✔ | design/mapping |
| **Integration diagram + catalog** (protocol, direction, volume, owner, SLA) | ✔ | ✔ | Integration nodes + traffic |
| **Sequence diagrams** for top-N journeys and every integration flow | ✔ | ✔ | Traces + call graph (legacy), design (target) |
| **Data model**: conceptual, logical ERD, physical | ✔ | ✔ | Schema + entity inference |
| **Data mapping** (legacy table/column → target entity/field) | — | ✔ | design/mapping |
| **Data lineage / flow** (sources → transforms → sinks, incl. batch) | ✔ | ✔ | Batch catalog, integrations, writes |
| **Entity state machines** | ✔ | ✔ | Status columns + transitions |
| **RBAC model**: role hierarchy, Role × Permission × Feature matrix, data-level rules | ✔ | ✔ | RBAC extraction |
| **Screen flow / navigation map** | ✔ | ✔ | UI crawl, target routes |
| **Batch & schedule calendar** | ✔ | ✔ | Batch catalog |
| **Deployment diagram** (environments, nodes, network zones) | ✔ | ✔ | Infra config, APM topology / IaC |
| **Business rules catalog** (with confidence + evidence) | ✔ | ✔ | CSM rules |
| **NFR baseline vs target** | ✔ | ✔ | APM |
| **Security view** (authN flow, trust boundaries, PII locations) | ✔ | ✔ | Auth extraction, data classification |
| **Migration roadmap** (waves, cutover plan) | — | ✔ | Plan |
| **Traceability matrix** (evidence → rule → feature → scenario → code) | — | ✔ | Graph |
| **Parity dashboard** | — | ✔ | Parity reports |
| **ADR log, assumptions log, risk register, decision log (answered Qs)** | — | ✔ | ADRs, broker |
| **Glossary** | ✔ | ✔ | Glossary extraction |

## 2. Generation rules

- **Layout-agnostic sources:** diagrams are emitted as text; the generator chooses Mermaid for simple flows
  and C4-PlantUML/Structurizr for architecture views (renders consistently, supports large models).
- **Size control:** diagrams larger than ~30 nodes are automatically split by capability, with an index view.
- **Confidence styling:** low-confidence elements are rendered dashed and listed under "needs confirmation".
- **Diffable:** as-is and to-be views share element IDs so the docs site can show side-by-side and diff views.
- **Review-friendly:** the overview and RBAC/data model pages are included as attachments in the question
  pack, so SMEs validate the big picture in the same single session.

## 3. Example (generated RBAC matrix excerpt)

| Feature \ Role | Clerk | Underwriter | Branch Manager | Auditor |
|---|---|---|---|---|
| FEAT-010 Create application | C R U | R | R | R |
| FEAT-012 Approve application | — | X (≤ limit) | X | R |
| FEAT-019 Override credit decision | — | — | X | R |
| Data rule | own branch | own branch | own branch | all |

`C/R/U/D` = create/read/update/delete, `X` = execute, conditions shown inline with links to BR-* rules.
