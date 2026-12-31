"""Embedded Web UI package (local HTTP server, native window launcher, static assets)."""

from __future__ import annotations

import sys
from pathlib import Path


def get_resource_path(relative_path: str) -> Path:
    """Resolve a bundled resource, e.g. ``auto_clicker/webui/static``.

    Works for source checkouts, installed packages, and PyInstaller bundles
    (which unpack data files under ``sys._MEIPASS``).
    """
    bundle_root = getattr(sys, "_MEIPASS", None)
    base = Path(bundle_root) if bundle_root else Path(__file__).resolve().parents[2]
    return base / relative_path
