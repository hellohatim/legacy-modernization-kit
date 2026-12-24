"""Engagement configuration: defaults, loading, env:// resolution."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

from .util import read_yaml

DEFAULTS: dict[str, Any] = {
    "engagement": {"name": "engagement", "kit_version": "0.1.0", "autonomy": "L3-autonomous"},
    "deployment": {"mode": "local", "workflow_backend": "git-local", "worker_dispatcher": "inline", "parity_lab": "local",
                   "graph_store": "sqlite-embedded", "vector_store": "none", "secret_resolver": "env"},
    "agent_runtime": {
        "provider": "copilot",            # copilot | codex | claude | manual
        "critic_provider": "codex",       # a different model family from `provider` where possible
        "models": {},                      # optional per-provider model names; omitted = CLI default
        "max_parallel_agents": 3,
        "timeout_s": 1800,
        "stall_timeout_s": 600,            # kill + retry a run that emits no events for this long
        "retries": 1,
        "max_agent_runs": 400,
    },
    "sources": {"repos": [], "llm_data_policy": {"code": "allowed"}},
    "scope": {"exclude_paths": []},
    "discovery": {
        "snapshot": "head",               # head (committed, pinned commit) | working-tree
        "confidence_threshold": 0.7,
        "question_floor": 0.5,
        "extraction_quality": 0.85,
        "source_weights": {"code": 0.6, "test": 0.5, "schema": 0.6, "doc": 0.3, "ui": 0.5, "ticket": 0.4, "runtime": 0.7},
        "max_entry_points_per_feature": 15,
        "entry_point_coverage": 0.95,
        "max_evidence_range_lines": 80,
    },
    "questions": {
        "escalation_threshold": 1.5,
        "always_ask": ["feature-retirement", "legacy-bug-customer-facing", "rbac-relaxation", "data-retention", "regulatory-calculation"],
        "deadline_days": 5,
        "silent_consent": True,
        "llm_triage": True,
        "minutes_per_question": 2,
    },
    "critique": {
        "enabled": True,
        "max_rounds": 3,
        "blocking_severities": ["blocker", "major"],
        "disputes": "critic",
        "overrides": {},
    },
    "progress": {"run_mode": "detached"},
}


def deep_merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class Config:
    def __init__(self, raw: dict[str, Any], path: Path | None = None):
        self.raw = deep_merge(DEFAULTS, raw or {})
        self.path = path

    @classmethod
    def load(cls, path: Path | str) -> "Config":
        p = Path(path)
        data = read_yaml(p, {}) or {}
        return cls(data, p)

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.raw
        for part in dotted.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    @property
    def repos(self) -> list[dict]:
        return list(self.raw["sources"].get("repos") or [])

    def critique_setting(self, phase: str, key: str, default: Any = None) -> Any:
        ov = (self.raw["critique"].get("overrides") or {}).get(phase, {})
        if key in ov:
            return ov[key]
        return self.raw["critique"].get(key, default)


def resolve_ref(value: str) -> str:
    """Resolve `env://NAME` references. Other schemes (vault://) are not available in local mode."""
    if isinstance(value, str) and value.startswith("env://"):
        name = value[len("env://"):]
        if name not in os.environ:
            raise KeyError(f"environment variable {name} is not set")
        return os.environ[name]
    if isinstance(value, str) and value.startswith("vault://"):
        raise KeyError("vault:// references are not supported in local mode; use env://")
    return value
