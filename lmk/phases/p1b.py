"""P1b - Readiness: a local, secret-free test environment for the legacy app (database, synthetic data, tokens, running server)."""
from __future__ import annotations

import datetime as dt
import json

from ..engine import AgentSpec, Engine
from ..env import EnvError, ParityLab, make_lab
from ..parity import FIXTURE_SQL, FIXTURE_TOKENS, call, load_tokens, render_fixture_sql, validate_tokens
from ..prompts import fixture_task
from ..util import atomic_write_text
from .common import P1B, features_for, slice_endpoints

GITIGNORE_LINES = ["env/", "target/*/target/", ".lmk/env/"]


def ensure_gitignore(eng: Engine) -> None:
    gi = eng.ws.root / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    missing = [line for line in GITIGNORE_LINES if line not in text.splitlines()]
    if missing:
        atomic_write_text(gi, text.rstrip("\n") + "\n" + "\n".join(missing) + "\n")


def endpoint_lines(eps: list[dict]) -> str:
    def what(e: dict) -> str:
        if e["kind"] == "http_endpoint":
            return f"{e.get('method', 'GET')} {e['route']}"
        if e["kind"] == "ui_route":
            return f"page {e['route']}"
        return e["kind"].replace("_", " ") + (f" {e['route']}" if e.get("route") else "")
    return "\n".join(f"  - `{e['id']}` {what(e)} (file `{e['file']}`)" for e in eps)


def load_dataset(eng: Engine, env: ParityLab) -> list[str]:
    """Stop the legacy server, rebuild the database from migrations + fixtures, start it again. Returns problems."""
    legacy = env.legacy()
    legacy.stop()
    try:
        sql = render_fixture_sql(eng.ws.root)
    except ValueError as exc:
        return [str(exc)]
    problems = env.db.build(env.migrations(), sql)
    if problems:
        return problems
    try:
        legacy.start()
    except EnvError as exc:
        return [f"the legacy app did not start on the new dataset: {exc}"]
    return []


def smoke(eng: Engine, env: ParityLab) -> tuple[list[str], list[dict]]:
    identity = eng.cfg.get("environment.legacy.identity_path", "/")
    tokens = load_tokens(eng.ws.root)
    problems, rows = [], []
    for name, t in tokens.items():
        r = call(env.legacy().base_url, {"request": {"method": "GET", "path": identity, "auth": name}}, tokens)
        rows.append({"token": name, "describes": t.get("describes", ""), "expected": t.get("expect_me"), "actual": r["status"],
                     "body": json.dumps(r["body"])[:160]})
        if r["status"] != t.get("expect_me"):
            problems.append(f"token '{name}' ({t.get('describes', '')}): GET {identity} returned {r['status']} but expect_me is "
                            f"{t.get('expect_me')}; response: {json.dumps(r['body'])[:200]}")
    return problems, rows


def run(eng: Engine) -> None:
    env = make_lab(eng)
    ensure_gitignore(eng)

    eng.unit_started(P1B, "database")
    env.db.up()
    eng.unit_done(P1B, "database", summary=f"throwaway PostgreSQL container {env.db.name} on port {env.db.port} (tmpfs)")

    eng.unit_started(P1B, "legacy-build")
    note = env.prepare_legacy()
    eng.unit_done(P1B, "legacy-build", summary=f"legacy app {env.repo_id}: {note}")

    eps = slice_endpoints(eng)
    feats = [f["id"] for f in features_for(eng, {e["id"] for e in eps})]
    smoke_rows: list[dict] = []
    if eng.state.unit(P1B, "fixtures").get("status") != "done" or not (eng.ws.root / FIXTURE_SQL).exists():
        eng.unit_started(P1B, "fixtures")
        migs = [eng.ws.rel(m) for m in env.migrations()]
        leg_env = env.legacy_env(env.legacy().port)
        notes = ", ".join(f"{k}={v}" for k, v in leg_env.items() if k in (eng.cfg.get("environment.legacy.prompt_env", []) or []))

        def validate() -> list[str]:
            errs = validate_tokens(eng.ws.root)
            if errs:
                return errs
            errs = load_dataset(eng, env)
            if errs:
                return errs
            errs, rows = smoke(eng, env)
            smoke_rows[:] = rows
            return errs

        res = eng.run_agent(AgentSpec(
            role="fixture-author", kind="producer", phase=P1B, unit="fixtures", outputs=[FIXTURE_SQL, FIXTURE_TOKENS],
            validate=validate, retries=int(eng.cfg.get("environment.fixture_attempts", 3)) - 1,
            prompt=fixture_task(env.repo_id, migs, endpoint_lines(eps), [f"model/features/{f}.yaml" for f in feats],
                                dt.date.today().isoformat(), FIXTURE_SQL, FIXTURE_TOKENS,
                                eng.cfg.get("environment.legacy.identity_path", "/"), notes or "defaults")))
        if not res.ok:
            raise RuntimeError("fixture author could not produce a dataset that loads and authenticates: " + "; ".join(res.errors)[:300])
        eng.unit_done(P1B, "fixtures", summary=f"synthetic dataset + {len(load_tokens(eng.ws.root))} test tokens verified against the running legacy app")
    else:
        problems = load_dataset(eng, env)
        if problems:
            raise RuntimeError("; ".join(problems))
        _, smoke_rows = smoke(eng, env)

    lines = ["# Readiness report", "", f"- Database: `{env.db.name}` (PostgreSQL, tmpfs, port {env.db.port}) - synthetic data only.",
             f"- Legacy app: `{env.repo_id}` at commit `{env.legacy_commit()[:12]}`, running on {env.legacy().base_url}.",
             f"- Dataset: `{FIXTURE_SQL}`, tokens: `{FIXTURE_TOKENS}`.", "", "## Token smoke test", "",
             "| Token | Describes | Expected | Actual |", "|---|---|---|---|"]
    lines += [f"| {r['token']} | {r['describes']} | {r['expected']} | {r['actual']} |" for r in smoke_rows]
    atomic_write_text(eng.ws.root / "reports" / "readiness.md", "\n".join(lines) + "\n")
    eng.checkpoint("P1b readiness: synthetic dataset and local legacy environment")
