"""`lmk` command line (local mode)."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .config import Config
from .engine import AgentSpec, Engine
from .gitops import WorkspaceGit
from .ledger import Ledger
from .pipeline import EXIT, PHASES, phase_ids, resolve_phase, run_pipeline
from .state import State
from .util import dump_yaml, kill_pid, pid_alive, read_yaml, truncate
from .workspace import Workspace, WorkspaceError

CONFIG_TEMPLATE = """\
# LMK engagement configuration (local mode). Full reference: kit.config.example.yaml in the kit repository.
engagement:
  name: {name}
  kit_version: "{version}"
  autonomy: L3-autonomous

deployment:
  mode: local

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


def _ts(iso: str) -> str:
    try:
        return dt.datetime.fromisoformat(iso).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return iso[11:19]


def _load(args) -> tuple[Workspace, Engine]:
    ws = Workspace(args.workspace) if getattr(args, "workspace", None) else Workspace.find()
    return ws, Engine(ws)


def _fmt_event(e: dict) -> str:
    unit = e.get("unit") or ""
    role = e.get("agent_role") or ""
    rt = (e.get("runtime") or {}).get("provider") or ""
    who = f"{role}@{rt}" if role and rt else role
    tool = (e.get("tool") or {}).get("name")
    summ = e.get("summary") or (f"tool {tool} {(e['tool'].get('status'))}" if tool else (e.get("status") or ""))
    flag = " [NEEDS YOU]" if e.get("needs_human") else ""
    return f"{_ts(e['ts'])}  {e['type']:<16} {unit:<28} {who:<30} {truncate(summ, 110)}{flag}"


# ------------------------------------------------------------------------------------------------- init
def cmd_init(args) -> int:
    app = Path(args.app_path).expanduser().resolve()
    if not app.is_dir():
        print(f"error: app path does not exist: {app}")
        return 2
    ws_root = Path(args.workspace_dir).expanduser().resolve() if args.workspace_dir else Path.home() / "lmk-workspaces" / (args.name or app.name)
    if ws_root == app or app in ws_root.parents:
        print("error: the workspace must be outside the application folder (the app stays read-only)")
        return 2
    if (ws_root / "kit.config.yaml").exists() and not args.force:
        print(f"error: {ws_root} already contains a workspace (use --force to overwrite the config)")
        return 2
    name = args.name or app.name
    ws = Workspace(ws_root)
    ws.ensure_layout()
    for extra in (ws.root / "reports", ws.root / "evidence" / "packs"):
        extra.mkdir(parents=True, exist_ok=True)
    (ws.root / "kit.config.yaml").write_text(CONFIG_TEMPLATE.format(
        name=name, version=__version__, provider=args.runtime, critic=args.critic, repo_id=args.repo_id or name,
        path=str(app).replace("'", "''"), snapshot=args.snapshot), encoding="utf-8", newline="\n")
    WorkspaceGit(ws.root).init()
    print(f"workspace created: {ws.root}")
    print(f"  source (read-only): {app}")
    print(f"  producer runtime: {args.runtime}   critic runtime: {args.critic}")
    print("next: `lmk doctor`, then `lmk run --until P1 --detach` (or just `lmk run`) from inside the workspace,")
    print(f"      e.g. cd \"{ws.root}\"  (or pass --workspace / set LMK_WORKSPACE)")
    return 0


# ------------------------------------------------------------------------------------------------- doctor
def cmd_doctor(args) -> int:
    ws, eng = _load(args)
    ok = True
    print(f"workspace : {ws.root}")
    print(f"engagement: {eng.engagement}")
    for repo in eng.cfg.repos:
        exists = Path(repo["path"]).expanduser().is_dir()
        ok &= exists
        print(f"repo      : {repo['id']} -> {repo['path']}  [{'ok' if exists else 'MISSING'}]")
    g = subprocess.run(["git", "--version"], capture_output=True, text=True)
    print(f"git       : {g.stdout.strip() or 'NOT FOUND'}")
    ok &= g.returncode == 0
    for kind in ("producer", "critic"):
        name, adapter = eng.adapter_for(kind)
        avail, detail = adapter.available()
        ok &= avail
        print(f"{kind:<9} : {name:<8} [{'ok' if avail else 'UNAVAILABLE'}] {detail}")
    if args.smoke and ok:
        for kind in ("producer", "critic"):
            name, _ = eng.adapter_for(kind)
            out = f".lmk/smoke/{kind}-{name}.txt"
            (ws.root / ".lmk" / "smoke").mkdir(parents=True, exist_ok=True)
            started = time.time()
            res = eng.run_agent(AgentSpec(role="doctor", kind=kind, phase="doctor", unit=kind, outputs=[out],
                                          prompt=f"Smoke test. Create the file `{out}` containing exactly the text OK and nothing else."))
            print(f"smoke {kind:<8}: {'PASS' if res.ok else 'FAIL ' + '; '.join(res.errors)} ({time.time() - started:.0f}s)")
            ok &= res.ok
    return 0 if ok else 1


