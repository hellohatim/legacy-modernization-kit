"""SecretResolver (docs/14 §7): configuration holds references to secrets, never the secrets themselves.

`env://NAME` reads an environment variable (local mode, CI). `vault://...` is resolved on the worker by the vault
integration (roadmap M11d). Anything else is returned unchanged, so a plain value still works for local experiments.
"""
from __future__ import annotations

import os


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
        raise SecretError(f"{ref}: vault:// secrets are not available yet (roadmap M11d); use env://NAME")
    return ref
