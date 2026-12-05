"""Persistent configuration and preset JSON storage."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .models import AppConfig


def default_config_path() -> Path:
    """Return standard XDG config file path for Auto-Clicker."""
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else (Path.home() / ".config")
    return base / "auto-clicker" / "config.json"


def save_config(config: AppConfig, path: Path | str | None = None) -> Path:
    """Atomically save configuration to JSON."""
    target = Path(path) if path is not None else default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    payload = json.dumps(config.to_dict(), indent=2, ensure_ascii=False)
    tmp_path.write_text(payload, encoding="utf-8")
    tmp_path.replace(target)
    return target


def load_config(path: Path | str | None = None) -> AppConfig:
    """Load configuration from JSON, falling back cleanly to defaults."""
    target = Path(path) if path is not None else default_config_path()
    if not target.exists():
        return AppConfig()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return AppConfig.from_dict(data)
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    return AppConfig()
