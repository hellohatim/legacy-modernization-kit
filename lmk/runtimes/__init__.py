"""Runtime registry. `manual` writes the prompt and waits for a person (or any tool) to produce the outputs."""
from __future__ import annotations

from .base import Adapter, Emit, RunRequest, RunResult
from .cli_runtimes import ClaudeAdapter, CodexAdapter, CopilotAdapter
from .sdk_runtimes import ClaudeAgentSdkAdapter, CopilotSdkAdapter


class ManualAdapter(Adapter):
    """No model call: the prompt file is the deliverable. Run it with any tool, then `lmk run` again."""

    name = "manual"
    capabilities = {"execution": "local", "streaming": False}

    def available(self) -> tuple[bool, str]:
        return True, "writes prompts to .lmk/runs/<id>/prompt.md and waits"

    def run(self, req: RunRequest, emit: Emit) -> RunResult:
        return RunResult(status="waiting_manual", raw_status="waiting_manual")


def default_registry() -> dict[str, Adapter]:
    return {a.name: a for a in (CopilotAdapter(), CodexAdapter(), ClaudeAdapter(), ManualAdapter(),
                                ClaudeAgentSdkAdapter(), CopilotSdkAdapter())}


__all__ = ["Adapter", "Emit", "RunRequest", "RunResult", "default_registry",
           "CopilotAdapter", "CodexAdapter", "ClaudeAdapter", "ManualAdapter",
           "ClaudeAgentSdkAdapter", "CopilotSdkAdapter"]
