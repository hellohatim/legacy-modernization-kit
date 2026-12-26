"""Orchestration engine: runs agents (with retries, validation and scope enforcement), schedules units in
parallel, checkpoints to git, and records everything in the ledger."""
from __future__ import annotations

import concurrent.futures as cf
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .backend import WorkflowBackend, make_backend
from .config import Config
from .evidence import EvidenceResolver
from .gitops import WorkspaceGit
from .ledger import Ledger
from .prompts import compose
from .runtimes import Adapter, RunRequest, default_registry
from .state import State
from .tasks import Task, TaskResult, WorkerDispatcher, make_dispatcher
from .util import now_iso, truncate
from .workspace import Workspace


class Halt(Exception):
    """Base class for controlled stops."""


class WaitingManual(Halt):
    def __init__(self, prompt: str, outputs: list[str]):
        super().__init__(f"waiting for manual agent work: {prompt}")
        self.prompt, self.outputs = prompt, outputs


class BudgetExhausted(Halt):
    pass


class StopRequested(Halt):
    pass


class RuntimeUnavailable(Halt):
    """The agent CLI refuses all work (quota, billing, sign-in) - waiting or reconfiguring is the only fix."""


@dataclass
class AgentSpec:
    role: str
    kind: str                       # producer | critic
    phase: str
    unit: str
    prompt: str                     # task body; the role header and ground rules are added by `compose`
    outputs: list[str]              # allowed write paths: files, or directories ending with '/'
    required: list[str] | None = None   # files that must exist afterwards (default: every non-directory output)
    validate: Callable[[], list[str]] | None = None
    round: int = 1
    fresh: bool = False             # outputs must be newly written (fix / re-run rounds)
    manual_key: str = ""
    allow_commands: list[str] = field(default_factory=list)   # e.g. ["cargo"] for builders; everything else stays denied
    retries: int | None = None      # overrides agent_runtime.retries for this spec


@dataclass
class AgentResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    run_id: str = ""
    status: str = ""


