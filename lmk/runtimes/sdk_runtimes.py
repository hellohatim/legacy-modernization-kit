"""In-process SDK adapters: Claude Agent SDK and GitHub Copilot SDK.

CLI adapters (`claude`, `copilot`) stay registered. These providers drive the vendor SDK in the worker
process so the orchestrator can stream messages without spawning an interactive TTY.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
from typing import Any

from ..util import truncate
from .base import Adapter, Emit, RunRequest, RunResult, instruction_for


def _installed(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


class ClaudeAgentSdkAdapter(Adapter):
    name = "claude-agent-sdk"
    capabilities = {"execution": "local", "streaming": True, "mcp": True, "custom_agents": True,
                    "can_reach_internal_network": True, "native_background": False}

    def available(self) -> tuple[bool, str]:
        if not _installed("claude_agent_sdk"):
            return False, "install claude-agent-sdk (`pip install claude-agent-sdk`)"
        return True, "claude-agent-sdk"

    def run(self, req: RunRequest, emit: Emit) -> RunResult:
        if not _installed("claude_agent_sdk"):
            return RunResult(status="error", error="claude-agent-sdk is not installed")
        started = time.monotonic()
        try:
            return asyncio.run(self._run(req, emit, started))
        except RuntimeError as exc:
            if "asyncio.run" in str(exc) or "running event loop" in str(exc):
                loop = asyncio.new_event_loop()
                try:
                    return loop.run_until_complete(self._run(req, emit, started))
                finally:
                    loop.close()
            return RunResult(status="error", error=truncate(str(exc), 300),
                             duration_ms=int((time.monotonic() - started) * 1000))
        except Exception as exc:
            return RunResult(status="error", error=truncate(str(exc), 300),
                             duration_ms=int((time.monotonic() - started) * 1000))

    async def _run(self, req: RunRequest, emit: Emit, started: float) -> RunResult:
        from claude_agent_sdk import ClaudeAgentOptions, query

        prompt = instruction_for(req, req.cwd)
        extra = req.prompt_path.read_text(encoding="utf-8")
        kw = dict(cwd=str(req.cwd), permission_mode="acceptEdits",
                  allowed_tools=["Read", "Write", "Edit", "Glob", "Grep", "Bash"])
        if req.model:
            kw["model"] = req.model
        options = ClaudeAgentOptions(**kw)
        req.run_dir.mkdir(parents=True, exist_ok=True)
        (req.run_dir / "command.txt").write_text("claude-agent-sdk query()", encoding="utf-8")
        last = ""
        usage: dict[str, Any] = {}
        cost = None
        error = ""

        async def consume():
            nonlocal last, usage, cost, error
            async for message in query(prompt=prompt + "\n\n" + extra, options=options):
                kind = type(message).__name__
                text = getattr(message, "result", None) or getattr(message, "text", None) or ""
                if text:
                    last = str(text)
                    emit("run.message", summary=truncate(last, 200))
                elif kind:
                    emit("run.status", status=kind)
                if getattr(message, "is_error", False):
                    error = str(getattr(message, "result", None) or "claude agent sdk error")
                u = getattr(message, "usage", None)
                if isinstance(u, dict):
                    usage = u
                if getattr(message, "total_cost_usd", None) is not None:
                    cost = message.total_cost_usd

        try:
            await asyncio.wait_for(consume(), timeout=req.timeout_s)
        except asyncio.TimeoutError:
            return RunResult(status="timeout", error=f"timed out after {req.timeout_s}s",
                             duration_ms=int((time.monotonic() - started) * 1000), raw_status="timeout")
        duration_ms = int((time.monotonic() - started) * 1000)
        if error:
            return RunResult(status="error", error=truncate(error, 300), final_text=last, usage=usage,
                             cost_usd=cost, duration_ms=duration_ms, raw_status="error")
        return RunResult(status="finished", exit_code=0, final_text=last, usage=usage, cost_usd=cost,
                         duration_ms=duration_ms, raw_status="finished")


class CopilotSdkAdapter(Adapter):
    name = "copilot-sdk"
    capabilities = {"execution": "local", "streaming": True, "mcp": True, "custom_agents": True,
                    "private_model_endpoint": "byok", "can_reach_internal_network": True, "native_background": False}

    def available(self) -> tuple[bool, str]:
        if sys.version_info < (3, 11):
            return False, "copilot-sdk needs Python 3.11+"
        if not _installed("copilot"):
            return False, "install microsoft-copilot-sdk (`pip install microsoft-copilot-sdk`)"
        return True, "microsoft-copilot-sdk"

    def run(self, req: RunRequest, emit: Emit) -> RunResult:
        ok, detail = self.available()
        if not ok:
            return RunResult(status="error", error=detail)
        started = time.monotonic()
        try:
            return asyncio.run(self._run(req, emit, started))
        except Exception as exc:
            return RunResult(status="error", error=truncate(str(exc), 300),
                             duration_ms=int((time.monotonic() - started) * 1000))

    async def _run(self, req: RunRequest, emit: Emit, started: float) -> RunResult:
        from copilot import CopilotClient
        try:
            from copilot.session import PermissionHandler
            permissions = {"on_request": PermissionHandler.approve_all}
        except Exception:
            permissions = None

        prompt = instruction_for(req, req.cwd) + "\n\n" + req.prompt_path.read_text(encoding="utf-8")
        req.run_dir.mkdir(parents=True, exist_ok=True)
        (req.run_dir / "command.txt").write_text("copilot-sdk CopilotClient", encoding="utf-8")
        last = ""

        async def consume():
            nonlocal last
            async with CopilotClient(mode="coding-agent") as client:
                kwargs: dict[str, Any] = {"working_directory": str(req.cwd)}
                if req.model:
                    kwargs["model"] = req.model
                if permissions:
                    kwargs["permissions"] = permissions
                async with await client.create_session(**kwargs) as session:
                    def on_event(event):
                        data = getattr(event, "data", None)
                        content = getattr(data, "content", None) if data is not None else None
                        if content:
                            emit("run.message", summary=truncate(str(content), 200))
                    session.on(on_event)
                    response = await session.send_and_wait(prompt)
                    data = getattr(response, "data", None)
                    last = str(getattr(data, "content", None) or last or "")
                    if last:
                        emit("run.message", summary=truncate(last, 200))

        try:
            await asyncio.wait_for(consume(), timeout=req.timeout_s)
        except asyncio.TimeoutError:
            return RunResult(status="timeout", error=f"timed out after {req.timeout_s}s",
                             duration_ms=int((time.monotonic() - started) * 1000), raw_status="timeout")
        return RunResult(status="finished", exit_code=0, final_text=last,
                         duration_ms=int((time.monotonic() - started) * 1000), raw_status="finished")