# ------------------------------------------------------------------------------------------------- run / stop
def _running_pid(ws: Workspace) -> int | None:
    if ws.pid_file.exists():
        try:
            pid = int(ws.pid_file.read_text().strip())
        except ValueError:
            return None
        if pid_alive(pid):
            return pid
    return None


def cmd_run(args) -> int:
    ws, eng = _load(args)
    pid = _running_pid(ws)
    if pid and pid != os.getpid():
        print(f"a run is already active (pid {pid}). Use `lmk watch` / `lmk status`, or `lmk stop`.")
        return 1
    if args.detach and not args.foreground:
        cmd = [sys.executable, "-m", "lmk", "--workspace", str(ws.root), "run", "--foreground"]
        if args.until:
            cmd += ["--until", args.until]
        if args.only:
            cmd += ["--only", args.only]
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        log = ws.run_log.open("ab")
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=flags,
                                close_fds=True, cwd=str(ws.root), **({} if os.name == "nt" else {"start_new_session": True}))
        ws.pid_file.write_text(str(proc.pid))
        print(f"started in the background (pid {proc.pid}). Follow with `lmk watch`, check with `lmk status`, stop with `lmk stop`.")
        print(f"log: {ws.run_log}")
        return 0
    ws.pid_file.write_text(str(os.getpid()))
    try:
        code = run_pipeline(eng, until=args.until, only=args.only)
    finally:
        try:
            ws.pid_file.unlink()
        except OSError:
            pass
    print(f"finished with exit code {code}")
    return code


def cmd_stop(args) -> int:
    ws, eng = _load(args)
    pid = _running_pid(ws)
    if not pid:
        print("no active run")
        return 0
    eng.stop_file.parent.mkdir(parents=True, exist_ok=True)
    eng.stop_file.write_text(f"stop requested {time.time()}")
    if args.now:
        kill_pid(pid)
        for _ in range(20):
            if not pid_alive(pid):
                break
            time.sleep(0.5)
        try:
            ws.pid_file.unlink()
        except OSError:
            pass
        st = State(ws)
        for pid_, units in st.data["units"].items():
            for u, v in units.items():
                if v.get("status") == "running":
                    st.set_unit(pid_, u, "interrupted")
        for ph, v in st.data["phases"].items():
            if v.get("status") == "running":
                st.set_phase(ph, "halted", reason="killed")
        eng.ledger.emit("phase.halted", summary="run killed by `lmk stop --now`")
        print("run killed; interrupted units keep their valid artifacts and resume at their critique loop on the next `lmk run`")
    else:
        print("stop requested: the run finishes in-flight agents, then halts (use --now to kill immediately)")
    return 0


# ------------------------------------------------------------------------------------------------- status / watch / logs
def _active_runs(events: list[dict]) -> dict[str, dict]:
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


