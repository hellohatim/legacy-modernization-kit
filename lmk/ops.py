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


def _spawn(cmd: list[str], ws: Workspace) -> subprocess.Popen:
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    log = ws.run_log.open("ab")
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=flags,
                            close_fds=True, cwd=str(ws.root), **({} if os.name == "nt" else {"start_new_session": True}))


@operation("run")
def start_run(ws: Workspace, until: str | None = None, only: str | None = None) -> dict:
    """Start the pipeline in the background; it resumes where the last run stopped."""
    for token in (until, only):
        if token:
            _phase(token)
    backend = _backend(ws)
    if backend.name == "postgres":
        return _enqueue_run(ws, backend, until, only)
    cmd = [sys.executable, "-m", "lmk", "--workspace", str(ws.root), "run", "--foreground"]
    if until:
        cmd += ["--until", until]
    if only:
        cmd += ["--only", only]
    with backend.lock("runner"):
        current = backend.runner()
        if current:
            raise OpError(f"a run is already active (pid {current}). Use `lmk watch` / `lmk status`, or `lmk stop`.")
        proc = _spawn(cmd, ws)
        backend.set_runner(proc.pid)
    return {"pid": proc.pid, "log": str(ws.run_log)}


def _enqueue_run(ws: Workspace, backend: WorkflowBackend, until: str | None, only: str | None) -> dict:
    """Postgres: queue the run for the orchestrator. If none holds the lease, start one that exits when idle."""
    job_id = backend.enqueue("run", {"until": until, "only": only})
    holder = backend.lease_holder()
    pid = holder["pid"] if holder else None
    if holder is None:
        proc = _spawn([sys.executable, "-m", "lmk.orchestrator", "--workspace", str(ws.root), "--idle", "8"], ws)
        pid = proc.pid
    return {"pid": pid, "job_id": job_id, "log": str(ws.run_log), "queued": True}


def run_here(ws: Workspace, until: str | None = None, only: str | None = None, echo: Callable[[str], None] = print) -> int:
    """Run the pipeline in this process (local mode only); returns the pipeline exit code."""
    eng = _engine(ws)
    if eng.backend.name == "postgres":
        from .orchestrator import OrchestratorError, serve
        try:
            job = _enqueue_run(ws, eng.backend, until, only)
            # If we did not start an orchestrator, one is already serving; wait for our job.
            deadline = time.time() + 3600
            while time.time() < deadline:
                rec = eng.backend.job(job["job_id"])
                if rec and rec["status"] in ("done", "failed"):
                    if rec["status"] == "failed":
                        echo(rec.get("error") or "run failed")
                        return 1
                    return int((rec.get("result") or {}).get("exit") or 0)
                time.sleep(0.3)
            raise OpError("timed out waiting for the orchestrator to finish the run")
        except OrchestratorError as exc:
            raise OpError(str(exc)) from exc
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
        eng.ledger.emit("human.answer", unit=it["id"], actor={"id": by, "channel": "cli"},
                        comment=it.get("comment") or None, summary=f"{it['id']} -> {it['option']}", refs=[it["id"]])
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


# ------------------------------------------------------------------------------------------------- inbox / show / approvals / budget
def _actor(by: str, channel: str = "cli", role: str | None = None) -> dict:
    actor = {"id": by, "channel": channel}
    if role:
        actor["role"] = role
    return actor


@operation("inbox")
def inbox(ws: Workspace, roles: list[str] | None = None) -> dict:
    """Items waiting on a person: unanswered pack questions, pending approvals, halted or waiting phases, parked units."""
    from .approvals import list_approvals
    from .questions import load_final
    eng = _engine(ws)
    roles = roles or []
    items = []
    for q in load_final(eng).get("questions") or []:
        if q.get("status") == "in-pack":
            sme = f"sme:{q.get('sme_role', 'business')}"
            if not roles or sme in roles or "delivery-engineer" in roles or "viewer" in roles:
                items.append({"kind": "question", "id": q["id"], "role": sme, "summary": q.get("question", "")})
    for rec in list_approvals(eng):
        if rec.get("status") == "pending":
            if not roles or rec.get("role") in roles or "delivery-engineer" in roles or "viewer" in roles:
                items.append({"kind": "approval", "id": rec["id"], "role": rec.get("role"), "summary": rec.get("title", rec["id"])})
    for pid, _, desc in PHASES:
        p = eng.state.phase(pid)
        if p.get("status") in ("waiting", "halted", "failed"):
            if not roles or "delivery-engineer" in roles or "viewer" in roles:
                items.append({"kind": "phase", "id": pid, "role": "delivery-engineer",
                              "summary": p.get("waiting_on") or p.get("reason") or p.get("error") or desc})
        for uid, u in eng.state.units(pid).items():
            if u.get("status") in ("parked", "waiting"):
                if not roles or "delivery-engineer" in roles or "viewer" in roles:
                    items.append({"kind": "unit", "id": uid, "phase": pid, "role": "delivery-engineer",
                                  "summary": u.get("reason") or u.get("summary") or u["status"]})
    return {"items": items}


