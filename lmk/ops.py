"""Operations layer (docs/14 Â§7): every human or operator action is one function here.

The local CLI calls these functions in-process; the Control API exposes the same functions. Operations return plain,
JSON-serializable data and raise `OpError` for anything the caller has to fix. Formatting is the client's job.
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .backend import BackendError, WorkflowBackend, make_backend
from .config import Config
from .engine import AgentSpec, Engine
from .gitops import WorkspaceGit
from .pipeline import PHASES, phase_ids, resolve_phase, run_pipeline
from .util import kill_pid, pid_alive
from .workspace import Workspace

OPERATIONS: dict[str, Callable[..., Any]] = {}


def operation(name: str) -> Callable:
    def register(fn: Callable) -> Callable:
        OPERATIONS[name] = fn
        return fn
    return register


class OpError(Exception):
    """An error the caller must fix; `code` is the CLI exit code (2 = bad input, 1 = failed)."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


CONFIG_TEMPLATE = """\
# LMK engagement configuration (local mode). Full reference: kit.config.example.yaml in the kit repository.
engagement:
  name: {name}
  kit_version: "{version}"
  autonomy: L3-autonomous

deployment:
  mode: local
  # worker_dispatcher: local-worktree   # run each agent in its own git worktree (default: inline, in the workspace)

agent_runtime:
  provider: {provider}            # producer agents: copilot | codex | claude | manual
  critic_provider: {critic}       # independent critic: use a different model family than the producer
  max_parallel_agents: 3
  timeout_s: 1800
  retries: 1
  max_agent_runs: 400
  models: {{}}                    # optional, e.g. {{copilot: gpt-5, codex: gpt-5-codex}}
  effort: {{}}                    # optional reasoning effort, e.g. {{codex: medium}} (lower = faster critic rounds)

sources:
  repos:
    - id: {repo_id}
      path: '{path}'              # read-only: LMK never writes here; agents work on a redacted snapshot inside this workspace
      role: app
  llm_data_policy:
    code: allowed                 # source code (never .env/secret files) is sent to the configured model providers

scope:
  exclude_paths: []               # extra globs to keep out of the snapshot, e.g. ["docs/screenshots/**"]

discovery:
  snapshot: {snapshot}            # head = committed code at a pinned commit | working-tree = include uncommitted changes
  confidence_threshold: 0.7
  question_floor: 0.5

questions:
  escalation_threshold: 1.5

critique:
  enabled: true
  max_rounds: 3
"""


# ------------------------------------------------------------------------------------------------- shared helpers
def _engine(ws: Workspace) -> Engine:
    try:
        return Engine(ws)
    except BackendError as exc:
        raise OpError(str(exc)) from exc


def _backend(ws: Workspace) -> WorkflowBackend:
    try:
        return make_backend(Config.load(ws.config_file), ws)
    except BackendError as exc:
        raise OpError(str(exc)) from exc


def running_pid(ws: Workspace) -> int | None:
    return _backend(ws).runner()


def _phase(token: str) -> str:
    try:
        return resolve_phase(token)
    except ValueError as exc:
        raise OpError(str(exc), 2) from exc


def _reset_later_phases(eng: Engine, pid: str) -> None:
    for lp in phase_ids()[phase_ids().index(pid) + 1:]:
        if eng.state.phase(lp).get("status") == "done":
            eng.state.set_phase(lp, "pending")


def active_runs(events: list[dict]) -> dict[str, dict]:
    runs: dict[str, dict] = {}
    for e in events:
        if e["type"] == "phase.halted":  # the orchestrator stopped; runs it never closed are not in flight any more
            runs = {k: v for k, v in runs.items() if v.get("phase") != e.get("phase")}
            continue
        rid = (e.get("runtime") or {}).get("run_id")
        if not rid:
            continue
        if e["type"] == "run.started":
            runs[rid] = {"id": rid, "unit": e.get("unit"), "role": e.get("agent_role"), "started": e["ts"], "last": "", "phase": e.get("phase")}
        elif e["type"] in ("run.tool_call", "run.message") and rid in runs:
            runs[rid]["last"] = e.get("summary") or ""
        elif e["type"] == "run.finished":
            runs.pop(rid, None)
    return runs


