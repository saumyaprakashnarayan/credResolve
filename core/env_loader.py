"""
core/env_loader.py — Lightweight Zero-Dependency .env File Loader

WHAT:  Parses key=value pairs from `.env` at repository root and populates
       `os.environ` using `setdefault` (preserving explicit shell overrides).
WHY:   Avoids adding `python-dotenv` as an external dependency while ensuring
       API keys and settings configured in `.env` take effect automatically
       on startup (`python3 app.py`) and inside `LLMRouter`.
HOW:   Ignores blank/comment lines, strips optional `export ` prefixes and
       matching single/double quotes around values.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def load_env_file(env_path: str | Path | None = None, override: bool = False) -> bool:
    """Load environment variables from `.env` if present. Returns True if file existed."""
    path = Path(env_path or BASE_DIR / ".env")
    if not path.exists():
        return False

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and (
            (value.startswith('"') and value.endswith('"'))
            or (value.startswith("'") and value.endswith("'"))
        ):
            value = value[1:-1]
        if key:
            if override or key not in os.environ or not os.environ[key]:
                os.environ[key] = value
    return True
