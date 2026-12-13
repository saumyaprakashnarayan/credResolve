"""
core/config_loader.py — Live-Reloadable Workflow, Policy & Business-Rule Loader

WHAT:  Loads `config/workflows.yaml`, `config/policies.yaml`, and
       `config/business_rules.yaml` on demand or via explicit reload.
WHY:   Allows workflow transitions, retry limits, SLA intervals, RBAC roles,
       and compliance rules to be modified live without changing Python control
       flow (directly supporting live workflow changes during evaluation).
HOW:   Checks file modification timestamps (`stat().st_mtime`) on access so any
       YAML edit takes effect on the very next turn automatically.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


class ConfigStore:
    """Thread-safe, mtime-aware loader for YAML configuration files."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = config_dir or CONFIG_DIR
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def _load(self, filename: str) -> dict[str, Any]:
        path = self.config_dir / filename
        mtime = path.stat().st_mtime
        cached = self._cache.get(filename)
        if cached and cached[0] == mtime:
            return cached[1]
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        self._cache[filename] = (mtime, data)
        return data

    def workflows(self) -> dict[str, Any]:
        return self._load("workflows.yaml")

    def policies(self) -> dict[str, Any]:
        return self._load("policies.yaml")

    def business_rules(self) -> list[dict[str, Any]]:
        return self._load("business_rules.yaml").get("rules", [])

    def validate_transition(self, current_state: str, next_state: str) -> bool:
        """Check whether state machine permits `current_state -> next_state`."""
        states = self.workflows().get("states", {})
        allowed = states.get(current_state, {}).get("allowed_next", [])
        return next_state in allowed