# ------------------------------------------------------------------------------------------------- init / doctor
@operation("init")
def init(app_path: str, workspace_dir: str | None = None, name: str | None = None, repo_id: str | None = None,
         runtime: str = "copilot", critic: str = "codex", snapshot: str = "head", force: bool = False) -> dict:
    app = Path(app_path).expanduser().resolve()
    if not app.is_dir():
        raise OpError(f"app path does not exist: {app}", 2)
    ws_root = Path(workspace_dir).expanduser().resolve() if workspace_dir else Path.home() / "lmk-workspaces" / (name or app.name)
    if ws_root == app or app in ws_root.parents:
        raise OpError("the workspace must be outside the application folder (the app stays read-only)", 2)
    if (ws_root / "kit.config.yaml").exists() and not force:
        raise OpError(f"{ws_root} already contains a workspace (use --force to overwrite the config)", 2)
    name = name or app.name
    ws = Workspace(ws_root)
    ws.ensure_layout()
    for extra in (ws.root / "reports", ws.root / "evidence" / "packs"):
        extra.mkdir(parents=True, exist_ok=True)
    (ws.root / "kit.config.yaml").write_text(CONFIG_TEMPLATE.format(
        name=name, version=__version__, provider=runtime, critic=critic, repo_id=repo_id or name,
        path=str(app).replace("'", "''"), snapshot=snapshot), encoding="utf-8", newline="\n")
    WorkspaceGit(ws.root).init()
    return {"workspace": str(ws.root), "source": str(app), "producer": runtime, "critic": critic}


@operation("doctor")
def doctor(ws: Workspace) -> dict:
    """Preflight: repos, git and both agent runtimes."""
    eng = _engine(ws)
    repos = [{"id": r["id"], "path": r["path"], "exists": Path(r["path"]).expanduser().is_dir()} for r in eng.cfg.repos]
    g = subprocess.run(["git", "--version"], capture_output=True, text=True)
    runtimes = []
    for kind in ("producer", "critic"):
        name, adapter = eng.adapter_for(kind)
        avail, detail = adapter.available()
        runtimes.append({"kind": kind, "name": name, "available": avail, "detail": detail})
    ok = all(r["exists"] for r in repos) and g.returncode == 0 and all(r["available"] for r in runtimes)
    return {"workspace": str(ws.root), "engagement": eng.engagement, "repos": repos,
            "git": g.stdout.strip() if g.returncode == 0 else None, "runtimes": runtimes, "ok": ok}


@operation("doctor_smoke")
def doctor_smoke(ws: Workspace, kind: str) -> dict:
    """Run a trivial agent task on the producer or critic runtime."""
    eng = _engine(ws)
    name, _ = eng.adapter_for(kind)
    rel = f".lmk/smoke/{kind}-{name}.txt"
    (ws.root / ".lmk" / "smoke").mkdir(parents=True, exist_ok=True)
    started = time.time()
    res = eng.run_agent(AgentSpec(role="doctor", kind=kind, phase="doctor", unit=kind, outputs=[rel],
                                  prompt=f"Smoke test. Create the file `{rel}` containing exactly the text OK and nothing else."))
    return {"kind": kind, "ok": res.ok, "errors": res.errors, "seconds": round(time.time() - started)}


# ------------------------------------------------------------------------------------------------- run / stop
def _claim_runner(backend: WorkflowBackend, pid: int, may_hold: int | None = None) -> None:
    """Record `pid` as the engagement's runner, unless another live process already is (`may_hold` excepted)."""
    current = backend.runner()
    if current and current != may_hold:
        raise OpError(f"a run is already active (pid {current}). Use `lmk watch` / `lmk status`, or `lmk stop`.")
    backend.set_runner(pid)


@operation("run")
def start_run(ws: Workspace, until: str | None = None, only: str | None = None) -> dict:
    """Start the pipeline in the background; it resumes where the last run stopped."""
    for token in (until, only):
        if token:
            _phase(token)
    backend = _backend(ws)
    cmd = [sys.executable, "-m", "lmk", "--workspace", str(ws.root), "run", "--foreground"]
    if until:
        cmd += ["--until", until]
    if only:
        cmd += ["--only", only]
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    with backend.lock("runner"):
        current = backend.runner()
        if current:
            raise OpError(f"a run is already active (pid {current}). Use `lmk watch` / `lmk status`, or `lmk stop`.")
        log = ws.run_log.open("ab")
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=flags,
                                close_fds=True, cwd=str(ws.root), **({} if os.name == "nt" else {"start_new_session": True}))
        backend.set_runner(proc.pid)
    return {"pid": proc.pid, "log": str(ws.run_log)}


def run_here(ws: Workspace, until: str | None = None, only: str | None = None, echo: Callable[[str], None] = print) -> int:
    """Run the pipeline in this process (local mode only); returns the pipeline exit code."""
    eng = _engine(ws)
    with eng.backend.lock("runner"):
        _claim_runner(eng.backend, os.getpid(), may_hold=os.getpid())  # `lmk run` records the child's pid before it starts
    try:
        return run_pipeline(eng, until=until, only=only, echo=echo)
    finally:
        eng.backend.clear_runner()