def cmd_status(args) -> int:
    ws, eng = _load(args)
    st = State(ws)
    events = list(Ledger(ws, eng.engagement).read())
    pid = _running_pid(ws)
    if args.json:
        print(json.dumps({"running": bool(pid), "pid": pid, "state": st.data, "active_runs": list(_active_runs(events).values())}, indent=2))
        return 0
    print(f"Engagement {eng.engagement}   workspace {ws.root}")
    print(f"Runtimes: producer={eng.cfg.get('agent_runtime.provider')}  critic={eng.cfg.get('agent_runtime.critic_provider')}   "
          f"agent runs used: {st.data['counters'].get('runs', 0)}/{eng.cfg.get('agent_runtime.max_agent_runs')}")
    print(f"Run: {'RUNNING (pid %d)' % pid if pid else 'not running'}")
    for pid_, _, desc in PHASES:
        p = st.data["phases"].get(pid_, {"status": "pending"})
        print(f"\n{pid_:<18} {p['status']:<8} {desc}" + (f"  - {p.get('error') or p.get('reason') or p.get('waiting_on') or ''}" if p["status"] in ("failed", "halted", "waiting") else ""))
        for uid, u in st.units(pid_).items():
            extra = []
            for k in ("critique", "rounds", "open_findings", "confidence", "rules", "scenarios", "parity"):
                if u.get(k) is not None:
                    extra.append(f"{k}={u[k]}")
            line = f"   {uid:<34} {u['status']:<8} " + " ".join(extra)
            if u.get("summary") and args.verbose:
                line += f"  {u['summary']}"
            if u["status"] == "failed":
                line += f"  ERROR: {u.get('error', '')}"
            print(line)
    active = _active_runs(events)
    if active:
        print("\nAgent runs in flight:")
        for r in active.values():
            age = int((dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(r["started"])).total_seconds())
            print(f"   {r['id']}  {r['role']:<20} {r['unit']:<28} {age}s  {truncate(r['last'], 70)}")
    last_start = max((i for i, e in enumerate(events) if e["type"] == "phase.started"), default=-1)
    human = [e for e in events[last_start:] if e.get("needs_human")][-5:]  # only attention items since the latest (re)start
    if human:
        print("\nNeeds attention:")
        for e in human:
            print("   " + _fmt_event(e))
    print("\nRecent events:")
    for e in events[-8:]:
        print("   " + _fmt_event(e))
    return 0


def cmd_watch(args) -> int:
    ws, eng = _load(args)
    led = Ledger(ws, eng.engagement)
    seen = 0 if args.all else len(list(led.read()))
    print("watching (Ctrl+C to stop watching; a background run keeps going)...")
    idle_since = None
    try:
        while True:
            events = list(led.read())
            for e in events[seen:]:
                if e["type"] in ("run.tool_call", "run.message") and not args.verbose:
                    continue
                print(_fmt_event(e), flush=True)
            seen = len(events)
            if not _running_pid(ws):
                idle_since = idle_since or time.time()
                if time.time() - idle_since > 3:
                    print("no active run.")
                    return 0
            else:
                idle_since = None
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


def cmd_logs(args) -> int:
    ws, _ = _load(args)
    runs = sorted(p for p in ws.runs_dir.glob("RUN-*") if p.is_dir())
    if not runs:
        print("no runs yet")
        return 0
    run = ws.runs_dir / args.run_id if args.run_id else runs[-1]
    for name in ("command.txt", "stderr.log"):
        f = run / name
        if f.exists() and f.read_text(encoding="utf-8", errors="replace").strip():
            print(f"--- {name}\n{truncate(f.read_text(encoding='utf-8', errors='replace'), 1500) if name == 'command.txt' else f.read_text(encoding='utf-8', errors='replace')[-2000:]}")
    t = run / "transcript.jsonl"
    print(f"--- {run.name}: {t}")
    if t.exists():
        for line in t.read_text(encoding="utf-8", errors="replace").splitlines()[-args.lines:]:
            print(truncate(line, 240))
    return 0


# ------------------------------------------------------------------------------------------------- questions
def cmd_questions(args) -> int:
    from .questions import load_final
    ws, eng = _load(args)
    qs = load_final(eng)["questions"]
    if not qs:
        print("no questions yet (run P4)")
        return 0
    for q in qs:
        ans = f" -> {q['answer']['option']}" if q.get("answer") else ""
        print(f"{q['id']:<6} {q['status']:<17} {q['impact']:<8} {q['category']:<22} {truncate(q['question'], 90)}{ans}")
    print(f"\npack: {ws.root / 'questions' / 'packs' / 'pack-001.md'}")
    return 0


def cmd_answer(args) -> int:
    from .questions import record_answer
    ws, eng = _load(args)
    items = []
    if args.file:
        items = [(str(x["id"]), str(x.get("option", "")), str(x.get("comment", ""))) for x in (read_yaml(args.file, []) or []) if x.get("option")]
    elif args.qid and args.option:
        items = [(args.qid, args.option, args.comment or "")]
    else:
        print("usage: lmk answer Q-1 --option A [--comment ...]   or   lmk answer --file questions/packs/answers.yaml")
        return 2
    stale: set[str] = set()
    for qid, opt, comment in items:
        try:
            res = record_answer(eng, qid, opt, comment, args.by)
        except (KeyError, ValueError) as exc:
            print(f"{qid}: {exc}")
            return 1
        stale.update(res["stale_features"])
        print(f"{qid}: recorded option {opt} ({res['question']['status']})")
    if stale:
        print(f"features marked stale: {', '.join(sorted(stale))}. Run `lmk run` to re-derive them with the SME answers.")
    return 0