class Engine:
    def __init__(self, ws: Workspace, cfg: Config | None = None, registry: dict[str, Adapter] | None = None,
                 backend: WorkflowBackend | None = None, dispatcher: WorkerDispatcher | None = None):
        self.ws = ws
        self.cfg = cfg or Config.load(ws.config_file)
        self.backend = backend or make_backend(self.cfg, ws)
        self.state = State(self.backend)
        self.engagement = self.cfg.get("engagement.name", "engagement")
        self.ledger = Ledger(self.backend, self.engagement)
        self.ledger.on_needs_human = self._notify_needs_human
        self.registry = registry or default_registry()
        self.git = WorkspaceGit(ws.root)
        self.dispatcher = dispatcher or make_dispatcher(self.cfg, ws, self.git)
        if hasattr(self.dispatcher, "bind"):
            self.dispatcher.bind(self)
        self.resolver = EvidenceResolver(ws, self.cfg.get("discovery.max_evidence_range_lines", 80))
        self._active: dict[str, list[str]] = {}
        self._active_lock = threading.Lock()

    # ------------------------------------------------------------------ helpers
    def check_stop(self) -> None:
        self.backend.touch_runner()
        if self.backend.stop_requested():
            raise StopRequested("stop requested")
        if self.backend.pause_requested():
            raise StopRequested("paused")

    def _notify_needs_human(self, event: dict) -> None:
        from .notify import emit
        emit(self, event.get("summary") or event.get("type") or "needs a person",
             type=event.get("type"), phase=event.get("phase"), unit=event.get("unit"))

    def adapter_for(self, kind: str) -> tuple[str, Adapter]:
        key = "critic_provider" if kind == "critic" else "provider"
        name = self.cfg.get(f"agent_runtime.{key}", "manual")
        if name not in self.registry:
            raise RuntimeError(f"unknown agent runtime '{name}' (available: {', '.join(sorted(self.registry))})")
        return name, self.registry[name]

    def model_for(self, provider: str, kind: str) -> str | None:
        models = self.cfg.get("agent_runtime.models", {}) or {}
        return models.get(f"{provider}:{kind}") or models.get(provider) or models.get(kind)

    def checkpoint(self, message: str) -> None:
        sha = self.git.checkpoint(message)
        if sha:
            self.ledger.emit("decision", summary=f"checkpoint {sha}: {message}")
            self._push_checkpoint()

    def _push_checkpoint(self) -> None:
        from .githost import GitHostError, make_git_host, workspace_remote
        try:
            url, token = workspace_remote(self.cfg)
        except GitHostError as exc:
            self.ledger.emit("decision", summary=f"workspace repo not pushed: {exc}")
            return
        if not url:
            return
        try:
            self.git.push(make_git_host(self.cfg).authenticated_url(url, token))
        except Exception as exc:  # noqa: BLE001 - a failed push must not undo a finished unit
            self.ledger.emit("decision", summary=f"workspace repo push failed: {str(exc)[:180]}", needs_human=True)

    # ------------------------------------------------------------------ agents
    def _outputs_ok(self, spec: AgentSpec) -> list[str]:
        problems = []
        for rel in (spec.required if spec.required is not None else [o for o in spec.outputs if not o.endswith("/")]):
            if not (self.ws.root / rel).is_file():
                problems.append(f"required output file was not written: {rel}")
        if not problems and spec.validate:
            try:
                problems = spec.validate()
            except Exception as e:  # e.g. the agent wrote malformed YAML: feed it back instead of crashing the phase
                problems = [f"output could not be parsed or validated: {str(e)[:300]}"]
        return problems

    def run_agent(self, spec: AgentSpec) -> AgentResult:
        self.check_stop()
        provider, adapter = self.adapter_for(spec.kind)
        retries = spec.retries if spec.retries is not None else int(self.cfg.get("agent_runtime.retries", 1))
        feedback: list[str] = []
        last = AgentResult(ok=False, errors=["not run"])
        for attempt in range(1, retries + 2):
            self.check_stop()
            if self.state.counter("runs") >= int(self.cfg.get("agent_runtime.max_agent_runs", 400)):
                self.ledger.emit("budget.exhausted", phase=spec.phase, unit=spec.unit, summary="max_agent_runs reached", needs_human=True)
                raise BudgetExhausted("agent_runtime.max_agent_runs reached")
            run_n = self.state.next_id("runs")
            run_id = f"RUN-{run_n:04d}"
            run_dir = self.ws.runs_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            prompt_path = run_dir / "prompt.md"
            prompt_path.write_text(compose(self.ws, spec.role, spec.prompt, spec.outputs, feedback, spec.allow_commands),
                                   encoding="utf-8", newline="\n")
            ctx = dict(phase=spec.phase, unit=spec.unit, round=spec.round, agent_role=spec.role)
            runtime = {"provider": provider, "execution": getattr(adapter, "execution", "local"), "run_id": run_id,
                       **({"model": self.model_for(provider, spec.kind)} if self.model_for(provider, spec.kind) else {})}

            if provider == "manual":
                return self._manual(spec, run_id, prompt_path, ctx, runtime)

            self.ledger.emit("run.started", status="creating", runtime=runtime, refs=[f".lmk/runs/{run_id}"],
                             summary=f"{spec.role} ({spec.kind}) attempt {attempt}", **ctx)

            def emit(ev_type: str, **fields: Any) -> None:
                self.ledger.emit(ev_type, runtime=runtime, **ctx, **fields)

            extra_env, writable = self.dispatcher.run_env()

            def work(cwd: Path):
                task_prompt = prompt_path
                if cwd != self.ws.root:  # the runtime reads the prompt relative to its working directory
                    task_prompt = cwd / self.ws.rel(prompt_path)
                    task_prompt.parent.mkdir(parents=True, exist_ok=True)
                    task_prompt.write_bytes(prompt_path.read_bytes())
                req = RunRequest(run_id=run_id, role=spec.role, phase=spec.phase, unit=spec.unit, prompt_path=task_prompt,
                                 cwd=cwd, run_dir=run_dir, timeout_s=int(self.cfg.get("agent_runtime.timeout_s", 1800)),
                                 model=self.model_for(provider, spec.kind), round=spec.round,
                                 stall_s=int(self.cfg.get("agent_runtime.stall_timeout_s", 600)),
                                 effort=(self.cfg.get("agent_runtime.effort", {}) or {}).get(f"{provider}:{spec.kind}")
                                 or (self.cfg.get("agent_runtime.effort", {}) or {}).get(provider),
                                 allow_commands=list(spec.allow_commands), env=extra_env, writable_dirs=writable)
                return adapter.run(req, emit)

            with self._active_lock:
                self._active[run_id] = list(spec.outputs)
            try:
                emit("run.status", status="running")
                payload = {"workspace": str(self.ws.root), "run_id": run_id, "role": spec.role, "kind": spec.kind,
                           "phase": spec.phase, "unit": spec.unit, "prompt_path": str(prompt_path),
                           "prompt": prompt_path.read_text(encoding="utf-8"),
                           "run_dir": str(run_dir), "provider": provider, "model": self.model_for(provider, spec.kind),
                           "round": spec.round, "timeout_s": int(self.cfg.get("agent_runtime.timeout_s", 1800)),
                           "stall_s": int(self.cfg.get("agent_runtime.stall_timeout_s", 600)),
                           "effort": (self.cfg.get("agent_runtime.effort", {}) or {}).get(f"{provider}:{spec.kind}")
                           or (self.cfg.get("agent_runtime.effort", {}) or {}).get(provider),
                           "allow_commands": list(spec.allow_commands), "env": extra_env,
                           "writable_dirs": [str(p) for p in writable]}
                task = self.dispatcher.run(Task(id=run_id, phase=spec.phase, unit=spec.unit, allowed=list(spec.outputs),
                                                payload=payload), work)
            finally:
                with self._active_lock:
                    self._active.pop(run_id, None)
            res = task.value

            violations = self._scope_problems(task, ctx)
            usage = {k: v for k, v in (res.usage or {}).items() if k in ("input_tokens", "output_tokens", "duration_ms")}
            if res.cost_usd is not None:
                usage["cost_usd"] = res.cost_usd
            if res.raw_status == "unavailable":
                self.ledger.emit("run.finished", status="error", raw_status="unavailable", summary=truncate(res.error or "", 200),
                                 usage=usage or None, runtime=runtime, needs_human=True, **ctx)
                raise RuntimeUnavailable(f"{provider} is unavailable: {res.error}")
            if res.status != "finished":
                errors = [f"{provider} run {res.status}: {res.error}"]
                self.ledger.emit("run.finished", status="error" if res.status == "error" else "expired", raw_status=res.raw_status,
                                 summary=truncate(errors[0], 200), usage=usage or None, runtime=runtime, **ctx)
                last = AgentResult(False, errors, run_id, res.status)
                feedback = []
                continue
            problems = violations + self._outputs_ok(spec)
            self.ledger.emit("run.finished", status="finished" if not problems else "error", raw_status=res.raw_status,
                             summary=truncate(res.final_text or "finished", 160) if not problems else truncate("; ".join(problems), 200),
                             usage=usage or None, runtime=runtime, **ctx)
            if not problems:
                return AgentResult(True, [], run_id, "finished")
            last = AgentResult(False, problems, run_id, "invalid")
            feedback = problems
        return last

    def _scope_problems(self, task: TaskResult, ctx: dict) -> list[str]:
        problems: list[str] = []
        if task.reverted:
            self.ledger.emit("run.status", summary=f"scope violation: modified/deleted {len(task.reverted)} file(s) outside scope, restored",
                             refs=task.reverted[:10], needs_human=True, **ctx)
            problems.append("you modified files outside your assigned outputs (reverted): " + ", ".join(task.reverted[:5])
                            + (f"; could not restore: {task.unrestored}" if task.unrestored else ""))
        if task.dropped:
            self.ledger.emit("run.status", summary=f"removed {len(task.dropped)} stray file(s) written outside scope",
                             refs=task.dropped[:10], **ctx)
        return problems

    def _manual(self, spec: AgentSpec, run_id: str, prompt_path: Path, ctx: dict, runtime: dict) -> AgentResult:
        key = spec.manual_key or f"{spec.role}:{spec.kind}:{spec.round}"
        unit = self.state.unit(spec.phase, spec.unit)
        manual = unit.setdefault("manual", {})
        rec = manual.get(key)
        if rec:
            written = rec["written_ns"]
            outs = [o for o in spec.outputs if not o.endswith("/")]
            fresh = all((self.ws.root / o).is_file() and (self.ws.root / o).stat().st_mtime_ns > written for o in outs)
            if fresh:
                problems = self._outputs_ok(spec)
                if not problems:
                    manual.pop(key, None)
                    self.state.set_unit(spec.phase, spec.unit, manual=manual)
                    self.ledger.emit("run.finished", status="finished", summary="manual output accepted", runtime=runtime, **ctx)
                    return AgentResult(True, [], rec["run_id"], "finished")
                self._reprompt(spec, manual, rec, problems, ctx, runtime)  # always raises WaitingManual
            raise WaitingManual(rec["prompt"], outs)
        rel = self.ws.rel(prompt_path)
        manual[key] = {"run_id": run_id, "prompt": rel, "written_ns": time.time_ns()}
        self.state.set_unit(spec.phase, spec.unit, "waiting", manual=manual)
        self.ledger.emit("run.status", status="waiting_for_input", runtime=runtime, needs_human=True, refs=[rel],
                         summary=f"manual step: run the prompt {rel} with any agent, then `lmk run` again", **ctx)
        raise WaitingManual(rel, [o for o in spec.outputs if not o.endswith("/")])

    def _reprompt(self, spec, manual, rec, problems, ctx, runtime):
        prompt = self.ws.root / rec["prompt"]
        prompt.write_text(prompt.read_text(encoding="utf-8") + "\n\n## Validation problems with your previous output - fix them\n"
                          + "\n".join(f"- {p}" for p in problems) + "\n", encoding="utf-8")
        rec["written_ns"] = time.time_ns()
        self.state.set_unit(spec.phase, spec.unit, manual=manual)
        self.ledger.emit("run.status", status="waiting_for_input", runtime=runtime, needs_human=True, refs=[rec["prompt"]],
                         summary="manual output failed validation: " + truncate("; ".join(problems), 160), **ctx)
        raise WaitingManual(rec["prompt"], [o for o in spec.outputs if not o.endswith("/")])

    # ------------------------------------------------------------------ scheduling
    def parallel(self, items: list[Any], fn: Callable[[Any], Any], workers: int | None = None) -> list[tuple[Any, Any, BaseException | None]]:
        """Run fn(item) for every item with bounded parallelism. Returns (item, result, exception) triples.
        Halt exceptions stop scheduling new items and are re-raised after in-flight work finishes."""
        workers = workers or int(self.cfg.get("agent_runtime.max_parallel_agents", 3))
        if self.cfg.get("agent_runtime.provider") == "manual" or self.cfg.get("agent_runtime.critic_provider") == "manual":
            workers = 1
        results: list[tuple[Any, Any, BaseException | None]] = []
        halt: Halt | None = None
        with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            pending: dict[cf.Future, Any] = {}
            queue = list(items)
            while queue or pending:
                while queue and len(pending) < workers and halt is None:
                    item = queue.pop(0)
                    pending[pool.submit(fn, item)] = item
                if not pending:
                    break
                done, _ = cf.wait(list(pending), return_when=cf.FIRST_COMPLETED)
                for fut in done:
                    item = pending.pop(fut)
                    try:
                        results.append((item, fut.result(), None))
                    except Halt as h:
                        halt = halt or h
                        results.append((item, None, h))
                    except BaseException as exc:  # noqa: BLE001 - unit failure must not kill siblings
                        results.append((item, None, exc))
                if halt is not None:
                    queue.clear()
        if halt is not None:
            raise halt
        return results

    def unit_done(self, phase: str, unit: str, **extra: Any) -> None:
        self.state.set_unit(phase, unit, "done", **extra)
        self.ledger.emit("unit.finished", phase=phase, unit=unit, summary=extra.get("summary"))

    def unit_started(self, phase: str, unit: str) -> None:
        self.state.set_unit(phase, unit, "running", started=now_iso())
        self.ledger.emit("unit.started", phase=phase, unit=unit)