@operation("stop")
def stop(ws: Workspace, now: bool = False) -> dict:
    eng = _engine(ws)
    pid = eng.backend.runner()
    if not pid:
        return {"was_running": False, "killed": False}
    eng.backend.request_stop()
    if not now:
        return {"was_running": True, "pid": pid, "killed": False}
    if not eng.backend.runner_is_local():
        raise OpError("the run is on another machine: a stop was requested and it ends after its current step; "
                      "`lmk stop --now` must be run on the machine that runs it")
    kill_pid(pid)
    for _ in range(20):
        if not pid_alive(pid):
            break
        time.sleep(0.5)
    eng.backend.clear_runner()
    st = eng.state
    data = st.data
    for phase_id, units in data["units"].items():
        for u, v in units.items():
            if v.get("status") == "running":
                st.set_unit(phase_id, u, "interrupted")
    for ph, v in data["phases"].items():
        if v.get("status") == "running":
            st.set_phase(ph, "halted", reason="killed")
    eng.ledger.emit("phase.halted", summary="run killed by `lmk stop --now`")
    return {"was_running": True, "pid": pid, "killed": True}


# ------------------------------------------------------------------------------------------------- status / events / logs
@operation("status")
def status(ws: Workspace) -> dict:
    eng = _engine(ws)
    data = eng.state.data
    events = list(eng.ledger.read())
    pid = eng.backend.runner()
    phases = []
    for pid_, _, desc in PHASES:
        p = data["phases"].get(pid_, {"status": "pending"})
        detail = (p.get("error") or p.get("reason") or p.get("waiting_on") or "") if p["status"] in ("failed", "halted", "waiting") else ""
        phases.append({"id": pid_, "status": p["status"], "description": desc, "detail": detail,
                       "units": [{"id": uid, **u} for uid, u in data["units"].get(pid_, {}).items()]})
    now = dt.datetime.now(dt.timezone.utc)
    active = [{**r, "age_s": int((now - dt.datetime.fromisoformat(r["started"])).total_seconds())} for r in active_runs(events).values()]
    last_start = max((i for i, e in enumerate(events) if e["type"] == "phase.started"), default=-1)
    return {"engagement": eng.engagement, "workspace": str(ws.root), "running": bool(pid), "pid": pid,
            "runtimes": {"producer": eng.cfg.get("agent_runtime.provider"), "critic": eng.cfg.get("agent_runtime.critic_provider")},
            "runs_used": data["counters"].get("runs", 0), "max_runs": eng.cfg.get("agent_runtime.max_agent_runs"),
            "phases": phases, "active_runs": active, "state": data,
            "needs_attention": [e for e in events[last_start:] if e.get("needs_human")][-5:],  # only since the latest (re)start
            "recent_events": events[-8:]}


@operation("events")
def events(ws: Workspace, start: int = 0) -> dict:
    """Events from position `start` on, the position to continue from, and whether a run is active."""
    eng = _engine(ws)
    evs = list(eng.ledger.read())
    return {"events": evs[start:], "next": len(evs), "running": bool(eng.backend.runner())}


@operation("logs")
def logs(ws: Workspace, run_id: str | None = None, lines: int = 30) -> dict:
    runs = sorted(p for p in ws.runs_dir.glob("RUN-*") if p.is_dir())
    if not runs:
        return {"run": None}
    run = ws.runs_dir / run_id if run_id else runs[-1]
    if not run.is_dir():
        raise OpError(f"unknown run {run_id}", 2)

    def text(name: str) -> str | None:
        f = run / name
        return f.read_text(encoding="utf-8", errors="replace") if f.exists() else None

    t = run / "transcript.jsonl"
    tail = (text("transcript.jsonl") or "").splitlines()[-lines:] if t.exists() else []
    return {"run": run.name, "transcript": str(t), "command": text("command.txt"), "stderr": text("stderr.log"), "lines": tail}


# ------------------------------------------------------------------------------------------------- questions
@operation("questions")
def questions(ws: Workspace) -> dict:
    from .questions import load_final
    return {"questions": load_final(_engine(ws))["questions"], "pack": str(ws.root / "questions" / "packs" / "pack-001.md")}


@operation("answer")
def answer(ws: Workspace, items: list[dict], by: str = "cli-user") -> dict:
    """Record SME answers: items are {id, option, comment?}. All items are checked before any is recorded."""
    from .questions import load_final, record_answer
    eng = _engine(ws)
    known = {q["id"]: q for q in load_final(eng)["questions"]}
    for it in items:
        q = known.get(it["id"])
        if not q:
            raise OpError(f"{it['id']}: unknown question {it['id']}")
        if it["option"] not in {o["id"] for o in q["options"]}:
            raise OpError(f"{it['id']}: option {it['option']} is not one of {[o['id'] for o in q['options']]}")
    recorded, stale = [], set()
    for it in items:
        res = record_answer(eng, it["id"], it["option"], it.get("comment", ""), by)
        stale.update(res["stale_features"])
        recorded.append({"id": it["id"], "option": it["option"], "status": res["question"]["status"]})
    return {"recorded": recorded, "stale_features": sorted(stale)}


