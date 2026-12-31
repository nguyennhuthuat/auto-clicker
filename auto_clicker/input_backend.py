"""OS mouse input backends: Windows, macOS, Linux (uinput, ydotool), and simulation."""

from __future__ import annotations

import ctypes
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from .models import BackendPreference, ScreenGeometry

VIRTUAL_DEVICE_NAME = "auto-clicker-abs-pointer"


def detect_screen_geometry_fallback(platform: str | None = None) -> ScreenGeometry:
    """Desktop bounds without a UI toolkit: user32, CoreGraphics, or xrandr on Linux."""
    platform = platform or sys.platform
    if platform in ("win32", "darwin"):
        try:
            if platform == "win32":
                return detect_win32_screen_geometry()
            return detect_macos_screen_geometry()
        except Exception:
            return ScreenGeometry()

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

    def get_cursor_position(self) -> tuple[float, float]:
        """Where the pointer is now, or where it was last put if the OS cannot tell."""
        return self.last_position()

    def sync_position(self) -> None:
        """Catch up with pointer movement the user made since the last action."""
        try:
            self.set_known_position(*self.get_cursor_position())
        except Exception:
            pass  # keep the last known position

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
        """Inverse of libinput's ``value * size / (ABS_MAX + 1)``.

        Rounding up keeps the result from landing a hair before the requested pixel.
        """
        cx, cy = self._screen.clamp(x, y)

        def scale(offset: float, size: int) -> int:
            return min(self.ABS_MAX, math.ceil(offset * (self.ABS_MAX + 1) / size))

        return (
            scale(cx - self._screen.x, self._screen.width),
            scale(cy - self._screen.y, self._screen.height),
        )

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


# ----------------------------------------------------------------------
# Windows (user32)
# ----------------------------------------------------------------------
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
WIN32_ABS_MAX = 65535


# Fixed-width fields keep the Win32 layout identical on every OS, so it is testable.
class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT)]  # the largest member of the Win32 union


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", _INPUTUNION)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint32),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt", POINT),
        ("lPrivate", ctypes.c_uint32),
    ]


def _bind(lib: Any, signatures: dict[str, tuple[list, Any]]) -> Any:
    for name, (argtypes, restype) in signatures.items():
        function = getattr(lib, name)
        function.argtypes = argtypes
        function.restype = restype
    return lib


@lru_cache(maxsize=1)
def load_user32() -> Any:
    """Load user32 with typed signatures. Raises on anything but Windows."""
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        raise RuntimeError("user32 chỉ có trên Windows")
    u32, handle, flag = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int
    return _bind(
        loader("user32"),
        {
            "GetSystemMetrics": ([ctypes.c_int], ctypes.c_int),
            "GetCursorPos": ([ctypes.POINTER(POINT)], flag),
            "SendInput": ([u32, ctypes.POINTER(INPUT), ctypes.c_int], u32),
            "RegisterHotKey": ([handle, ctypes.c_int, u32, u32], flag),
            "UnregisterHotKey": ([handle, ctypes.c_int], flag),
            "PeekMessageW": ([ctypes.POINTER(MSG), handle, u32, u32, u32], flag),
        },
    )