@operation("show")
def show(ws: Workspace, artifact_id: str) -> dict:
    """One artifact by id: Q-*, FEAT-*, ADR-*, CRT-*, a report name, or an approval gate."""
    from .approvals import get_approval
    from .questions import load_final
    from .util import read_yaml
    eng = _engine(ws)
    aid = artifact_id.strip()
    if aid.startswith("Q-"):
        q = next((x for x in load_final(eng).get("questions") or [] if x["id"] == aid), None)
        if not q:
            raise OpError(f"unknown question {aid}", 2)
        return {"id": aid, "kind": "question", "artifact": q}
    if aid.startswith("FEAT-"):
        path = ws.features_dir / f"{aid}.yaml"
        if not path.exists():
            path = ws.model / "features" / f"{aid}.yaml"
        if not path.exists():
            raise OpError(f"unknown feature {aid}", 2)
        return {"id": aid, "kind": "feature", "path": ws.rel(path), "artifact": read_yaml(path, {})}
    if aid.startswith("ADR-"):
        matches = list((ws.root / "design" / "adr").glob(f"{aid}*")) if (ws.root / "design" / "adr").exists() else []
        if not matches:
            raise OpError(f"unknown ADR {aid}", 2)
        return {"id": aid, "kind": "adr", "path": ws.rel(matches[0]), "text": matches[0].read_text(encoding="utf-8")}
    if aid.startswith("CRT-"):
        for f in ws.critique.rglob("findings.yaml"):
            for finding in read_yaml(f, []) or []:
                if finding.get("id") == aid:
                    return {"id": aid, "kind": "finding", "path": ws.rel(f), "artifact": finding}
        raise OpError(f"unknown finding {aid}", 2)
    rec = get_approval(eng, aid)
    if rec:
        return {"id": aid, "kind": "approval", "artifact": rec}
    for rel in (f"reports/{aid}", f"reports/{aid}.md", aid):
        path = ws.root / rel
        if path.is_file():
            return {"id": aid, "kind": "file", "path": ws.rel(path), "text": path.read_text(encoding="utf-8", errors="replace")}
    raise OpError(f"nothing named {aid}", 2)


@operation("approvals")
def approvals(ws: Workspace) -> dict:
    from .approvals import list_approvals
    return {"approvals": list_approvals(_engine(ws))}


def _decide(ws: Workspace, gate_id: str, status: str, by: str, comment: str, role: str | None, channel: str) -> dict:
    from .approvals import GATES, get_approval, put_approval
    eng = _engine(ws)
    rec = get_approval(eng, gate_id)
    if not rec:
        raise OpError(f"no approval named {gate_id}", 2)
    if rec.get("status") != "pending":
        raise OpError(f"{gate_id} is already {rec.get('status')}")
    sod = eng.cfg.get("access.separation_of_duties", True)
    if sod and rec.get("requested_by") and rec["requested_by"] == by and rec.get("kind") == "release":
        raise OpError("separation of duties: the person who requested a release cannot approve it")
    rec = {**rec, "status": status, "decided_by": by, "decided_role": role or (GATES.get(gate_id) or {}).get("role"),
           "decided_at": __import__("lmk.util", fromlist=["now_iso"]).now_iso(), "comment": comment}
    put_approval(eng, rec)
    event = "human.approval" if status == "approved" else "human.rejection"
    eng.ledger.emit(event, unit=gate_id, actor=_actor(by, channel, rec.get("decided_role")),
                    comment=comment or None, summary=f"{gate_id} {status}", refs=[gate_id])
    eng.checkpoint(f"{gate_id} {status} by {by}")
    return rec


