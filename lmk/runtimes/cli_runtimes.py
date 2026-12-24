"""Concrete headless CLI adapters: GitHub Copilot CLI, OpenAI Codex CLI, Claude Code.

Copilot and Codex were verified live (see docs/16). Claude Code's flags come from `claude --help` but the
event parser has not run against a logged-in session yet; the engine never depends on parsed events for
success (it validates the files the agent wrote), so a parser miss only reduces progress detail.
"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from ..util import truncate
from .base import CliAdapter, RunRequest


def _usage_int(d: dict, *keys: str) -> int:
    for k in keys:
        v = d.get(k)
        if isinstance(v, (int, float)):
            return int(v)
    return 0


COPILOT_DENIED_COMMANDS = ("curl", "wget", "Invoke-WebRequest", "Invoke-RestMethod", "iwr", "irm", "ssh", "scp", "git push",
                           "gh", "npm publish", "cargo publish", "cargo login", "cargo owner", "cargo yank")


class CopilotAdapter(CliAdapter):
    name = "copilot"
    binary = "copilot"
    capabilities = {"execution": "local", "streaming": True, "mcp": True, "custom_agents": True,
                    "private_model_endpoint": "byok", "can_reach_internal_network": True, "native_background": False}

    def build_command(self, exe: str, req: RunRequest, instruction: str) -> list[str]:
        cmd = [exe, "-p", instruction, "--output-format", "json", "--no-ask-user", "--allow-tool=write", "--no-color"]
        if req.allow_commands:
            # Unlisted commands that change anything are refused (nobody can approve them under --no-ask-user), but Copilot
            # auto-approves commands it classifies as read-only - so network and publishing tools are denied explicitly.
            cmd += [f"--allow-tool=shell({c}:*)" for c in req.allow_commands]
            cmd += [f"--deny-tool=shell({c})" for c in COPILOT_DENIED_COMMANDS]
        else:
            cmd.append("--deny-tool=shell")
        for d in req.writable_dirs:
            cmd += ["--add-dir", str(d)]
        if req.model:
            cmd += ["--model", req.model]
        return cmd

    def parse_event(self, obj: dict) -> list[dict]:
        t = obj.get("type", "")
        data = obj.get("data") or {}
        if t == "tool.execution_start":
            name = data.get("toolName") or data.get("name") or data.get("tool") or "tool"
            args = data.get("arguments") or data.get("args") or {}
            target = ""
            if isinstance(args, dict):
                target = str(args.get("path") or args.get("filePath") or args.get("pattern") or args.get("command") or "")
            return [{"type": "run.tool_call", "tool": {"name": str(name), "status": "running"}, "summary": truncate(f"{name} {target}", 120)}]
        if t == "tool.execution_complete":
            name = data.get("toolName") or data.get("name") or "tool"
            ok = data.get("success", True)
            return [{"type": "run.tool_call", "tool": {"name": str(name), "status": "completed" if ok else "error"}}]
        if t == "assistant.message":
            content = data.get("content")
            if isinstance(content, str) and content.strip():
                return [{"type": "run.message", "summary": truncate(content, 200)}]
        if t == "session.error":
            return [{"type": "run.status", "provider_error": True,
                     "summary": truncate(f"{data.get('errorType') or 'error'}: {data.get('message') or ''}", 200)}]
        return []

    def final_usage(self, obj: dict) -> dict | None:
        if obj.get("type") != "result":
            return None
        u = obj.get("usage") or {}
        usage = {"premium_requests": u.get("premiumRequests"), "api_duration_ms": u.get("totalApiDurationMs")}
        err = None if obj.get("exitCode", 0) == 0 else f"copilot exit code {obj.get('exitCode')}"
        return {"usage": {k: v for k, v in usage.items() if v is not None}, "cost_usd": None, "error": err}


# The sandbox (no network, writes only in the workspace) covers shell commands, but MCP servers, connector apps, plugins and the
# web tool run outside it - kit agents get none of them.
CODEX_LOCKDOWN = ["features.apps=false", "features.plugins=false", 'web_search="disabled"', "tools.web_search=false",
                  "features.image_generation=false"]


def codex_mcp_servers() -> list[str]:
    """MCP servers configured in the user's Codex config (each is disabled for kit runs)."""
    cfg = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    try:
        servers = tomllib.loads(cfg.read_text(encoding="utf-8")).get("mcp_servers") or {}
    except (OSError, ValueError):
        return []
    return [n for n in servers if isinstance(n, str) and n.replace("_", "").replace("-", "").isalnum()]


