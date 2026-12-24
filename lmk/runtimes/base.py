"""Agent runtime adapter contract (docs/15 §1) and the shared headless-CLI implementation."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..util import no_console_kwargs, truncate

Emit = Callable[..., None]
# Failures no retry can fix (plan quota, billing, sign-in): the run halts instead of counting them against a unit.
UNAVAILABLE = re.compile(r"quota|usage limit|insufficient (credits|balance|funds)|payment required|\b402\b|unauthori[sz]ed|"
                         r"not (logged|signed) in|authentication (failed|required)|invalid api key", re.I)


@dataclass
class RunRequest:
    run_id: str
    role: str
    phase: str
    unit: str
    prompt_path: Path          # prompt file under `cwd` (.lmk/runs/<id>/prompt.md)
    cwd: Path                  # the task's working copy (workspace root, or its worktree); the agent works here
    run_dir: Path              # where transcripts are written
    timeout_s: int = 1800
    model: str | None = None
    round: int = 1
    effort: str | None = None  # reasoning effort where the runtime supports it (codex: low|medium|high)
    stall_s: int = 0           # kill the run if the CLI emits nothing for this long (0 = disabled)
    allow_commands: list[str] = field(default_factory=list)   # shell commands the agent may run (e.g. ["cargo"])
    env: dict[str, str] = field(default_factory=dict)          # extra environment, e.g. a shared build cache location
    writable_dirs: list[Path] = field(default_factory=list)    # writable besides `cwd` (the shared build cache)


@dataclass
class RunResult:
    status: str                # finished | error | timeout | waiting_manual
    exit_code: int | None = None
    final_text: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    cost_usd: float | None = None
    duration_ms: int = 0
    error: str = ""
    raw_status: str = ""


class Adapter(ABC):
    name = "adapter"
    execution = "local"
    capabilities: dict[str, Any] = {}

    @abstractmethod
    def available(self) -> tuple[bool, str]:
        """(ok, detail) - is the runtime installed and usable?"""

    @abstractmethod
    def run(self, req: RunRequest, emit: Emit) -> RunResult:
        """Execute one agent run to completion, emitting normalized events through `emit`."""


def instruction_for(req: RunRequest, cwd: Path) -> str:
    """Short, quoting-safe instruction. The real prompt lives in a file so no shell quoting can mangle it."""
    rel = req.prompt_path.resolve().relative_to(cwd.resolve()).as_posix()
    return (f"Read the file {rel} (relative to the current directory) and carry out its instructions exactly. "
            "Write the requested output files. Do not print file contents. When finished reply with the single word DONE.")


def kill_tree(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=30, **no_console_kwargs())
        else:
            os.killpg(os.getpgid(proc.pid), 9)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class CliAdapter(Adapter):
    """Runs a vendor agent CLI headlessly, streams its JSONL events, enforces a timeout."""

    binary = ""
    version_args = ["--version"]

    def build_command(self, exe: str, req: RunRequest, instruction: str) -> list[str]:
        raise NotImplementedError

    def parse_event(self, obj: dict) -> list[dict]:
        """Map one raw CLI event to zero or more normalized events: {type, summary?, tool?, usage?, status?}."""
        return []

    def final_usage(self, obj: dict) -> dict | None:
        """If `obj` is the CLI's terminal/result event return {usage:{}, cost_usd:float|None, error:str|None}."""
        return None

    # ----- availability -----------------------------------------------------------
    def exe(self) -> str | None:
        return shutil.which(self.binary)

    def available(self) -> tuple[bool, str]:
        exe = self.exe()
        if not exe:
            return False, f"`{self.binary}` not found on PATH"
        try:
            out = subprocess.run([exe, *self.version_args], capture_output=True, text=True, timeout=60,
                                 stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
            first = (out.stdout or out.stderr).strip().splitlines()[:1]
            return True, (first[0] if first else exe)
        except Exception as exc:  # pragma: no cover
            return False, f"{exe}: {exc}"

    # ----- execution --------------------------------------------------------------
    def run(self, req: RunRequest, emit: Emit) -> RunResult:
        exe = self.exe()
        if not exe:
            return RunResult(status="error", error=f"`{self.binary}` not found on PATH")
        instruction = instruction_for(req, req.cwd)
        cmd = self.build_command(exe, req, instruction)
        req.run_dir.mkdir(parents=True, exist_ok=True)
        transcript = (req.run_dir / "transcript.jsonl").open("w", encoding="utf-8", newline="\n")
        stderr_log = (req.run_dir / "stderr.log").open("w", encoding="utf-8", newline="\n")
        (req.run_dir / "command.txt").write_text(" ".join(cmd), encoding="utf-8")

        popen_kwargs: dict[str, Any] = dict(
            cwd=str(req.cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", env={**os.environ, "NO_COLOR": "1", **req.env},
        )
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        else:
            popen_kwargs["start_new_session"] = True

        started = time.monotonic()
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except OSError as exc:
            transcript.close(); stderr_log.close()
            return RunResult(status="error", error=f"failed to start {self.binary}: {exc}")

        state: dict[str, Any] = {"final": None, "last_text": "", "errors": [], "provider_errors": [], "last_event": time.monotonic()}

        def pump_stdout() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                state["last_event"] = time.monotonic()
                transcript.write(line if line.endswith("\n") else line + "\n")
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                fin = self.final_usage(obj)
                if fin is not None:
                    state["final"] = fin
                for ev in self.parse_event(obj):
                    if ev.get("type") == "run.message" and ev.get("summary"):
                        state["last_text"] = ev["summary"]
                    if ev.pop("provider_error", False):
                        state["provider_errors"].append(str(ev.get("summary", "")))
                    ev_type = ev.pop("type")
                    emit(ev_type, **ev)

        def pump_stderr() -> None:
            assert proc.stderr is not None
            for line in proc.stderr:
                stderr_log.write(line)
                if line.strip():
                    state["errors"].append(line.strip())

        t_out = threading.Thread(target=pump_stdout, daemon=True)
        t_err = threading.Thread(target=pump_stderr, daemon=True)
        t_out.start(); t_err.start()

        timed_out = False
        stalled = False
        deadline = started + req.timeout_s
        while proc.poll() is None:
            now = time.monotonic()
            if now >= deadline:
                timed_out = True
            elif req.stall_s and now - state["last_event"] >= req.stall_s:
                timed_out = stalled = True
            if timed_out:
                kill_tree(proc)
                break
            time.sleep(1.0)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:  # pragma: no cover
            pass
        t_out.join(timeout=30); t_err.join(timeout=30)
        transcript.close(); stderr_log.close()

        duration_ms = int((time.monotonic() - started) * 1000)
        fin = state["final"] or {}
        usage = fin.get("usage") or {}
        usage = {**usage, "duration_ms": duration_ms}
        if timed_out:
            msg = f"no output for {req.stall_s}s (stalled)" if stalled else f"timed out after {req.timeout_s}s"
            return RunResult(status="timeout", exit_code=proc.returncode, usage=usage, duration_ms=duration_ms,
                             error=msg, raw_status="stalled" if stalled else "timeout")
        err = fin.get("error")
        if proc.returncode != 0 or err:
            tail = "; ".join(state["errors"][-3:])
            detail = "; ".join(state["provider_errors"][-2:])
            message = "; ".join(m for m in (err, detail) if m) or tail or f"exit code {proc.returncode}"
            unavailable = bool(UNAVAILABLE.search(" ".join((message, tail))))
            return RunResult(status="error", exit_code=proc.returncode, usage=usage, duration_ms=duration_ms,
                             cost_usd=fin.get("cost_usd"), final_text=state["last_text"],
                             error=truncate(message, 300), raw_status="unavailable" if unavailable else "error")
        return RunResult(status="finished", exit_code=0, usage=usage, duration_ms=duration_ms,
                         cost_usd=fin.get("cost_usd"), final_text=state["last_text"], raw_status="finished")
