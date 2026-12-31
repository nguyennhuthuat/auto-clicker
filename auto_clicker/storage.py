"""Persistent configuration and preset JSON storage."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from .models import AppConfig


def default_config_path(platform: str | None = None) -> Path:
    """Return the per-user config file path for the given (default: current) OS.

    ``XDG_CONFIG_HOME`` wins everywhere, so it can isolate the app on any OS.
    """
    platform = platform or sys.platform
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    if xdg_config:
        return Path(xdg_config) / "auto-clicker" / "config.json"
    if platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "AutoClicker" / "config.json"
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "AutoClicker" / "config.json"
    return Path.home() / ".config" / "auto-clicker" / "config.json"


def _replace_file(source: Path, target: Path) -> None:
    """Rename over ``target``, retrying while Windows reports it as in use.

    A reader or virus scanner holding the file open makes the rename fail there.
    """
    for _ in range(10):
        try:
            source.replace(target)
            return
        except PermissionError:
            time.sleep(0.02)
    source.replace(target)


def save_config(config: AppConfig, path: Path | str | None = None) -> Path:
    """Atomically save configuration to JSON."""
    target = Path(path) if path is not None else default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    payload = json.dumps(config.to_dict(), indent=2, ensure_ascii=False)
    tmp_path.write_text(payload, encoding="utf-8")
    _replace_file(tmp_path, target)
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
