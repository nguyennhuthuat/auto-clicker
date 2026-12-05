"""OS mouse input backends (evdev uinput EV_ABS, ydotool fallback, simulation)."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from abc import ABC, abstractmethod

from .models import BackendPreference, ScreenGeometry

VIRTUAL_DEVICE_NAME = "auto-clicker-abs-pointer"


def detect_screen_geometry_fallback() -> ScreenGeometry:
    """Fallback screen detection when GDK4 display is not initialized yet."""
    # Try xrandr first (quick, non-invasive)
    xrandr = shutil.which("xrandr")
    if xrandr:
        try:
            out = subprocess.check_output(
                [xrandr, "--current"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
            )
            for line in out.splitlines():
                if "current " in line:
                    part = line.split("current ", 1)[1].split(",", 1)[0]
                    w_str, h_str = part.replace(" ", "").split("x")
                    return ScreenGeometry(x=0, y=0, width=int(w_str), height=int(h_str), scale=1.0)
        except Exception:
            pass
    return ScreenGeometry(x=0, y=0, width=1920, height=1080, scale=1.0)


def find_ydotool_socket() -> str | None:
    """Locate an active ydotool daemon socket if available."""
    candidates = []
    env_sock = os.environ.get("YDOTOOL_SOCKET")
    if env_sock:
        candidates.append(env_sock)
    uid = os.getuid()
    candidates.extend([
        f"/run/user/{uid}/.ydotool_socket",
        "/tmp/.ydotool_socket",
    ])
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


class MouseBackend(ABC):
    """Abstract interface for OS pointer movement and left-click synthesis."""

    name: str = "unknown"
    description: str = ""
    is_simulation: bool = False
    preferred_hz: int = 60

    def __init__(self, screen: ScreenGeometry) -> None:
        self._screen = screen
        self._lock = threading.Lock()
        self._last_pos: tuple[float, float] = (
            screen.x + screen.width / 2.0,
            screen.y + screen.height / 2.0,
        )

    @property
    def screen(self) -> ScreenGeometry:
        return self._screen

    def update_screen(self, screen: ScreenGeometry) -> None:
        with self._lock:
            self._screen = screen

    def last_position(self) -> tuple[float, float]:
        with self._lock:
            return self._last_pos

    def set_known_position(self, x: float, y: float) -> None:
        with self._lock:
            self._last_pos = (float(x), float(y))

    @abstractmethod
    def move_to(self, x: float, y: float) -> None:
        """Move pointer immediately to logical screen coordinate (x, y)."""

    @abstractmethod
    def left_down(self) -> None:
        """Press and hold the left mouse button."""

    @abstractmethod
    def left_up(self) -> None:
        """Release the left mouse button."""

    def left_click(self, hold_sec: float = 0.06, stop_event: threading.Event | None = None) -> None:
        """Perform a complete left-click with realistic hold duration."""
        self.left_down()
        try:
            if stop_event is not None:
                stop_event.wait(max(0.005, hold_sec))
            else:
                time.sleep(max(0.005, hold_sec))
        finally:
            self.left_up()

    def close(self) -> None:
        """Clean up backend resources."""


class SimulationBackend(MouseBackend):
    """Safe dry-run backend that tracks cursor state without injecting OS events."""

    name = "simulation"
    description = "Mô phỏng (không click thật)"
    is_simulation = True
    preferred_hz = 60

    def __init__(self, screen: ScreenGeometry) -> None:
        super().__init__(screen)
        self.move_history: list[tuple[float, float]] = []
        self.click_history: list[tuple[float, float]] = []
        self._button_down = False

    def move_to(self, x: float, y: float) -> None:
        with self._lock:
            cx, cy = self._screen.clamp(x, y)
            self._last_pos = (cx, cy)
            self.move_history.append((cx, cy))

    def left_down(self) -> None:
        with self._lock:
            self._button_down = True

    def left_up(self) -> None:
        with self._lock:
            if self._button_down:
                self._button_down = False
                self.click_history.append(self._last_pos)


class UInputAbsBackend(MouseBackend):
    """High-precision Linux uinput absolute pointer backend (Wayland & X11).

    Uses EV_ABS (0..65535) so GNOME Mutter / libinput maps directly to logical
    display coordinates with zero mouse-acceleration drift and ~90Hz smooth motion.
    """

    name = "uinput"
    description = "uinput tuyệt đối (chính xác, mượt)"
    is_simulation = False
    preferred_hz = 90
    ABS_MAX = 65535

    def __init__(self, screen: ScreenGeometry) -> None:
        super().__init__(screen)
        import evdev
        from evdev import AbsInfo, UInput, ecodes

        self._ecodes = ecodes
        cap = {
            ecodes.EV_KEY: [ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE],
            ecodes.EV_ABS: [
                (ecodes.ABS_X, AbsInfo(value=0, min=0, max=self.ABS_MAX, fuzz=0, flat=0, resolution=0)),
                (ecodes.ABS_Y, AbsInfo(value=0, min=0, max=self.ABS_MAX, fuzz=0, flat=0, resolution=0)),
            ],
        }
        self._ui: evdev.UInput | None = UInput(
            cap,
            name=VIRTUAL_DEVICE_NAME,
            vendor=0x1234,
            product=0x5678,
        )
        self._last_abs_x: int = 0
        self._last_abs_y: int = 0
        self._ready_at: float = time.monotonic() + 0.25
        self._button_down: bool = False

    def _ensure_ready(self) -> None:
        remaining = self._ready_at - time.monotonic()
        if remaining > 0:
            time.sleep(remaining)

    def _logical_to_abs(self, x: float, y: float) -> tuple[int, int]:
        cx, cy = self._screen.clamp(x, y)
        denom_x = max(1.0, float(self._screen.width - 1))
        denom_y = max(1.0, float(self._screen.height - 1))
        nx = max(0.0, min(1.0, (cx - self._screen.x) / denom_x))
        ny = max(0.0, min(1.0, (cy - self._screen.y) / denom_y))
        return int(round(nx * self.ABS_MAX)), int(round(ny * self.ABS_MAX))

    def move_to(self, x: float, y: float) -> None:
        self._ensure_ready()
        with self._lock:
            if self._ui is None:
                return
            cx, cy = self._screen.clamp(x, y)
            abs_x, abs_y = self._logical_to_abs(cx, cy)

            # Linux kernel drops identical EV_ABS values; nudge by 1/65535 (~0.02px)
            # when targeting the exact same coordinate so pointer always warps there.
            if abs_x == self._last_abs_x and abs_y == self._last_abs_y:
                nudge_x = abs_x + 1 if abs_x < self.ABS_MAX else abs_x - 1
                self._ui.write(self._ecodes.EV_ABS, self._ecodes.ABS_X, nudge_x)
                self._ui.syn()

            self._ui.write(self._ecodes.EV_ABS, self._ecodes.ABS_X, abs_x)
            self._ui.write(self._ecodes.EV_ABS, self._ecodes.ABS_Y, abs_y)
            self._ui.syn()
            self._last_abs_x = abs_x
            self._last_abs_y = abs_y
            self._last_pos = (cx, cy)

    def left_down(self) -> None:
        self._ensure_ready()
        with self._lock:
            if self._ui is None:
                return
            self._ui.write(self._ecodes.EV_KEY, self._ecodes.BTN_LEFT, 1)
            self._ui.syn()
            self._button_down = True

    def left_up(self) -> None:
        with self._lock:
            if self._ui is None:
                return
            self._ui.write(self._ecodes.EV_KEY, self._ecodes.BTN_LEFT, 0)
            self._ui.syn()
            self._button_down = False

    def close(self) -> None:
        with self._lock:
            if self._ui is not None:
                try:
                    if self._button_down:
                        self._ui.write(self._ecodes.EV_KEY, self._ecodes.BTN_LEFT, 0)
                        self._ui.syn()
                except Exception:
                    pass
                try:
                    self._ui.close()
                except Exception:
                    pass
                self._ui = None


class YdotoolBackend(MouseBackend):
    """Fallback backend using ydotool CLI + running ydotoold daemon."""

    name = "ydotool"
    description = "ydotool daemon (dự phòng)"
    is_simulation = False
    preferred_hz = 24

    def __init__(self, screen: ScreenGeometry) -> None:
        super().__init__(screen)
        binary = shutil.which("ydotool")
        if not binary:
            raise RuntimeError("Không tìm thấy lệnh 'ydotool' trên hệ thống.")
        sock = find_ydotool_socket()
        if not sock:
            raise RuntimeError("Không tìm thấy socket của ydotoold (hãy khởi chạy ydotoold).")
        self._binary = binary
        self._env = os.environ.copy()
        self._env["YDOTOOL_SOCKET"] = sock
        self._button_down = False

    def _run(self, args: list[str]) -> None:
        subprocess.run(
            [self._binary, *args],
            env=self._env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )

    def move_to(self, x: float, y: float) -> None:
        with self._lock:
            cx, cy = self._screen.clamp(x, y)
            self._run(["mousemove", "-a", "-x", str(int(round(cx))), "-y", str(int(round(cy)))])
            self._last_pos = (cx, cy)

    def left_down(self) -> None:
        with self._lock:
            self._run(["click", "0x40"])
            self._button_down = True

    def left_up(self) -> None:
        with self._lock:
            self._run(["click", "0x80"])
            self._button_down = False

    def close(self) -> None:
        with self._lock:
            if self._button_down:
                try:
                    self._run(["click", "0x80"])
                except Exception:
                    pass
                self._button_down = False


def create_backend(
    preference: BackendPreference,
    screen: ScreenGeometry,
    simulation_override: bool = False,
) -> tuple[MouseBackend, str | None]:
    """Instantiate the best available MouseBackend.

    Returns:
        (backend_instance, warning_message_or_None)
    """
    if simulation_override or preference == BackendPreference.SIMULATION:
        return SimulationBackend(screen), None

    errors: list[str] = []

    if preference in (BackendPreference.AUTO, BackendPreference.UINPUT):
        try:
            return UInputAbsBackend(screen), None
        except Exception as exc:
            errors.append(f"uinput: {exc}")
            if preference == BackendPreference.UINPUT:
                return SimulationBackend(screen), f"Không thể mở uinput ({exc}); đã chuyển sang Mô phỏng."

    if preference in (BackendPreference.AUTO, BackendPreference.YDOTOOL):
        try:
            return YdotoolBackend(screen), None
        except Exception as exc:
            errors.append(f"ydotool: {exc}")
            if preference == BackendPreference.YDOTOOL:
                return SimulationBackend(screen), f"Không thể dùng ydotool ({exc}); đã chuyển sang Mô phỏng."

    detail = "; ".join(errors) if errors else "Không có backend khả dụng"
    return (
        SimulationBackend(screen),
        f"Không thể kết nối thiết bị input thật ({detail}). Đang dùng chế độ Mô phỏng.",
    )