@operation("approve")
def approve(ws: Workspace, gate_id: str, comment: str = "", by: str = "cli-user", role: str | None = None,
            channel: str = "cli") -> dict:
    return _decide(ws, gate_id, "approved", by, comment, role, channel)


@operation("reject")
def reject(ws: Workspace, gate_id: str, reason: str, by: str = "cli-user", role: str | None = None,
           channel: str = "cli") -> dict:
    if not (reason or "").strip():
        raise OpError("reject needs a reason", 2)
    return _decide(ws, gate_id, "rejected", by, reason, role, channel)


@operation("budget")
def budget(ws: Workspace) -> dict:
    eng = _engine(ws)
    if getattr(eng.backend, "read_budget", None):
        stored = eng.backend.read_budget()
    else:
        from .util import read_json
        stored = read_json(ws.lmk / "budget.json", {}) or {}
    cfg_budget = eng.cfg.get("agent_runtime.budget", {}) or {}
    return {"runs_used": eng.state.counter("runs"), "max_runs": eng.cfg.get("agent_runtime.max_agent_runs"),
            "total_usd": stored.get("total_usd", cfg_budget.get("total_usd")),
            "reason": stored.get("reason"), "updated_by": stored.get("updated_by")}


@operation("budget_set")
def budget_set(ws: Workspace, total_usd: float, reason: str, by: str = "cli-user") -> dict:
    if not reason.strip():
        raise OpError("a budget change needs a reason", 2)
    eng = _engine(ws)
    data = {"total_usd": float(total_usd), "reason": reason, "updated_by": by,
            "updated_at": __import__("lmk.util", fromlist=["now_iso"]).now_iso()}
    if getattr(eng.backend, "write_budget", None):
        eng.backend.write_budget(data)
    else:
        from .util import write_json
        write_json(ws.lmk / "budget.json", data)
    eng.ledger.emit("human.budget_change", actor=_actor(by, "cli", "approver:budget"), comment=reason,
                    summary=f"budget set to {total_usd}")
    return budget(ws)


@operation("migrate")
def migrate(ws: Workspace, state_db: str, workspace_repo: str | None = None, force: bool = False) -> dict:
    """Import a local engagement's state and events into Postgres and point the config at the shared backend."""
    from .backend import FileBackend
    from .config import Config
    from .pgbackend import PostgresBackend
    from .secret_refs import resolve_secret
    from .util import read_yaml
    import yaml
    cfg = Config.load(ws.config_file)
    if cfg.get("deployment.workflow_backend", "git-local") != "git-local":
        raise OpError("this workspace is not on the git-local backend", 2)
    dsn = resolve_secret(state_db) if state_db.startswith(("env://", "vault://")) else state_db
    if not dsn:
        raise OpError("migrate needs a Postgres connection URL or env://NAME", 2)
    engagement = cfg.get("engagement.name", "engagement")
    dest = PostgresBackend(dsn, engagement)
    existing = dest.read_events()
    if existing and not force:
        raise OpError(f"engagement {engagement} already has events in Postgres (pass force to replace them)")
    src = FileBackend(ws)
    approvals = []
    adir = ws.root / "approvals"
    if adir.is_dir():
        for f in sorted(adir.glob("*.yaml")):
            rec = read_yaml(f, {}) or {}
            if rec.get("id"):
                approvals.append(rec)
    dest.import_snapshot(src.read_state(), src.read_events(), approvals)
    raw = read_yaml(ws.config_file, {}) or {}
    raw.setdefault("deployment", {})
    raw["deployment"]["mode"] = "self-hosted"
    raw["deployment"]["workflow_backend"] = "postgres"
    raw["deployment"]["state_db"] = state_db
    if workspace_repo:
        raw["deployment"]["workspace_repo"] = workspace_repo
    ws.config_file.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    pushed = False
    if workspace_repo:
        from .githost import make_git_host, workspace_remote
        git = WorkspaceGit(ws.root)
        git.checkpoint("lmk migrate: point config at Postgres")
        url, token = workspace_remote(Config.load(ws.config_file))
        git.push(make_git_host(Config.load(ws.config_file)).authenticated_url(url or workspace_repo, token))
        pushed = True
    return {"engagement": engagement, "events": len(src.read_events()), "phases": len(src.read_state().get("phases") or {}),
            "approvals": len(approvals), "pushed": pushed, "state_db": state_db}
