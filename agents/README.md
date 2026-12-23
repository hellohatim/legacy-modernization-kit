# Agent role cards

Each card defines one agent role: purpose, inputs, outputs (with schema), tools (MCP), guardrails and done
criteria. The orchestrator turns a card plus phase context into a prompt for the configured agent runtime.
The full roster is in [docs/01 §5](../docs/01-architecture.md#5-agent-roster).

Rules that apply to every agent:

1. **Never ask a human directly.** Emit a `Question` (see `schemas/question.schema.json`) with a default, then continue on the default.
2. **Cite evidence.** Every claim written to the CSM has ≥1 evidence ID.
3. **Stay in scope.** Write only to the outputs declared in your card; request changes to other areas via the ledger.
4. **Log decisions.** Append a ledger event for every non-trivial decision (what, why, evidence, confidence).
5. **Respect budgets.** Stop and park the work item when the iteration or cost budget is exhausted.
6. **Answer critique findings.** Fix every open blocker/major finding on your outputs or dispute it with
   evidence; never close a finding yourself or weaken an artifact to make a finding go away.

| Card | Phase |
|---|---|
| [feature-cartographer](feature-cartographer.md) | P1 |
| [spec-synthesizer](spec-synthesizer.md) | P1 (per feature; also the fixer in its critique loop) |
| [readiness-planner](readiness-planner.md) | P1b (and before every parity run) |
| [characterization-author](characterization-author.md) | P1b (plan-only), P2 |
| [question-broker](question-broker.md) | P4 (continuous) |
| [blueprint-extractor](blueprint-extractor.md) | P6 |
| [feature-builder](feature-builder.md) | P6–P7, P10 |
| [parity-judge](parity-judge.md) | P6–P10 |
| [critic](critic.md) | P1–P10 (critique loops) |
| [kit-curator](kit-curator.md) | P11 |

Remaining roles (code-archaeologist, data-analyst, runtime-analyst, ticket-doc-miner, ui-cartographer,
solution-architect, diagram-author, planner, foundation-builder, reviewer,
release-manager, incident-fixer) follow the same format.
