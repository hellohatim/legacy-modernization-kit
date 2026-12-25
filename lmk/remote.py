"""Remote CLI: talk to the Control API with a stored token and the selected engagement context."""
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx

from .ops import OpError

CONFIG_DIR = Path(os.environ.get("LMK_HOME") or (Path.home() / ".lmk"))


def _ctx_file() -> Path:
    return CONFIG_DIR / "context.json"


def _token_file() -> Path:
    return CONFIG_DIR / "token"


def load_context() -> dict:
    path = _ctx_file()
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_context(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _ctx_file().write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def save_token(token: str) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        import keyring
        keyring.set_password("lmk", "access-token", token)
        if _token_file().exists():
            _token_file().unlink()
        return
    except Exception:
        pass
    _token_file().write_text(token, encoding="utf-8")
    try:
        os.chmod(_token_file(), 0o600)
    except OSError:
        pass


def load_token() -> str | None:
    try:
        import keyring
        token = keyring.get_password("lmk", "access-token")
        if token:
            return token
    except Exception:
        pass
    if _token_file().exists():
        return _token_file().read_text(encoding="utf-8").strip() or None
    return None


def clear_token() -> None:
    try:
        import keyring
        keyring.delete_password("lmk", "access-token")
    except Exception:
        pass
    if _token_file().exists():
        _token_file().unlink()


def active() -> dict | None:
    """The selected remote context, or None when the CLI should use a local workspace."""
    if os.environ.get("LMK_REMOTE") == "0":
        return None
    ctx = load_context()
    current = ctx.get("current")
    servers = ctx.get("servers") or {}
    if current and current in servers:
        return {"name": current, **servers[current]}
    return None


class Remote:
    def __init__(self, base: str, engagement: str, token: str | None = None):
        self.base = base.rstrip("/")
        self.engagement = engagement
        self.token = token or load_token()

    def _headers(self) -> dict:
        if not self.token:
            raise OpError("not signed in: run `lmk login <url>`", 2)
        return {"Authorization": f"Bearer {self.token}"}

    def request(self, method: str, path: str, **kwargs) -> dict:
        url = self.base + path
        try:
            r = httpx.request(method, url, headers=self._headers(), timeout=120, **kwargs)
        except httpx.HTTPError as exc:
            raise OpError(f"cannot reach the Control API: {exc}") from exc
        if r.status_code >= 400:
            detail = r.json().get("detail") if r.headers.get("content-type", "").startswith("application/json") else r.text
            raise OpError(str(detail), 2 if r.status_code in (400, 401, 403, 404) else 1)
        return r.json() if r.content else {}

    def eng(self, suffix: str) -> str:
        return f"/v1/engagements/{self.engagement}{suffix}"

    def status(self) -> dict:
        return self.request("GET", self.eng("/status"))

    def events(self, start: int = 0) -> dict:
        return self.request("GET", self.eng("/events"), params={"start": start})

    def inbox(self) -> dict:
        return self.request("GET", self.eng("/inbox"))

    def show(self, artifact_id: str) -> dict:
        return self.request("GET", self.eng(f"/show/{artifact_id}"))

    def questions(self) -> dict:
        return self.request("GET", self.eng("/questions"))

    def answer(self, items: list[dict]) -> dict:
        return self.request("POST", self.eng("/answer"), json={"items": items})

    def run(self, until: str | None = None, only: str | None = None) -> dict:
        return self.request("POST", self.eng("/run"), json={"until": until, "only": only})

    def stop(self, now: bool = False) -> dict:
        return self.request("POST", self.eng("/stop"), json={"now": now})

    def retry(self, phase: str, unit: str | None = None) -> dict:
        return self.request("POST", self.eng("/retry"), json={"phase": phase, "unit": unit})

    def reopen(self, phase: str, unit: str | None = None) -> dict:
        return self.request("POST", self.eng("/reopen"), json={"phase": phase, "unit": unit})

    def logs(self, run_id: str | None = None, lines: int = 30) -> dict:
        params = {"lines": lines}
        if run_id:
            params["run_id"] = run_id
        return self.request("GET", self.eng("/logs"), params=params)

    def approvals(self) -> dict:
        return self.request("GET", self.eng("/approvals"))

    def approve(self, gate_id: str, comment: str = "") -> dict:
        return self.request("POST", self.eng(f"/approve/{gate_id}"), json={"comment": comment})

    def reject(self, gate_id: str, reason: str) -> dict:
        return self.request("POST", self.eng(f"/reject/{gate_id}"), json={"reason": reason})

    def budget(self) -> dict:
        return self.request("GET", self.eng("/budget"))

    def me(self) -> dict:
        return self.request("GET", "/v1/me")

    def meta(self) -> dict:
        r = httpx.get(self.base + "/v1/meta", timeout=30)
        r.raise_for_status()
        return r.json()
