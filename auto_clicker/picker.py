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

from .input_backend import (
    detect_macos_screen_geometry,
    detect_screen_geometry_fallback,
    detect_win32_screen_geometry,
    get_cursor_position,
)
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

    def current_screen(self) -> ScreenGeometry | None:
        """Desktop bounds right now, or None if finding out would delay the picker."""
        return None


LINUX_OVERLAY = "auto_clicker.ui.overlay_cli"
TK_OVERLAY = "auto_clicker.picker_tk"


def _overlay_command(module: str, *args: str) -> list[str]:
    """Command line that runs an overlay in a helper process.

    In a PyInstaller build ``sys.executable`` is the app itself, not Python, so it is
    asked to act as the overlay instead (see ``auto_clicker.__main__``).
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, "--internal-picker", *args]
    return [sys.executable, "-m", module, *args]


def _overlay_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("GSK_RENDERER", "gl")
    root = str(Path(__file__).resolve().parents[1])
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = f"{root}{os.pathsep}{existing}" if existing else root
    return env


class SubprocessPicker(ScreenPicker):
    """Runs an overlay in a helper process and streams its JSON events."""

    module: str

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
        # Overlays number the points and never show labels. Leaving those out keeps long
        # lists within the 32K command line limit on Windows.
        coordinates = [{"x": pt.x, "y": pt.y} for pt in points]
        return _overlay_command(
            self.module,
            "--mode", mode,
            "--width", str(screen.width),
            "--height", str(screen.height),
            "--x", str(screen.x),
            "--y", str(screen.y),
            "--points-json", json.dumps(coordinates, separators=(",", ":")),
        )  # fmt: skip

    def _popen(self, command: list[str]) -> subprocess.Popen[str]:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            text=True,
            env=_overlay_env(),
        )

    def _request_exit(self, proc: subprocess.Popen[str]) -> None:
        proc.terminate()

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
                proc = self._popen(self._build_command(mode, screen, points))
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
        if proc.stdin is not None:
            proc.stdin.close()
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
        self._request_exit(proc)
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.kill()


class LinuxSubprocessPicker(SubprocessPicker):
    """GTK4 overlay, which also handles quick capture: Wayland hides the cursor position."""

    module = LINUX_OVERLAY


class TkSubprocessPicker(SubprocessPicker):
    """Tkinter overlay for Windows and macOS, with instant quick capture."""

    module = TK_OVERLAY

    def __init__(self, platform: str | None = None) -> None:
        super().__init__()
        self._platform = platform or sys.platform

    def current_screen(self) -> ScreenGeometry | None:
        try:
            if self._platform == "win32":
                return detect_win32_screen_geometry()
            return detect_macos_screen_geometry()
        except Exception:
            return None

    def open(
        self,
        mode: str,
        screen: ScreenGeometry,
        points: list[SavedPoint],
        on_point: PointCallback,
        on_region: RegionCallback,
        on_closed: ClosedCallback,
    ) -> bool:
        if mode != "quick_capture":
            return super().open(mode, screen, points, on_point, on_region, on_closed)
        if self.is_active:
            return False
        position = get_cursor_position(self._platform)
        if position is None:
            on_closed("Không đọc được vị trí chuột hiện tại.")
        else:
            on_point(int(round(position[0])), int(round(position[1])))
            on_closed(None)
        return True

    def _build_command(
        self, mode: str, screen: ScreenGeometry, points: list[SavedPoint]
    ) -> list[str]:
        return [*super()._build_command(mode, screen, points), "--exit-with-stdin"]

    def _popen(self, command: list[str]) -> subprocess.Popen[str]:
        return subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=_overlay_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def _request_exit(self, proc: subprocess.Popen[str]) -> None:
        # A single-file Windows build runs behind a bootloader process. Terminating that
        # would leave the overlay covering the screen, so close the pipe it watches.
        # This also dismisses the overlay if the app itself crashes.
        assert proc.stdin is not None
        try:
            proc.stdin.close()
        except OSError:
            pass


def create_screen_picker(platform: str | None = None) -> ScreenPicker:
    """Return the picker implementation for the given (default: current) platform."""
    platform = platform or sys.platform
    if platform in ("win32", "darwin"):
        return TkSubprocessPicker(platform)
    return LinuxSubprocessPicker()


def probe_screen_geometry(
    timeout: float = 5.0, platform: str | None = None
) -> ScreenGeometry | None:
    """Return the desktop bounds in the coordinate space the overlay reports.

    Linux asks GTK4 (out of process): on scaled displays ``xrandr`` may report physical
    pixels, while the overlay records logical ones. Windows and macOS are asked directly.
    """
    platform = platform or sys.platform
    if platform in ("win32", "darwin"):
        return detect_screen_geometry_fallback(platform)
    try:
        out = subprocess.run(
            _overlay_command(LINUX_OVERLAY, "--mode", "geometry"),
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
