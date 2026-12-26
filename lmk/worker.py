"""Worker entrypoint (docs/14 §4): run one agent task and write a result the dispatcher can collect.

`python -m lmk.worker --spec task.json` is what a Kubernetes Job runs. The same function is called in-process
when `deployment.k8s_mode: local`, so tests and a laptop can exercise the worker without a cluster.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .engine import Engine
from .runtimes.base import RunRequest, RunResult
from .secret_refs import resolve_secret
from .workspace import Workspace


def _headless_env(spec: dict) -> dict:
    """API keys and tokens from the environment or vault refs; interactive laptop sign-in is not used."""
    env = dict(spec.get("env") or {})
    env["LMK_HEADLESS"] = "1"
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "COPILOT_GITHUB_TOKEN", "COPILOT_TOKEN",
                 "GH_TOKEN", "GITHUB_TOKEN"):
        if os.environ.get(name) and name not in env:
            env[name] = os.environ[name]
    for name, ref in (spec.get("secret_refs") or {}).items():
        if ref:
            env[name] = resolve_secret(ref) or ""
    return env


def execute(spec: dict, registry=None) -> dict:
    if spec.get("prompt") and spec.get("prompt_path"):
        prompt = Path(spec["prompt_path"])
        prompt.parent.mkdir(parents=True, exist_ok=True)
        if not prompt.exists():
            prompt.write_text(spec["prompt"], encoding="utf-8")
    ws = Workspace(spec["workspace"])
    eng = Engine(ws, registry=registry)
    _, adapter = eng.adapter_for(spec["kind"])
    run_dir = Path(spec["run_dir"])
    run_dir.mkdir(parents=True, exist_ok=True)
    req = RunRequest(
        run_id=spec["run_id"], role=spec["role"], phase=spec["phase"], unit=spec["unit"],
        prompt_path=Path(spec["prompt_path"]), cwd=Path(spec["cwd"]), run_dir=run_dir,
        timeout_s=int(spec.get("timeout_s") or 1800), model=spec.get("model"), round=int(spec.get("round") or 1),
        stall_s=int(spec.get("stall_s") or 0), effort=spec.get("effort"),
        allow_commands=list(spec.get("allow_commands") or []),
        env=_headless_env(spec), writable_dirs=[Path(p) for p in spec.get("writable_dirs") or []],
    )

    def emit(ev_type: str, **fields):
        eng.ledger.emit(ev_type, runtime={"provider": spec.get("provider"), "run_id": spec["run_id"]},
                        phase=spec["phase"], unit=spec["unit"], agent_role=spec["role"], **fields)

    res = adapter.run(req, emit)
    return {"status": res.status, "exit_code": res.exit_code, "final_text": res.final_text, "usage": res.usage,
            "cost_usd": res.cost_usd, "duration_ms": res.duration_ms, "error": res.error, "raw_status": res.raw_status}


def result_from(data: dict) -> RunResult:
    return RunResult(status=data.get("status") or "error", exit_code=data.get("exit_code"), final_text=data.get("final_text") or "",
                     usage=data.get("usage") or {}, cost_usd=data.get("cost_usd"), duration_ms=int(data.get("duration_ms") or 0),
                     error=data.get("error") or "", raw_status=data.get("raw_status") or "")


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="lmk-worker")
    p.add_argument("--spec", required=True)
    p.add_argument("--result", required=True)
    args = p.parse_args(argv)
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    out = execute(spec)
    Path(args.result).parent.mkdir(parents=True, exist_ok=True)
    Path(args.result).write_text(json.dumps(out), encoding="utf-8")
    return 0 if out["status"] == "finished" else 1


if __name__ == "__main__":
    raise SystemExit(main())
