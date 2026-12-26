"""Control API (docs/14, docs/17): the operations layer over HTTP, with OIDC sign-in, RBAC and audit."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import __version__, ops
from .access import AccessError, require, roles_for
from .config import Config
from .oidc import AuthError, groups_of, validate
from .ops import OpError
from .workspace import Workspace

API_VERSION = "1"


class AnswerBody(BaseModel):
    items: list[dict]
    by: str | None = None


class RunBody(BaseModel):
    until: str | None = None
    only: str | None = None


class StopBody(BaseModel):
    now: bool = False


class DecideBody(BaseModel):
    comment: str = ""
    reason: str = ""


class BudgetBody(BaseModel):
    total_usd: float
    reason: str


class RetryBody(BaseModel):
    phase: str | None = None
    unit: str | None = None


class SearchBody(BaseModel):
    query: str


class ProvideBody(BaseModel):
    fields: dict = Field(default_factory=dict)
    from_vault: str | None = None


class Server:
    def __init__(self, workspace: Path, service_tokens: dict[str, list[str]] | None = None):
        self.ws = Workspace(workspace)
        self.cfg = Config.load(self.ws.config_file)
        self.service_tokens = service_tokens or {}
        auth = self.cfg.get("deployment.control_api.auth", {}) or {}
        self.issuer = (auth.get("issuer") or "").rstrip("/")
        self.audience = auth.get("audience") or "lmk"
        self.auth_kind = auth.get("kind") or ("oidc" if self.issuer else "none")

    def principal(self, authorization: str | None) -> dict:
        if self.auth_kind == "none":
            return {"id": "local", "email": None, "roles": ["delivery-engineer", "viewer"], "groups": [], "service": None}
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(401, "missing bearer token")
        token = authorization.split(" ", 1)[1].strip()
        if token in self.service_tokens:
            return {"id": "service", "email": None, "roles": [], "groups": [], "service": self.service_tokens[token]}
        if not self.issuer:
            raise HTTPException(401, "OIDC issuer is not configured")
        try:
            claims = validate(token, self.issuer, self.audience)
        except AuthError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        groups = groups_of(claims)
        mapping = self.cfg.get("access.roles", {}) or {}
        return {"id": claims.get("sub"), "email": claims.get("email"), "groups": groups,
                "roles": roles_for(groups, mapping), "service": None}

    def allow(self, principal: dict, operation: str) -> str:
        try:
            return require(operation, principal["roles"], principal.get("service"))
        except AccessError as exc:
            raise HTTPException(exc.status, str(exc)) from exc


def create_app(workspace: str | Path, service_tokens: dict[str, list[str]] | None = None) -> FastAPI:
    server = Server(Path(workspace), service_tokens)
    app = FastAPI(title="LMK Control API", version=__version__)
    app.state.server = server

    def principal(authorization: str | None = Header(default=None)) -> dict:
        return server.principal(authorization)

    def call(operation: str, user: dict, fn, *args, **kwargs) -> Any:
        server.allow(user, operation)
        try:
            return fn(*args, **kwargs)
        except OpError as exc:
            raise HTTPException(400 if exc.code == 2 else 409, str(exc)) from exc

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "version": __version__, "api": API_VERSION}

    @app.get("/")
    def console() -> FileResponse:
        return FileResponse(Path(__file__).resolve().parent / "console" / "index.html")

    @app.get("/v1/meta")
    def meta() -> dict:
        auth = server.cfg.get("deployment.control_api.auth", {}) or {}
        return {"version": __version__, "api": API_VERSION, "engagement": server.cfg.get("engagement.name"),
                "issuer": server.issuer or None, "client_id": auth.get("client_id"), "audience": server.audience,
                "auth": server.auth_kind}

    @app.get("/v1/me")
    def me(user: dict = Depends(principal)) -> dict:
        return {"id": user["id"], "email": user.get("email"), "roles": user["roles"], "groups": user["groups"]}

    prefix = "/v1/engagements/{engagement}"

    def check_engagement(engagement: str) -> None:
        if engagement != server.cfg.get("engagement.name"):
            raise HTTPException(404, f"this server hosts engagement {server.cfg.get('engagement.name')}")

    @app.get(prefix + "/status")
    def status(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("status", user, ops.status, server.ws)

    @app.get(prefix + "/events")
    def events(engagement: str, start: int = 0, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("events", user, ops.events, server.ws, start)

    @app.get(prefix + "/events/stream")
    def events_stream(engagement: str, start: int = 0, user: dict = Depends(principal)):
        check_engagement(engagement)
        server.allow(user, "events")

        def gen():
            pos = start
            import time
            idle = 0
            while idle < 30:
                batch = ops.events(server.ws, pos)
                for event in batch["events"]:
                    yield f"data: {json.dumps(event)}\n\n"
                pos = batch["next"]
                if batch["events"]:
                    idle = 0
                else:
                    idle += 1
                    time.sleep(1)
            yield "event: end\ndata: {}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get(prefix + "/inbox")
    def inbox(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("inbox", user, ops.inbox, server.ws, user["roles"])

    @app.get(prefix + "/show/{artifact_id}")
    def show(engagement: str, artifact_id: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("show", user, ops.show, server.ws, artifact_id)

    @app.get(prefix + "/questions")
    def questions(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("questions", user, ops.questions, server.ws)

    @app.post(prefix + "/answer")
    def answer(engagement: str, body: AnswerBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        by = user.get("email") or user["id"]
        return call("answer", user, ops.answer, server.ws, body.items, by)

    @app.post(prefix + "/run")
    def run(engagement: str, body: RunBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("run", user, ops.start_run, server.ws, body.until, body.only)

    @app.post(prefix + "/stop")
    def stop(engagement: str, body: StopBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("stop", user, ops.stop, server.ws, body.now)

    @app.post(prefix + "/retry")
    def retry(engagement: str, body: RetryBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("retry", user, ops.retry, server.ws, body.phase, body.unit)

    @app.post(prefix + "/reopen")
    def reopen(engagement: str, body: RetryBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("reopen", user, ops.reopen, server.ws, body.phase, body.unit)

    @app.get(prefix + "/logs")
    def logs(engagement: str, run_id: str | None = None, lines: int = 30, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("logs", user, ops.logs, server.ws, run_id, lines)

    @app.get(prefix + "/approvals")
    def approvals(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("approvals", user, ops.approvals, server.ws)

    @app.post(prefix + "/approve/{gate_id}")
    def approve(engagement: str, gate_id: str, body: DecideBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        role = server.allow(user, "approve")
        try:
            return ops.approve(server.ws, gate_id, body.comment, user.get("email") or user["id"], role, "api")
        except OpError as exc:
            raise HTTPException(400 if exc.code == 2 else 409, str(exc)) from exc

    @app.post(prefix + "/reject/{gate_id}")
    def reject(engagement: str, gate_id: str, body: DecideBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        role = server.allow(user, "reject")
        try:
            return ops.reject(server.ws, gate_id, body.reason or body.comment, user.get("email") or user["id"], role, "api")
        except OpError as exc:
            raise HTTPException(400 if exc.code == 2 else 409, str(exc)) from exc

    @app.post(prefix + "/pause")
    def pause(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("pause", user, ops.pause, server.ws)

    @app.post(prefix + "/resume")
    def resume(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("resume", user, ops.resume, server.ws)

    @app.get(prefix + "/units")
    def units(engagement: str, parked: bool = False, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("units", user, ops.units, server.ws, parked)

    @app.post(prefix + "/units/{unit_id}/resume")
    def unit_resume(engagement: str, unit_id: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("unit_resume", user, ops.unit_resume, server.ws, unit_id)

    @app.post(prefix + "/units/{unit_id}/skip")
    def unit_skip(engagement: str, unit_id: str, body: DecideBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("unit_skip", user, ops.unit_skip, server.ws, unit_id, body.reason or body.comment)

    @app.post(prefix + "/phases/{phase}/resume")
    def phase_resume(engagement: str, phase: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("phase_resume", user, ops.phase_resume, server.ws, phase)

    @app.post(prefix + "/release")
    def release(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("release", user, ops.release, server.ws, 1, user.get("email") or user["id"])

    @app.get(prefix + "/notify")
    def notify_get(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("notify_prefs", user, ops.notify_prefs, server.ws)

    @app.post(prefix + "/search")
    def search(engagement: str, body: SearchBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("search", user, ops.search, server.ws, body.query)

    @app.get(prefix + "/readiness")
    def readiness(engagement: str, mine: bool = False, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("readiness", user, ops.readiness, server.ws, mine, user["roles"])

    @app.post(prefix + "/readiness/{item_id}")
    def readiness_provide(engagement: str, item_id: str, body: ProvideBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("readiness_provide", user, ops.readiness_provide, server.ws, item_id, body.fields,
                    body.from_vault, user.get("email") or user["id"])

    @app.post(prefix + "/readiness-verify")
    def readiness_verify(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("readiness_verify", user, ops.readiness_verify, server.ws)

    @app.post(prefix + "/specs/render")
    def specs_render(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("specs_render", user, ops.specs_render, server.ws)

    @app.post(prefix + "/cancel/{run_id}")
    def cancel(engagement: str, run_id: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("cancel", user, ops.cancel, server.ws, run_id)

    @app.post(prefix + "/rerun/{unit_id}")
    def rerun(engagement: str, unit_id: str, body: RetryBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("rerun", user, ops.rerun, server.ws, unit_id, body.phase)

    @app.get(prefix + "/graph")
    def graph(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("graph", user, ops.graph_summary, server.ws)

    @app.get(prefix + "/graph/node")
    def graph_node(engagement: str, id: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("graph_node", user, ops.graph_node, server.ws, id)

    @app.post(prefix + "/harvest")
    def harvest(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("harvest", user, ops.harvest, server.ws)

    @app.post(prefix + "/ingest/{kind}")
    def ingest(engagement: str, kind: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("ingest", user, ops.ingest, server.ws, kind)

    @app.post(prefix + "/csm/build")
    def csm_build(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("csm_build", user, ops.csm_build, server.ws)

    @app.post(prefix + "/stack/generate")
    def stack_generate(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("stack_generate", user, ops.stack_generate, server.ws)

    @app.post(prefix + "/parity/{group}")
    def parity_replay(engagement: str, group: str, legacy: str, target: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("parity_replay", user, ops.parity_replay, server.ws, group, legacy, target)

    @app.get(prefix + "/doctor")
    def doctor(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("doctor", user, ops.doctor, server.ws)

    @app.get(prefix + "/budget")
    def budget(engagement: str, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("budget", user, ops.budget, server.ws)

    @app.post(prefix + "/budget")
    def budget_set(engagement: str, body: BudgetBody, user: dict = Depends(principal)) -> dict:
        check_engagement(engagement)
        return call("budget_set", user, ops.budget_set, server.ws, body.total_usd, body.reason,
                    user.get("email") or user["id"])

    return app


def main(argv: list[str] | None = None) -> int:
    import argparse
    import uvicorn
    p = argparse.ArgumentParser(prog="lmk-api", description="LMK Control API")
    p.add_argument("--workspace", "-w", required=True)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    args = p.parse_args(argv)
    uvicorn.run(create_app(args.workspace), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
