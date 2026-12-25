"""One orchestrator process per engagement (docs/14 §11.2): holds the lease, claims jobs, runs the pipeline."""
from __future__ import annotations

import os
import threading
import time
from typing import Callable

from .backend import BackendError
from .engine import Engine
from .ops import OpError
from .pipeline import run_pipeline
from .workspace import Workspace

LEASE_TTL_S = 45
RENEW_EVERY_S = 10


class OrchestratorError(RuntimeError):
    pass


def _pg(eng: Engine):
    if eng.backend.name != "postgres":
        raise OrchestratorError("the orchestrator service needs deployment.workflow_backend: postgres")
    return eng.backend


def run_job(eng: Engine, payload: dict, echo: Callable[[str], None] = print) -> dict:
    until, only = payload.get("until"), payload.get("only")
    eng.backend.set_runner(os.getpid())
    try:
        code = run_pipeline(eng, until=until, only=only, echo=echo)
        return {"exit": code}
    finally:
        eng.backend.clear_runner()


def serve(ws: Workspace, idle_s: float | None = None, echo: Callable[[str], None] = print,
          registry=None, stop: threading.Event | None = None) -> int:
    """Hold the lease and process jobs until `stop` is set, or until idle for `idle_s` seconds (tests)."""
    eng = Engine(ws, registry=registry)
    backend = _pg(eng)
    if not backend.acquire_lease(LEASE_TTL_S):
        holder = backend.lease_holder(LEASE_TTL_S) or {}
        raise OrchestratorError(f"another orchestrator holds the lease for {eng.engagement} "
                                f"(host {holder.get('host')}, pid {holder.get('pid')})")
    echo(f"orchestrator: lease acquired for {eng.engagement} (pid {os.getpid()})")
    last_renew = time.monotonic()
    last_work = time.monotonic()
    try:
        backend.requeue_stale_jobs(LEASE_TTL_S)
        while stop is None or not stop.is_set():
            if time.monotonic() - last_renew >= RENEW_EVERY_S:
                if not backend.renew_lease():
                    raise OrchestratorError("lost the engagement lease")
                last_renew = time.monotonic()
            job = backend.claim_job()
            if job is None:
                if idle_s is not None and time.monotonic() - last_work >= idle_s:
                    echo("orchestrator: idle, exiting")
                    return 0
                time.sleep(0.2)
                continue
            last_work = time.monotonic()
            echo(f"orchestrator: job {job['id']} {job['kind']}")
            try:
                if job["kind"] == "run":
                    result = run_job(eng, job.get("payload") or {}, echo=echo)
                    backend.finish_job(job["id"], result=result)
                elif job["kind"] == "stop":
                    backend.request_stop()
                    backend.finish_job(job["id"], result={"stopped": True})
                else:
                    backend.finish_job(job["id"], error=f"unknown job kind {job['kind']}")
            except Exception as exc:  # noqa: BLE001
                backend.finish_job(job["id"], error=str(exc)[:400])
                echo(f"orchestrator: job {job['id']} failed: {exc}")
        return 0
    finally:
        backend.release_lease()


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="lmk-orchestrator", description="Drive one engagement from Postgres")
    p.add_argument("--workspace", "-w", required=True)
    p.add_argument("--idle", type=float, default=None, help="exit after this many idle seconds (omit to run until killed)")
    args = p.parse_args(argv)
    try:
        return serve(Workspace(args.workspace), idle_s=args.idle)
    except (OrchestratorError, BackendError, OpError) as exc:
        print(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
