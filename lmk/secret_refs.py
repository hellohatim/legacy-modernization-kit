"""SecretResolver (docs/14 §7): configuration holds references to secrets, never the secrets themselves.

`env://NAME` reads an environment variable. `vault://mount/path#key` reads HashiCorp Vault (or a compatible API)
when `VAULT_ADDR` and `VAULT_TOKEN` are set; for local development the same path can be a file under
`LMK_VAULT_DIR`. Anything else is returned unchanged, so a plain value still works for local experiments.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path


class SecretError(RuntimeError):
    pass


def resolve_secret(ref: str | None) -> str | None:
    if not ref:
        return None
    if ref.startswith("env://"):
        name = ref[len("env://"):]
        value = os.environ.get(name)
        if value is None:
            raise SecretError(f"{ref}: environment variable {name} is not set")
        return value
    if ref.startswith("vault://"):
        return _vault(ref[len("vault://"):])
    return ref


def _vault(path: str) -> str:
    key = "value"
    if "#" in path:
        path, key = path.split("#", 1)
    local = os.environ.get("LMK_VAULT_DIR")
    if local:
        f = Path(local) / path
        if not f.exists():
            raise SecretError(f"vault://{path}: {f} does not exist")
        text = f.read_text(encoding="utf-8").strip()
        if text.startswith("{"):
            data = json.loads(text)
            if key not in data:
                raise SecretError(f"vault://{path}#{key}: key missing")
            return str(data[key])
        return text
    addr, token = os.environ.get("VAULT_ADDR"), os.environ.get("VAULT_TOKEN")
    if not addr or not token:
        raise SecretError(f"vault://{path}: set VAULT_ADDR and VAULT_TOKEN, or LMK_VAULT_DIR for a local file store")
    url = addr.rstrip("/") + "/v1/" + path.lstrip("/")
    req = urllib.request.Request(url, headers={"X-Vault-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise SecretError(f"vault://{path}: {exc}") from exc
    data = body.get("data", {})
    if isinstance(data.get("data"), dict):  # KV v2
        data = data["data"]
    if key not in data:
        raise SecretError(f"vault://{path}#{key}: key missing in the vault response")
    return str(data[key])