# ------------------------------------------------------------------------------------------------- retry / reopen
@operation("retry")
def retry(ws: Workspace, phase: str, unit: str | None = None) -> dict:
    """Start a phase or unit over; its previous results and critique history are dropped (git keeps them)."""
    eng = _engine(ws)
    pid = _phase(phase)
    st = eng.state
    units = st.units(pid)
    targets = [unit] if unit else list(units)
    for u in targets:
        if u in units:
            st.reset_unit(pid, u)
            units_dir = ws.critique / pid / u
            if units_dir.exists():
                shutil.rmtree(units_dir)
    st.set_phase(pid, "pending")
    _reset_later_phases(eng, pid)
    return {"phase": pid, "targets": targets}


@operation("reopen")
def reopen(ws: Workspace, phase: str, unit: str | None = None) -> dict:
    """Resume finished units with their work and critique history (unlike retry, which starts them over)."""
    eng = _engine(ws)
    pid = _phase(phase)
    st = eng.state
    units = st.units(pid)
    targets = [unit] if unit else [u for u, d in units.items() if d.get("critique") == "escalated"]
    for u in targets:
        if u not in units:
            raise OpError(f"unknown unit {u} in {pid}", 2)
    for u in targets:
        st.set_unit(pid, u, "pending", drop=("amended",))  # automatic scenario amendment runs once per unit; a reopen allows one more
    st.set_phase(pid, "pending")
    _reset_later_phases(eng, pid)
    return {"phase": pid, "reopened": targets}


# ------------------------------------------------------------------------------------------------- end-to-end flows
@operation("e2e_prod_setup")
def e2e_prod_setup(ws: Workspace) -> dict:
    from .env import extend_tool_path
    from .phases import p2e
    extend_tool_path()
    try:
        return {"building_id": p2e.prod_setup(_engine(ws))}
    except Exception as exc:  # noqa: BLE001
        raise OpError(str(exc)) from exc


@operation("e2e_run")
def e2e_run(ws: Workspace, group: str, system: str = "legacy-local") -> dict:
    from .e2e import describe_failure, load_flows, run_flows
    from .env import extend_tool_path, make_lab
    from .phases import p2e
    extend_tool_path()
    eng = _engine(ws)
    try:
        env = make_lab(eng)
        if system == "legacy-prod":
            tgt = p2e.prod_system(eng)
            if tgt is None:
                raise OpError(f"no production session - {eng.cfg.get('e2e.production.session_file')} is missing")
        else:
            base = env.target().base_url if system == "target" else env.legacy().base_url
            tgt = p2e.local_system(eng, env, system, base)
        flows = load_flows(ws.root, group)
        if system == "legacy-prod":
            flows = [f for f in flows if p2e.prod_eligible(f, tgt)]
        results = run_flows(tgt, flows, ws.root, ws.root / "parity" / "results" / "screenshots" / group / system)
    except OpError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise OpError(str(exc)) from exc
    by_id = {f["id"]: f for f in flows}
    out = [{"id": r["id"], "ok": r["ok"], "failure": describe_failure(r, by_id[r["id"]]) if r["ok"] is False else None} for r in results]
    return {"group": group, "system": system, "results": out, "ok": all(r["ok"] is not False for r in results)}


# ------------------------------------------------------------------------------------------------- local test environment
@operation("env")
def env(ws: Workspace, action: str = "status", target: bool = False) -> dict:
    from .env import EnvError, extend_tool_path, make_lab
    from .phases.p1b import load_dataset
    extend_tool_path()
    eng = _engine(ws)
    le = make_lab(eng)
    try:
        if action == "down":
            le.down()
            return {"action": "down"}
        if action == "up":
            le.db.up()
            problems = load_dataset(eng, le)
            if problems:
                raise OpError("; ".join(problems))
            if target:
                ok, log = le.build_target()
                if not ok:
                    raise OpError("target build failed:\n" + log[-2000:])
                le.target().start()
        servers = [{"name": s.name, "up": s.healthy(), "url": s.base_url, "log": ws.rel(s.log)} for s in (le.legacy(), le.target())]
        return {"action": action, "database": {"name": le.db.name, "running": le.db.running(), "port": le.db.port},
                "servers": servers, "tokens": "parity/fixtures/tokens.yaml"}
    except EnvError as exc:
        raise OpError(str(exc)) from exc
