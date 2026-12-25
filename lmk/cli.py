"""`lmk` command line. Parses arguments, calls the operations layer (`lmk.ops`) and prints the results."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time

from . import __version__, ops
from .ops import CONFIG_TEMPLATE, OpError  # noqa: F401  (CONFIG_TEMPLATE is part of the CLI's public surface)
from .util import read_yaml, truncate
from .workspace import Workspace, WorkspaceError

# CLI command -> the operations it calls; tests check that every operation is reachable from the CLI.
COMMAND_OPS = {
    "init": ["init"], "doctor": ["doctor", "doctor_smoke"], "run": ["run"], "stop": ["stop"], "status": ["status"], "watch": ["events"],
    "logs": ["logs"], "questions": ["questions"], "answer": ["answer"], "retry": ["retry"], "reopen": ["reopen"],
    "e2e": ["e2e_prod_setup", "e2e_run"], "env": ["env"],
    "inbox": ["inbox"], "show": ["show"], "approvals": ["approvals"], "approve": ["approve"], "reject": ["reject"],
    "budget": ["budget", "budget_set"], "migrate": ["migrate"],
    "login": [], "logout": [], "context": [],
}


def _ts(iso: str) -> str:
    try:
        return dt.datetime.fromisoformat(iso).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return iso[11:19]


def _ws(args) -> Workspace:
    return Workspace(args.workspace) if getattr(args, "workspace", None) else Workspace.find()


def _fmt_event(e: dict) -> str:
    unit = e.get("unit") or ""
    role = e.get("agent_role") or ""
    rt = (e.get("runtime") or {}).get("provider") or ""
    who = f"{role}@{rt}" if role and rt else role
    tool = (e.get("tool") or {}).get("name")
    summ = e.get("summary") or (f"tool {tool} {(e['tool'].get('status'))}" if tool else (e.get("status") or ""))
    flag = " [NEEDS YOU]" if e.get("needs_human") else ""
    return f"{_ts(e['ts'])}  {e['type']:<16} {unit:<28} {who:<30} {truncate(summ, 110)}{flag}"


# ------------------------------------------------------------------------------------------------- init / doctor
def cmd_init(args) -> int:
    res = ops.init(args.app_path, args.workspace_dir, args.name, args.repo_id, args.runtime, args.critic, args.snapshot, args.force)
    print(f"workspace created: {res['workspace']}")
    print(f"  source (read-only): {res['source']}")
    print(f"  producer runtime: {res['producer']}   critic runtime: {res['critic']}")
    print("next: `lmk doctor`, then `lmk run --until P1 --detach` (or just `lmk run`) from inside the workspace,")
    print(f"      e.g. cd \"{res['workspace']}\"  (or pass --workspace / set LMK_WORKSPACE)")
    return 0


def cmd_doctor(args) -> int:
    ws = _ws(args)
    res = ops.doctor(ws)
    print(f"workspace : {res['workspace']}")
    print(f"engagement: {res['engagement']}")
    for r in res["repos"]:
        print(f"repo      : {r['id']} -> {r['path']}  [{'ok' if r['exists'] else 'MISSING'}]")
    print(f"git       : {res['git'] or 'NOT FOUND'}")
    for r in res["runtimes"]:
        print(f"{r['kind']:<9} : {r['name']:<8} [{'ok' if r['available'] else 'UNAVAILABLE'}] {r['detail']}")
    ok = res["ok"]
    if args.smoke and ok:
        for kind in ("producer", "critic"):
            r = ops.doctor_smoke(ws, kind)
            print(f"smoke {kind:<8}: {'PASS' if r['ok'] else 'FAIL ' + '; '.join(r['errors'])} ({r['seconds']}s)")
            ok &= r["ok"]
    return 0 if ok else 1


# ------------------------------------------------------------------------------------------------- run / stop
def _remote():
    from . import remote
    ctx = remote.active()
    if not ctx:
        return None
    return remote.Remote(ctx["url"], ctx["engagement"])


def cmd_run(args) -> int:
    client = None if args.workspace or args.foreground else _remote()
    if client and not _local_workspace(args):
        res = client.run(args.until, args.only)
        print(f"queued job {res.get('job_id')} on the orchestrator. Follow with `lmk watch`.")
        return 0
    ws = _ws(args)
    if args.detach and not args.foreground:
        res = ops.start_run(ws, until=args.until, only=args.only)
        if res.get("queued"):
            print(f"queued job {res['job_id']} for the orchestrator (pid {res['pid']}). Follow with `lmk watch`.")
            print(f"log: {res['log']}")
            return 0
        print(f"started in the background (pid {res['pid']}). Follow with `lmk watch`, check with `lmk status`, stop with `lmk stop`.")
        print(f"log: {res['log']}")
        return 0
    code = ops.run_here(ws, until=args.until, only=args.only)
    print(f"finished with exit code {code}")
    return code


def cmd_stop(args) -> int:
    client = None if _local_workspace(args) else _remote()
    res = client.stop(args.now) if client else ops.stop(_ws(args), now=args.now)
    if not res["was_running"]:
        print("no active run")
    elif res["killed"]:
        print("run killed; interrupted units keep their valid artifacts and resume at their critique loop on the next `lmk run`")
    else:
        print("stop requested: the run finishes in-flight agents, then halts (use --now to kill immediately)")
    return 0


# ------------------------------------------------------------------------------------------------- status / watch / logs
def cmd_status(args) -> int:
    client = None if _local_workspace(args) else _remote()
    res = client.status() if client else ops.status(_ws(args))
    if args.json:
        print(json.dumps(res, indent=2))
        return 0
    print(f"Engagement {res['engagement']}   workspace {res['workspace']}")
    print(f"Runtimes: producer={res['runtimes']['producer']}  critic={res['runtimes']['critic']}   "
          f"agent runs used: {res['runs_used']}/{res['max_runs']}")
    print(f"Run: {'RUNNING (pid %d)' % res['pid'] if res['running'] else 'not running'}")
    for p in res["phases"]:
        print(f"\n{p['id']:<18} {p['status']:<8} {p['description']}" + (f"  - {p['detail']}" if p["status"] in ("failed", "halted", "waiting") else ""))
        for u in p["units"]:
            extra = [f"{k}={u[k]}" for k in ("critique", "rounds", "open_findings", "confidence", "rules", "scenarios", "parity")
                     if u.get(k) is not None]
            line = f"   {u['id']:<34} {u['status']:<8} " + " ".join(extra)
            if u.get("summary") and args.verbose:
                line += f"  {u['summary']}"
            if u["status"] == "failed":
                line += f"  ERROR: {u.get('error', '')}"
            print(line)
    if res["active_runs"]:
        print("\nAgent runs in flight:")
        for r in res["active_runs"]:
            print(f"   {r['id']}  {r['role']:<20} {r['unit']:<28} {r['age_s']}s  {truncate(r['last'], 70)}")
    if res["needs_attention"]:
        print("\nNeeds attention:")
        for e in res["needs_attention"]:
            print("   " + _fmt_event(e))
    print("\nRecent events:")
    for e in res["recent_events"]:
        print("   " + _fmt_event(e))
    return 0


def cmd_watch(args) -> int:
    client = None if _local_workspace(args) else _remote()
    if client:
        seen = 0 if args.all else client.events()["next"]
        print("watching (Ctrl+C to stop watching)...")
        try:
            while True:
                res = client.events(seen)
                for e in res["events"]:
                    if e["type"] in ("run.tool_call", "run.message") and not args.verbose:
                        continue
                    print(_fmt_event(e), flush=True)
                seen = res["next"]
                if not res["running"] and not res["events"]:
                    time.sleep(args.interval)
                    if not client.events(seen)["running"]:
                        print("no active run.")
                        return 0
                time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0
    ws = _ws(args)
    seen = 0 if args.all else ops.events(ws)["next"]
    print("watching (Ctrl+C to stop watching; a background run keeps going)...")
    idle_since = None
    try:
        while True:
            res = ops.events(ws, start=seen)
            for e in res["events"]:
                if e["type"] in ("run.tool_call", "run.message") and not args.verbose:
                    continue
                print(_fmt_event(e), flush=True)
            seen = res["next"]
            if not res["running"]:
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
    client = None if _local_workspace(args) else _remote()
    res = client.logs(args.run_id, args.lines) if client else ops.logs(_ws(args), args.run_id, args.lines)
    if not res["run"]:
        print("no runs yet")
        return 0
    if (res["command"] or "").strip():
        print(f"--- command.txt\n{truncate(res['command'], 1500)}")
    if (res["stderr"] or "").strip():
        print(f"--- stderr.log\n{res['stderr'][-2000:]}")
    print(f"--- {res['run']}: {res['transcript']}")
    for line in res["lines"]:
        print(truncate(line, 240))
    return 0


# ------------------------------------------------------------------------------------------------- questions
def cmd_questions(args) -> int:
    client = None if _local_workspace(args) else _remote()
    res = client.questions() if client else ops.questions(_ws(args))
    if not res["questions"]:
        print("no questions yet (run P4)")
        return 0
    for q in res["questions"]:
        ans = f" -> {q['answer']['option']}" if q.get("answer") else ""
        print(f"{q['id']:<6} {q['status']:<17} {q['impact']:<8} {q['category']:<22} {truncate(q['question'], 90)}{ans}")
    print(f"\npack: {res['pack']}")
    return 0


def cmd_answer(args) -> int:
    if args.file:
        items = [{"id": str(x["id"]), "option": str(x.get("option", "")), "comment": str(x.get("comment", ""))}
                 for x in (read_yaml(args.file, []) or []) if x.get("option")]
    elif args.qid and args.option:
        items = [{"id": args.qid, "option": args.option, "comment": args.comment or ""}]
    else:
        print("usage: lmk answer Q-1 --option A [--comment ...]   or   lmk answer --file questions/packs/answers.yaml")
        return 2
    client = None if _local_workspace(args) else _remote()
    res = client.answer(items) if client else ops.answer(_ws(args), items, args.by)
    for r in res["recorded"]:
        print(f"{r['id']}: recorded option {r['option']} ({r['status']})")
    if res["stale_features"]:
        print(f"features marked stale: {', '.join(res['stale_features'])}. Run `lmk run` to re-derive them with the SME answers.")
    return 0


# ------------------------------------------------------------------------------------------------- retry / reopen
def cmd_retry(args) -> int:
    client = None if _local_workspace(args) else _remote()
    res = client.retry(args.phase, args.unit) if client else ops.retry(_ws(args), args.phase, args.unit)
    print(f"{res['phase']}: {', '.join(res['targets']) or 'phase'} reset to pending")
    return 0


def cmd_reopen(args) -> int:
    client = None if _local_workspace(args) else _remote()
    res = client.reopen(args.phase, args.unit) if client else ops.reopen(_ws(args), args.phase, args.unit)
    print(f"{res['phase']}: reopened {', '.join(res['reopened']) or 'nothing (no escalated units)'}; work and findings kept")
    return 0


# ------------------------------------------------------------------------------------------------- e2e / env
def cmd_e2e(args) -> int:
    ws = _ws(args)
    if args.action == "prod-setup":
        print(f"production test building ready: id {ops.e2e_prod_setup(ws)['building_id']} (flows are pinned to it)")
        return 0
    if not args.group:
        print("usage: lmk e2e run <group> [--system legacy-local|legacy-prod|target]", file=sys.stderr)
        return 2
    res = ops.e2e_run(ws, args.group, args.system)
    for r in res["results"]:
        print(("PASS " if r["ok"] else "skip " if r["ok"] is None else "FAIL ") + (r["failure"] or r["id"]))
    return 0 if res["ok"] else 1


def cmd_env(args) -> int:
    res = ops.env(_ws(args), args.action, args.target)
    if res["action"] == "down":
        print("stopped the legacy and target servers and removed the database container")
        return 0
    db = res["database"]
    print(f"database  {db['name']}: {'running' if db['running'] else 'stopped'} on 127.0.0.1:{db['port']} (synthetic data only)")
    for s in res["servers"]:
        print(f"{s['name']:<9} {'up' if s['up'] else 'down':<5} {s['url']}   log: {s['log']}")
    print(f"test tokens: {res['tokens']} (send as 'Authorization: Bearer <token>')")
    return 0


def _local_workspace(args) -> bool:
    if getattr(args, "workspace", None):
        return True
    try:
        Workspace.find()
        return True
    except WorkspaceError:
        return False


def cmd_inbox(args) -> int:
    client = None if _local_workspace(args) else _remote()
    res = client.inbox() if client else ops.inbox(_ws(args))
    if not res["items"]:
        print("nothing waiting")
        return 0
    for item in res["items"]:
        print(f"{item['kind']:<10} {item['id']:<22} {item.get('role') or '':<22} {truncate(item.get('summary') or '', 80)}")
    return 0


def cmd_show(args) -> int:
    client = None if _local_workspace(args) else _remote()
    res = client.show(args.id) if client else ops.show(_ws(args), args.id)
    if res.get("text"):
        print(res["text"])
    else:
        print(json.dumps(res.get("artifact"), indent=2, ensure_ascii=False))
    return 0


def cmd_approvals(args) -> int:
    client = None if _local_workspace(args) else _remote()
    res = client.approvals() if client else ops.approvals(_ws(args))
    if not res["approvals"]:
        print("no approvals")
        return 0
    for rec in res["approvals"]:
        print(f"{rec['id']:<20} {rec['status']:<10} {rec.get('title', '')}")
    return 0


def cmd_approve(args) -> int:
    client = None if _local_workspace(args) else _remote()
    rec = client.approve(args.gate, args.comment or "") if client else ops.approve(_ws(args), args.gate, args.comment or "", args.by)
    print(f"{rec['id']}: approved")
    return 0


def cmd_reject(args) -> int:
    client = None if _local_workspace(args) else _remote()
    rec = client.reject(args.gate, args.reason) if client else ops.reject(_ws(args), args.gate, args.reason, args.by)
    print(f"{rec['id']}: rejected")
    return 0


def cmd_budget(args) -> int:
    if args.budget_cmd == "set":
        res = ops.budget_set(_ws(args), args.total, args.reason, args.by)
    else:
        client = None if _local_workspace(args) else _remote()
        res = client.budget() if client else ops.budget(_ws(args))
    print(f"agent runs: {res['runs_used']}/{res['max_runs']}")
    if res.get("total_usd") is not None:
        print(f"budget: {res['total_usd']} USD" + (f" ({res['reason']})" if res.get("reason") else ""))
    return 0


def cmd_migrate(args) -> int:
    res = ops.migrate(_ws(args), args.state_db, args.workspace_repo, args.force)
    print(f"migrated {res['engagement']}: {res['events']} events, {res['phases']} phases, {res['approvals']} approvals")
    if res["pushed"]:
        print("workspace pushed to the git remote")
    print("start the orchestrator with `python -m lmk.orchestrator --workspace <dir>`")
    return 0


def cmd_login(args) -> int:
    from . import oidc, remote
    client = remote.Remote(args.url, engagement="")
    meta = client.meta()
    issuer, client_id = meta.get("issuer"), meta.get("client_id")
    if not issuer or not client_id:
        raise OpError("the Control API is not configured for OIDC device-code sign-in", 2)
    started = oidc.device_start(issuer, client_id)
    print(f"Open {started.get('verification_uri_complete') or started.get('verification_uri')} and enter code {started.get('user_code')}")
    tokens = oidc.device_poll(issuer, client_id, started["device_code"], int(started.get("interval") or 5))
    remote.save_token(tokens["access_token"])
    ctx = remote.load_context()
    ctx.setdefault("servers", {})
    name = args.name or meta.get("engagement") or "default"
    ctx["servers"][name] = {"url": args.url.rstrip("/"), "engagement": meta.get("engagement")}
    ctx["current"] = name
    remote.save_context(ctx)
    print(f"signed in; context {name} -> {args.url}")
    return 0


def cmd_logout(args) -> int:
    from . import remote
    remote.clear_token()
    print("signed out")
    return 0


def cmd_context(args) -> int:
    from . import remote
    ctx = remote.load_context()
    if args.context_cmd == "use":
        if args.name not in (ctx.get("servers") or {}):
            raise OpError(f"unknown context {args.name}; sign in with `lmk login` first", 2)
        ctx["current"] = args.name
        remote.save_context(ctx)
        print(f"using {args.name}")
        return 0
    current = ctx.get("current")
    for name, server in (ctx.get("servers") or {}).items():
        mark = "*" if name == current else " "
        print(f"{mark} {name:<24} {server.get('engagement')}  {server.get('url')}")
    if not ctx.get("servers"):
        print("no contexts; run `lmk login <url>`")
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

    s = sub.add_parser("inbox", help="items waiting on a person"); s.set_defaults(fn=cmd_inbox)
    s = sub.add_parser("show", help="show one artifact"); s.add_argument("id"); s.set_defaults(fn=cmd_show)
    s = sub.add_parser("approvals", help="list approval gates"); s.set_defaults(fn=cmd_approvals)
    s = sub.add_parser("approve", help="approve a gate"); s.add_argument("gate"); s.add_argument("--comment"); s.add_argument("--by", default="cli-user")
    s.set_defaults(fn=cmd_approve)
    s = sub.add_parser("reject", help="reject a gate"); s.add_argument("gate"); s.add_argument("--reason", required=True); s.add_argument("--by", default="cli-user")
    s.set_defaults(fn=cmd_reject)
    s = sub.add_parser("budget", help="show the budget, or set it")
    b = s.add_subparsers(dest="budget_cmd")
    st = b.add_parser("set"); st.add_argument("--total", type=float, required=True); st.add_argument("--reason", required=True); st.add_argument("--by", default="cli-user")
    s.set_defaults(fn=cmd_budget, budget_cmd=None)
    s = sub.add_parser("migrate", help="import a local engagement into Postgres")
    s.add_argument("--state-db", required=True, help="Postgres URL or env://NAME"); s.add_argument("--workspace-repo")
    s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_migrate)
    s = sub.add_parser("login", help="sign in to a Control API with the device-code flow")
    s.add_argument("url"); s.add_argument("--name"); s.set_defaults(fn=cmd_login)
    s = sub.add_parser("logout", help="forget the stored sign-in token"); s.set_defaults(fn=cmd_logout)
    s = sub.add_parser("context", help="list contexts, or select one")
    c = s.add_subparsers(dest="context_cmd")
    u = c.add_parser("use"); u.add_argument("name")
    s.set_defaults(fn=cmd_context, context_cmd=None)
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
    except OpError as exc:
        print(f"error: {exc}", file=sys.stderr if args.cmd == "e2e" else sys.stdout)
        return exc.code
