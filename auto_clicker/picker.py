"""Pluggable on-screen point/region pickers, independent of any UI toolkit."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path

from .models import SavedPoint, ScreenGeometry

PICKER_MODES = ("point", "quick_capture", "region")

PointCallback = Callable[[int, int], None]
RegionCallback = Callable[[int, int, int, int], None]
ClosedCallback = Callable[["str | None"], None]  # error message, or None when closed normally


class ScreenPicker(ABC):
    """Lets the user pick points or a region directly on the screen.

    Callbacks may fire on a background thread. ``on_closed`` fires exactly once
    for every ``open`` call that returned True.
    """

    @property
    @abstractmethod
    def is_active(self) -> bool:
        """Whether a picker session is currently on screen."""

    @abstractmethod
    def open(
        self,
        mode: str,
        screen: ScreenGeometry,
        points: list[SavedPoint],
        on_point: PointCallback,
        on_region: RegionCallback,
        on_closed: ClosedCallback,
    ) -> bool:
        """Show the picker. Returns False if one is already active or it cannot start."""

    @abstractmethod
    def close(self) -> None:
        """Dismiss the active picker, if any."""


def _overlay_command(*args: str) -> list[str]:
    return [sys.executable, "-m", "auto_clicker.ui.overlay_cli", *args]


def _overlay_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("GSK_RENDERER", "gl")
    root = str(Path(__file__).resolve().parents[1])
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{root}{os.pathsep}{existing}" if existing else root
    return env


class LinuxSubprocessPicker(ScreenPicker):
    """Runs the GTK4 overlay in a helper process and streams its JSON events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._cancelled = False

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._proc is not None

    def _build_command(
        self, mode: str, screen: ScreenGeometry, points: list[SavedPoint]
    ) -> list[str]:
        return _overlay_command(
            "--mode", mode,
            "--width", str(screen.width),
            "--height", str(screen.height),
            "--x", str(screen.x),
            "--y", str(screen.y),
            "--points-json", json.dumps([pt.to_dict() for pt in points]),
        )  # fmt: skip

    def open(
        self,
        mode: str,
        screen: ScreenGeometry,
        points: list[SavedPoint],
        on_point: PointCallback,
        on_region: RegionCallback,
        on_closed: ClosedCallback,
    ) -> bool:
        if mode not in PICKER_MODES:
            raise ValueError(f"Unknown picker mode: {mode}")
        with self._lock:
            if self._proc is not None:
                return False
            try:
                proc = subprocess.Popen(
                    self._build_command(mode, screen, points),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    text=True,
                    env=_overlay_env(),
                )
            except OSError:
                return False
            self._proc = proc
            self._cancelled = False

        threading.Thread(
            target=self._read_events,
            args=(proc, on_point, on_region, on_closed),
            name="ScreenPickerReader",
            daemon=True,
        ).start()
        return True

    def _read_events(
        self,
        proc: subprocess.Popen[str],
        on_point: PointCallback,
        on_region: RegionCallback,
        on_closed: ClosedCallback,
    ) -> None:
        assert proc.stdout is not None
        with proc.stdout:
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                    kind = event["type"]
                    if kind == "point":
                        on_point(int(event["x"]), int(event["y"]))
                    elif kind == "region":
                        on_region(*(int(event[key]) for key in ("x1", "y1", "x2", "y2")))
                except (ValueError, KeyError, TypeError):
                    continue  # stray non-event output
        code = proc.wait()
        with self._lock:
            failed = code != 0 and not self._cancelled
            self._proc = None
        on_closed("Không mở được lớp chọn vị trí trên màn hình." if failed else None)

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._cancelled = True
        if proc is None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.kill()


def create_screen_picker() -> ScreenPicker:
    """Return the picker implementation for the current platform."""
    return LinuxSubprocessPicker()


def probe_screen_geometry(timeout: float = 5.0) -> ScreenGeometry | None:
    """Ask GTK4 (out of process) for the logical desktop bounds.

    On scaled displays ``xrandr`` may report physical pixels, while the overlay
    records logical ones. Using GTK's bounds keeps clicks on the picked spot.
    """
    try:
        out = subprocess.run(
            _overlay_command("--mode", "geometry"),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            env=_overlay_env(),
            timeout=timeout,
            check=True,
        ).stdout
        data = json.loads(out.strip().splitlines()[-1])
        geo = ScreenGeometry(
            x=int(data["x"]),
            y=int(data["y"]),
            width=int(data["width"]),
            height=int(data["height"]),
            scale=float(data["scale"]),
        )
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
        return None
    return geo if geo.width > 0 and geo.height > 0 else None