def enable_windows_dpi_awareness() -> bool:
    """Make this process use physical pixels, so coordinates are exact when scaled.

    Must run before any window is created. Harmless to repeat, or to call on other OSes.
    """
    try:
        user32 = load_user32()
    except Exception:
        return False
    try:
        set_context = user32.SetProcessDpiAwarenessContext  # Windows 10 1703+
        set_context.argtypes = [ctypes.c_void_p]
        set_context.restype = ctypes.c_int
        if set_context(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return True
    except (AttributeError, OSError):
        pass
    try:
        return bool(user32.SetProcessDPIAware())
    except (AttributeError, OSError):
        return False


@contextmanager
def win32_physical_pixels(user32: Any) -> Iterator[None]:
    """Make Windows answer the calling thread in physical pixels.

    The process-wide setting is refused when something else already chose one. The app
    would then see scaled coordinates while the picker process sees physical ones.
    """
    try:
        set_context = user32.SetThreadDpiAwarenessContext  # Windows 10 1607+
    except AttributeError:
        yield
        return
    set_context.argtypes = [ctypes.c_void_p]
    set_context.restype = ctypes.c_void_p
    previous = set_context(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    try:
        yield
    finally:
        if previous:
            set_context(previous)


def detect_win32_screen_geometry() -> ScreenGeometry:
    """Bounds of the virtual desktop, which spans every monitor.

    The origin is negative when a monitor sits left of or above the primary one.
    """
    user32 = load_user32()
    with win32_physical_pixels(user32):
        x, y, width, height = (
            user32.GetSystemMetrics(index)
            for index in (
                SM_XVIRTUALSCREEN,
                SM_YVIRTUALSCREEN,
                SM_CXVIRTUALSCREEN,
                SM_CYVIRTUALSCREEN,
            )
        )
    if width <= 0 or height <= 0:
        raise RuntimeError("Windows không trả về kích thước màn hình")
    return ScreenGeometry(x=x, y=y, width=width, height=height)


def map_logical_to_win32_abs(x: float, y: float, screen: ScreenGeometry) -> tuple[int, int]:
    """Map a coordinate onto SendInput's 0..65535 range across the virtual desktop.

    Windows converts back with ``value * size // 65536``. Rounding up here makes that
    land on exactly the requested pixel; rounding to nearest can fall one pixel short.
    """
    cx, cy = screen.clamp(x, y)

    def scale(offset: int, size: int) -> int:
        span = max(1, size - 1)
        return max(0, min(WIN32_ABS_MAX, -(-offset * WIN32_ABS_MAX // span)))

    return (
        scale(int(round(cx)) - screen.x, screen.width),
        scale(int(round(cy)) - screen.y, screen.height),
    )


def win32_cursor_position() -> tuple[float, float]:
    point = POINT()
    user32 = load_user32()
    with win32_physical_pixels(user32):
        ok = user32.GetCursorPos(ctypes.byref(point))
    if not ok:
        raise RuntimeError("Windows không cho đọc vị trí chuột lúc này")
    return float(point.x), float(point.y)


class Win32Backend(MouseBackend):
    """Native Windows pointer control through SendInput."""

    name = "win32"
    description = "Windows Native (SendInput)"
    preferred_hz = 90

    def __init__(self, screen: ScreenGeometry) -> None:
        super().__init__(screen)
        self._user32 = load_user32()
        self._button_down = False
        self.sync_position()

    def get_cursor_position(self) -> tuple[float, float]:
        return win32_cursor_position()

    def _send(self, flags: int, dx: int = 0, dy: int = 0) -> None:
        events = (INPUT * 1)()
        events[0].type = INPUT_MOUSE
        events[0].mi = MOUSEINPUT(dx=dx, dy=dy, dwFlags=flags)
        if self._user32.SendInput(1, events, ctypes.sizeof(INPUT)) != 1:
            raise RuntimeError(
                "Windows đang chặn điều khiển chuột (màn hình khóa hoặc hộp thoại quản trị)."
            )

    def move_to(self, x: float, y: float) -> None:
        with self._lock:
            cx, cy = self._screen.clamp(x, y)
            try:
                # Windows maps onto the current desktop, which changes when a monitor is
                # plugged in or its resolution is switched while the app is open.
                desktop = detect_win32_screen_geometry()
            except RuntimeError:
                desktop = self._screen
            dx, dy = map_logical_to_win32_abs(cx, cy, desktop)
            self._send(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, dx, dy)
            self._last_pos = (cx, cy)

    def left_down(self) -> None:
        with self._lock:
            self._send(MOUSEEVENTF_LEFTDOWN)
            self._button_down = True

    def left_up(self) -> None:
        with self._lock:
            self._send(MOUSEEVENTF_LEFTUP)
            self._button_down = False

    def close(self) -> None:
        if self._button_down:
            try:
                self.left_up()
            except RuntimeError:
                pass


# ----------------------------------------------------------------------
# macOS (CoreGraphics)
# ----------------------------------------------------------------------
APPLICATION_SERVICES = (
    "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
)
MACOS_PERMISSION_MESSAGE = (
    "Cần cấp quyền Trợ năng (Accessibility) cho Auto-Clicker trong "
    "System Settings → Privacy & Security → Accessibility"
)

# Names follow Apple's headers.
kCGHIDEventTap = 0
kCGEventLeftMouseDown = 1
kCGEventLeftMouseUp = 2
kCGEventMouseMoved = 5
kCGMouseButtonLeft = 0
kCGMouseEventClickState = 1

MAX_DISPLAYS = 32
DOUBLE_CLICK_SEC = 0.5
DOUBLE_CLICK_DISTANCE = 4.0


class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CGRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_double),
        ("y", ctypes.c_double),
        ("width", ctypes.c_double),
        ("height", ctypes.c_double),
    ]


# (proxy, event type, event, user info) -> event
CGEventTapCallBack = ctypes.CFUNCTYPE(
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p
)


class AccessibilityPermissionError(RuntimeError):
    """macOS has not granted this app permission to control the computer."""


@lru_cache(maxsize=1)
def load_application_services() -> Any:
    """Load CoreGraphics + CoreFoundation with typed signatures. Raises off macOS."""
    ref, u32, i64 = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64
    u32_ptr = ctypes.POINTER(u32)
    return _bind(
        ctypes.CDLL(APPLICATION_SERVICES),
        {
            "AXIsProcessTrusted": ([], ctypes.c_bool),
            "CGMainDisplayID": ([], u32),
            "CGDisplayBounds": ([u32], CGRect),
            "CGGetActiveDisplayList": ([u32, u32_ptr, u32_ptr], ctypes.c_int32),
            "CGEventCreate": ([ref], ref),
            "CGEventGetLocation": ([ref], CGPoint),
            "CGEventCreateMouseEvent": ([ref, u32, CGPoint, u32], ref),
            "CGEventSetIntegerValueField": ([ref, u32, i64], None),
            "CGEventGetIntegerValueField": ([ref, u32], i64),
            "CGEventPost": ([u32, ref], None),
            "CGEventTapCreate": (
                [u32, u32, u32, ctypes.c_uint64, CGEventTapCallBack, ref],
                ref,
            ),
            "CGEventTapEnable": ([ref, ctypes.c_bool], None),
            "CFMachPortCreateRunLoopSource": ([ref, ref, ctypes.c_long], ref),
            "CFMachPortInvalidate": ([ref], None),
            "CFRunLoopGetCurrent": ([], ref),
            "CFRunLoopAddSource": ([ref, ref, ref], None),
            "CFRunLoopRunInMode": ([ref, ctypes.c_double, ctypes.c_bool], ctypes.c_int32),
            "CFRelease": ([ref], None),
        },
    )


def detect_macos_screen_geometry() -> ScreenGeometry:
    """Union of all active displays, in global points (origin: main display's top left)."""
    lib = load_application_services()
    ids = (ctypes.c_uint32 * MAX_DISPLAYS)()
    count = ctypes.c_uint32()
    if lib.CGGetActiveDisplayList(MAX_DISPLAYS, ids, ctypes.byref(count)) == 0 and count.value:
        displays = list(ids[: count.value])
    else:
        displays = [lib.CGMainDisplayID()]
    rects = [lib.CGDisplayBounds(display) for display in displays]
    left = min(rect.x for rect in rects)
    top = min(rect.y for rect in rects)
    right = max(rect.x + rect.width for rect in rects)
    bottom = max(rect.y + rect.height for rect in rects)
    if right <= left or bottom <= top:
        raise RuntimeError("macOS không trả về kích thước màn hình")
    return ScreenGeometry(
        x=int(round(left)),
        y=int(round(top)),
        width=int(round(right - left)),
        height=int(round(bottom - top)),
    )


def macos_cursor_position() -> tuple[float, float]:
    lib = load_application_services()
    event = lib.CGEventCreate(None)
    if not event:
        raise RuntimeError("macOS không cho đọc vị trí chuột lúc này")
    try:
        point = lib.CGEventGetLocation(event)
        return float(point.x), float(point.y)
    finally:
        lib.CFRelease(event)


class MacOSBackend(MouseBackend):
    """Native macOS pointer control through CoreGraphics events."""

    name = "macos"
    description = "macOS Native (CoreGraphics)"
    preferred_hz = 90

    def __init__(self, screen: ScreenGeometry) -> None:
        super().__init__(screen)
        self._lib = load_application_services()
        # Without this permission macOS silently drops every posted event.
        if not self._lib.AXIsProcessTrusted():
            raise AccessibilityPermissionError(MACOS_PERMISSION_MESSAGE)
        self._button_down = False
        self._click_state = 0
        self._last_down_at = -math.inf
        self._last_down_pos = (0.0, 0.0)
        self.sync_position()

    def get_cursor_position(self) -> tuple[float, float]:
        return macos_cursor_position()

    def _post(self, kind: int, pos: tuple[float, float], click_state: int = 0) -> None:
        event = self._lib.CGEventCreateMouseEvent(None, kind, CGPoint(*pos), kCGMouseButtonLeft)
        if not event:
            raise RuntimeError("macOS không tạo được sự kiện chuột.")
        try:
            if click_state:
                self._lib.CGEventSetIntegerValueField(event, kCGMouseEventClickState, click_state)
            self._lib.CGEventPost(kCGHIDEventTap, event)
        finally:
            self._lib.CFRelease(event)

    def move_to(self, x: float, y: float) -> None:
        with self._lock:
            pos = self._screen.clamp(x, y)
            self._post(kCGEventMouseMoved, pos)
            self._last_pos = pos

    def left_down(self) -> None:
        with self._lock:
            # Apps recognise a double click by this counter, not by timing the events.
            now = time.monotonic()
            repeated = (
                now - self._last_down_at <= DOUBLE_CLICK_SEC
                and math.dist(self._last_pos, self._last_down_pos) <= DOUBLE_CLICK_DISTANCE
            )
            self._click_state = self._click_state + 1 if repeated else 1
            self._last_down_at = now
            self._last_down_pos = self._last_pos
            self._post(kCGEventLeftMouseDown, self._last_pos, self._click_state)
            self._button_down = True

    def left_up(self) -> None:
        with self._lock:
            self._post(kCGEventLeftMouseUp, self._last_pos, max(1, self._click_state))
            self._button_down = False

    def close(self) -> None:
        if self._button_down:
            try:
                self.left_up()
            except RuntimeError:
                pass


# ----------------------------------------------------------------------
# Platform selection
# ----------------------------------------------------------------------
def get_cursor_position(platform: str | None = None) -> tuple[float, float] | None:
    """Live pointer position on Windows/macOS, or None when the OS cannot tell."""
    platform = platform or sys.platform
    try:
        if platform == "win32":
            return win32_cursor_position()
        if platform == "darwin":
            return macos_cursor_position()
    except Exception:
        pass
    return None


def available_backends_for_platform(platform: str | None = None) -> list[dict[str, str]]:
    """Backend choices worth showing to a user of the given (default: current) OS."""
    platform = platform or sys.platform
    if platform == "win32":
        native = [("win32", Win32Backend.description)]
    elif platform == "darwin":
        native = [("macos", MacOSBackend.description)]
    else:
        native = [("uinput", "uinput tuyệt đối"), ("ydotool", "ydotool")]
    choices = [("auto", "Tự động"), *native, ("simulation", "Mô phỏng")]
    return [{"value": value, "label": label} for value, label in choices]


def create_backend(
    preference: BackendPreference,
    screen: ScreenGeometry,
    simulation_override: bool = False,
    platform: str | None = None,
) -> tuple[MouseBackend, str | None]:
    """Instantiate the best available MouseBackend for the current OS.

    Returns:
        (backend_instance, warning_message_or_None)
    """
    if simulation_override or preference == BackendPreference.SIMULATION:
        return SimulationBackend(screen), None

    # Listed in the order AUTO tries them.
    platform = platform or sys.platform
    if platform == "win32":
        os_name = "Windows"
        candidates = {BackendPreference.WIN32: Win32Backend}
    elif platform == "darwin":
        os_name = "macOS"
        candidates = {BackendPreference.MACOS: MacOSBackend}
    else:
        os_name = "Linux"
        candidates = {
            BackendPreference.UINPUT: UInputAbsBackend,
            BackendPreference.YDOTOOL: YdotoolBackend,
        }

    if preference != BackendPreference.AUTO:
        if preference not in candidates:
            return SimulationBackend(screen), (
                f"Backend {preference.value} không dùng được trên {os_name}; "
                "đã chuyển sang Mô phỏng. Hãy chọn “Tự động”."
            )
        candidates = {preference: candidates[preference]}

    errors: list[str] = []
    for kind, backend_class in candidates.items():
        try:
            return backend_class(screen), None
        except AccessibilityPermissionError as exc:
            return SimulationBackend(screen), (
                f"{exc}, rồi mở lại ứng dụng. Đang dùng chế độ Mô phỏng."
            )
        except Exception as exc:
            errors.append(f"{kind.value}: {exc}")

    return (
        SimulationBackend(screen),
        f"Không thể kết nối thiết bị input thật ({'; '.join(errors)}). "
        "Đang dùng chế độ Mô phỏng.",
    )
