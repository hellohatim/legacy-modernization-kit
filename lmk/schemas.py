"""JSON Schema validation against the kit's schemas/ directory."""
from __future__ import annotations

import functools
import json
from typing import Any

from jsonschema import Draft202012Validator

from .util import KIT_ROOT


@functools.lru_cache(maxsize=None)
def load_schema(name: str) -> dict:
    path = KIT_ROOT / "schemas" / name
    return json.loads(path.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=None)
def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(load_schema(name))


def validate(instance: Any, schema_name: str) -> list[str]:
    """Return human-readable validation errors (empty list = valid)."""
    errors = []
    for err in sorted(_validator(schema_name).iter_errors(instance), key=lambda e: list(e.absolute_path)):
        loc = "/".join(str(p) for p in err.absolute_path) or "<root>"
        errors.append(f"{loc}: {err.message}")
    return errors