class CodexAdapter(CliAdapter):
    name = "codex"
    binary = "codex"
    capabilities = {"execution": "local", "streaming": True, "mcp": True, "custom_agents": False,
                    "private_model_endpoint": "config", "can_reach_internal_network": True, "native_background": False}

    def build_command(self, exe: str, req: RunRequest, instruction: str) -> list[str]:
        last = req.run_dir / "last-message.txt"
        cmd = [exe, "exec", "--cd", str(req.cwd), "--sandbox", "workspace-write", "--skip-git-repo-check",
               "--ephemeral", "--color", "never", "--json", "-c", 'approval_policy="never"',
               "-o", str(last)]
        for override in CODEX_LOCKDOWN + [f"mcp_servers.{n}.enabled=false" for n in codex_mcp_servers()]:
            cmd += ["-c", override]
        for d in req.writable_dirs:
            cmd += ["--add-dir", str(d)]
        if req.model:
            cmd += ["-m", req.model]
        if req.effort:
            cmd += ["-c", f'model_reasoning_effort="{req.effort}"']
        cmd.append(instruction)
        return cmd

    def parse_event(self, obj: dict) -> list[dict]:
        t = obj.get("type", "")
        item = obj.get("item") or {}
        itype = item.get("type")
        if t == "item.started" and itype == "command_execution":
            return [{"type": "run.tool_call", "tool": {"name": "shell", "status": "running"},
                     "summary": truncate(str(item.get("command", "")), 120)}]
        if t == "item.completed" and itype == "command_execution":
            ok = item.get("exit_code") in (0, None)
            return [{"type": "run.tool_call", "tool": {"name": "shell", "status": "completed" if ok else "error"}}]
        if t == "item.completed" and itype == "agent_message":
            text = item.get("text", "")
            if text.strip():
                return [{"type": "run.message", "summary": truncate(text, 200)}]
        return []

    def final_usage(self, obj: dict) -> dict | None:
        t = obj.get("type")
        if t == "turn.completed":
            u = obj.get("usage") or {}
            return {"usage": {"input_tokens": _usage_int(u, "input_tokens"), "output_tokens": _usage_int(u, "output_tokens"),
                              "cached_input_tokens": _usage_int(u, "cached_input_tokens")},
                    "cost_usd": None, "error": None}
        if t == "turn.failed":  # plain `error` events are often transient warnings (e.g. reconnects)
            msg = obj.get("message") or (obj.get("error") or {}).get("message") or "codex turn failed"
            return {"usage": {}, "cost_usd": None, "error": str(msg)}
        return None


class ClaudeAdapter(CliAdapter):
    name = "claude"
    binary = "claude"
    capabilities = {"execution": "local", "streaming": True, "mcp": True, "custom_agents": True,
                    "private_model_endpoint": "env", "can_reach_internal_network": True, "native_background": False}

    def build_command(self, exe: str, req: RunRequest, instruction: str) -> list[str]:
        cmd = [exe, "-p", instruction, "--output-format", "stream-json", "--verbose",
               "--permission-mode", "dontAsk",
               "--allowedTools", ",".join(["Read", "Glob", "Grep", "Write", "Edit", *[f"Bash({c}:*)" for c in req.allow_commands]]),
               "--no-session-persistence"]
        for d in req.writable_dirs:
            cmd += ["--add-dir", str(d)]
        if req.model:
            cmd += ["--model", req.model]
        return cmd

    def parse_event(self, obj: dict) -> list[dict]:
        t = obj.get("type", "")
        if t == "assistant":
            out: list[dict] = []
            for block in ((obj.get("message") or {}).get("content") or []):
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    inp = block.get("input") or {}
                    target = str(inp.get("file_path") or inp.get("path") or inp.get("pattern") or "")
                    out.append({"type": "run.tool_call", "tool": {"name": str(block.get("name")), "status": "running"},
                                "summary": truncate(f"{block.get('name')} {target}", 120)})
                elif block.get("type") == "text" and str(block.get("text", "")).strip():
                    out.append({"type": "run.message", "summary": truncate(block["text"], 200)})
            return out
        return []

    def final_usage(self, obj: dict) -> dict | None:
        if obj.get("type") != "result":
            return None
        u = obj.get("usage") or {}
        err = str(obj.get("result") or "claude reported an error") if obj.get("is_error") else None
        return {"usage": {"input_tokens": _usage_int(u, "input_tokens"), "output_tokens": _usage_int(u, "output_tokens"),
                          "num_turns": obj.get("num_turns")},
                "cost_usd": obj.get("total_cost_usd"), "error": err}