def cmd_retry(args) -> int:
    ws, eng = _load(args)
    pid = resolve_phase(args.phase)
    st = eng.state
    units = st.units(pid)
    targets = [args.unit] if args.unit else list(units)
    for u in targets:
        if u in units:
            st.data["units"][pid][u] = {"status": "pending"}  # drop the previous attempt's results (critique, rounds, ...)
            st.save()
            units_dir = ws.critique / pid / u
            if units_dir.exists():  # a retry starts the unit over; the old critique history stays in git
                import shutil
                shutil.rmtree(units_dir)
    st.set_phase(pid, "pending")
    later = phase_ids()[phase_ids().index(pid) + 1:]
    for lp in later:
        if st.phase(lp).get("status") == "done":
            st.set_phase(lp, "pending")
    print(f"{pid}: {', '.join(targets) or 'phase'} reset to pending")
    return 0


def cmd_reopen(args) -> int:
    """Resume finished units with their work and critique history (unlike retry, which starts them over)."""
    ws, eng = _load(args)
    pid = resolve_phase(args.phase)
    st = eng.state
    units = st.units(pid)
    targets = [args.unit] if args.unit else [u for u, d in units.items() if d.get("critique") == "escalated"]
    for u in targets:
        if u not in units:
            print(f"unknown unit {u} in {pid}", file=sys.stderr)
            return 2
        st.data["units"][pid][u]["status"] = "pending"
        st.data["units"][pid][u].pop("amended", None)  # automatic scenario amendment runs once per unit; a reopen allows one more
    st.save()
    st.set_phase(pid, "pending")
    for lp in phase_ids()[phase_ids().index(pid) + 1:]:
        if st.phase(lp).get("status") == "done":
            st.set_phase(lp, "pending")
    print(f"{pid}: reopened {', '.join(targets) or 'nothing (no escalated units)'}; work and findings kept")
    return 0


def cmd_e2e(args) -> int:
    from .e2e import describe_failure, load_flows, run_flows
    from .env import LocalEnv, extend_tool_path
    from .phases import p2e
    ws, eng = _load(args)
    extend_tool_path()
    try:
        if args.action == "prod-setup":
            bid = p2e.prod_setup(eng)
            print(f"production test building ready: id {bid} (flows are pinned to it)")
            return 0
        if not args.group:
            print("usage: lmk e2e run <group> [--system legacy-local|legacy-prod|target]", file=sys.stderr)
            return 2
        env = LocalEnv(eng)
        if args.system == "legacy-prod":
            tgt = p2e.prod_system(eng)
            if tgt is None:
                print(f"error: no production session - {eng.cfg.get('e2e.production.session_file')} is missing", file=sys.stderr)
                return 1
        else:
            base = env.target().base_url if args.system == "target" else env.legacy().base_url
            tgt = p2e.local_system(eng, env, args.system, base)
        flows = load_flows(ws.root, args.group)
        if args.system == "legacy-prod":
            flows = [f for f in flows if p2e.prod_eligible(f, tgt)]
        results = run_flows(tgt, flows, ws.root, ws.root / "parity" / "results" / "screenshots" / args.group / args.system)
        by_id = {f["id"]: f for f in flows}
        for r in results:
            print(("PASS " if r["ok"] else "skip " if r["ok"] is None else "FAIL ") + (r["id"] if r["ok"] or r["ok"] is None else describe_failure(r, by_id[r["id"]])))
        return 0 if all(r["ok"] is not False for r in results) else 1
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1


def cmd_env(args) -> int:
    from .env import EnvError, LocalEnv, extend_tool_path
    from .phases.p1b import load_dataset
    ws, eng = _load(args)
    extend_tool_path()
    env = LocalEnv(eng)
    try:
        if args.action == "down":
            env.down()
            print("stopped the legacy and target servers and removed the database container")
            return 0
        if args.action == "up":
            env.db.up()
            problems = load_dataset(eng, env)
            if problems:
                print("error: " + "; ".join(problems))
                return 1
            if args.target:
                ok, log = env.build_target()
                if not ok:
                    print("target build failed:\n" + log[-2000:])
                    return 1
                env.target().start()
        print(f"database  {env.db.name}: {'running' if env.db.running() else 'stopped'} on 127.0.0.1:{env.db.port} (synthetic data only)")
        for s in (env.legacy(), env.target()):
            print(f"{s.name:<9} {'up' if s.healthy() else 'down':<5} {s.base_url}   log: {ws.rel(s.log)}")
        print("test tokens: parity/fixtures/tokens.yaml (send as 'Authorization: Bearer <token>')")
    except EnvError as exc:
        print(f"error: {exc}")
        return 1
    return 0


# ------------------------------------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lmk", description="Legacy Modernization Kit - local mode")
    p.add_argument("--workspace", "-w", help="workspace directory (default: search upwards from cwd, or $LMK_WORKSPACE)")
    p.add_argument("--version", action="version", version=f"lmk {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="create an engagement workspace for an application")
    s.add_argument("app_path")
    s.add_argument("--workspace-dir", help="where to create it (default: ~/lmk-workspaces/<name>)")
    s.add_argument("--name"); s.add_argument("--repo-id")
    s.add_argument("--runtime", default="copilot", choices=["copilot", "codex", "claude", "manual"])
    s.add_argument("--critic", default="codex", choices=["copilot", "codex", "claude", "manual"])
    s.add_argument("--snapshot", default="head", choices=["head", "working-tree"])
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("doctor", help="check configuration and agent runtimes"); s.add_argument("--smoke", action="store_true", help="run a trivial agent task on each runtime")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("run", help="run the pipeline (resumes where it stopped)")
    s.add_argument("--until", help="stop after this phase (P0, P1, P1b, P2, P3, P4, P5, P6, P7, P8, P9, P11)"); s.add_argument("--only", help="run a single phase")
    s.add_argument("--detach", action="store_true", help="run in the background"); s.add_argument("--foreground", action="store_true", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("stop", help="stop a running pipeline"); s.add_argument("--now", action="store_true")
    s.set_defaults(fn=cmd_stop)
    s = sub.add_parser("status", help="phase/unit status, agents in flight, recent events"); s.add_argument("--json", action="store_true"); s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("watch", help="live event stream"); s.add_argument("--all", action="store_true", help="replay history first")
    s.add_argument("--verbose", "-v", action="store_true", help="include every tool call"); s.add_argument("--interval", type=float, default=1.0)
    s.set_defaults(fn=cmd_watch)
    s = sub.add_parser("logs", help="show an agent run's transcript"); s.add_argument("run_id", nargs="?"); s.add_argument("--lines", type=int, default=30)
    s.set_defaults(fn=cmd_logs)
    s = sub.add_parser("questions", help="list questions"); s.set_defaults(fn=cmd_questions)
    s = sub.add_parser("answer", help="record SME answers")
    s.add_argument("qid", nargs="?"); s.add_argument("--option"); s.add_argument("--comment"); s.add_argument("--by", default="cli-user"); s.add_argument("--file")
    s.set_defaults(fn=cmd_answer)
    s = sub.add_parser("retry", help="reset a phase or unit so it runs again")
    s.add_argument("phase"); s.add_argument("--unit"); s.add_argument("--fresh", action="store_true", help=argparse.SUPPRESS)  # kept for compatibility; retry always starts over
    s.set_defaults(fn=cmd_retry)
    s = sub.add_parser("e2e", help="end-to-end flows: set up the production test building, or run a group's flows on one system")
    s.add_argument("action", choices=["prod-setup", "run"]); s.add_argument("group", nargs="?")
    s.add_argument("--system", default="legacy-local", choices=["legacy-local", "legacy-prod", "target"])
    s.set_defaults(fn=cmd_e2e)
    s = sub.add_parser("reopen", help="resume finished units (default: the escalated ones) keeping their work and findings")
    s.add_argument("phase"); s.add_argument("--unit")
    s.set_defaults(fn=cmd_reopen)
    s = sub.add_parser("env", help="local test environment: database, legacy app, target app")
    s.add_argument("action", choices=["status", "up", "down"]); s.add_argument("--target", action="store_true", help="with up: also build and start the target")
    s.set_defaults(fn=cmd_env)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass
    args = build_parser().parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except WorkspaceError as exc:
        print(f"error: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
