"""Global keyboard hotkeys and optional manual-mouse fail-safe.

Linux reads physical devices through evdev, so it can tell the user's mouse from ours.
Windows and macOS only expose the shared cursor, so there the fail-safe compares it
with where the engine last put it.
"""

from __future__ import annotations

import ctypes
import math
import os
import selectors
import sys
import threading
from collections.abc import Callable
from typing import Any

from .input_backend import (
    MACOS_PERMISSION_MESSAGE,
    MSG,
    VIRTUAL_DEVICE_NAME,
    CGEventTapCallBack,
    get_cursor_position,
    load_application_services,
    load_user32,
)

IGNORED_DEVICE_NAMES = {
    VIRTUAL_DEVICE_NAME.lower(),
    "ydotoold virtual device",
}

GLOBAL_READY_MESSAGE = "Phím tắt toàn cục: F6 • F7 • F8"

POLL_SEC = 0.03
FAILSAFE_DISTANCE_PX = 45.0
FAILSAFE_SAMPLES = 2

# Windows: hotkey id == virtual-key code of F6/F7/F8
WIN32_KEYS = {0x75: "F6", 0x76: "F7", 0x77: "F8"}
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001

# macOS: hardware key codes of F6/F7/F8
MACOS_KEYS = {0x61: "F6", 0x62: "F7", 0x64: "F8"}
kCGSessionEventTap = 1
kCGHeadInsertEventTap = 0
kCGEventTapOptionListenOnly = 1
kCGEventKeyDown = 10
kCGEventTapDisabledByTimeout = 0xFFFFFFFE
kCGEventTapDisabledByUserInput = 0xFFFFFFFF
kCGKeyboardEventAutorepeat = 8
kCGKeyboardEventKeycode = 9

Position = tuple[float, float]


def _distance_to_segment(p: Position, a: Position, b: Position) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.dist(p, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length_sq))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


class GlobalInputMonitor:
    """Listens for global hotkeys (F6/F7/F8), whichever window is focused.

    Also supports an optional fail-safe that fires when the user physically moves
    their real mouse or touchpad while the auto-clicker is running.
    """

    def __init__(
        self,
        on_toggle_start_stop: Callable[[], None],
        on_capture_position: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_manual_mouse_move: Callable[[], None],
        expected_pos_provider: Callable[[], Position | None] | None = None,
        platform: str | None = None,
    ) -> None:
        self._on_toggle_start_stop = on_toggle_start_stop
        self._on_capture_position = on_capture_position
        self._on_toggle_pause = on_toggle_pause
        self._on_manual_mouse_move = on_manual_mouse_move
        self._expected_pos_provider = expected_pos_provider
        self._platform = platform or sys.platform
        self._key_actions = {
            "F6": on_toggle_start_stop,
            "F7": on_capture_position,
            "F8": on_toggle_pause,
        }
        self._last_expected: Position | None = None
        self._deviating_samples = 0

        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._wake_r: int | None = None
        self._wake_w: int | None = None

        self._failsafe_armed = False
        self._failsafe_lock = threading.Lock()
        self._motion_accum = 0.0
        self._last_abs_touch: dict[int, tuple[int | None, int | None]] = {}

        self.available: bool = False
        self.keyboard_count: int = 0
        self.pointer_count: int = 0
        self.status_message: str = "Chưa khởi động"

    def set_failsafe_armed(self, armed: bool) -> None:
        """Arm or disarm the physical mouse movement fail-safe."""
        with self._failsafe_lock:
            self._failsafe_armed = bool(armed)
            self._motion_accum = 0.0
            self._last_abs_touch.clear()
            self._last_expected = None
            self._deviating_samples = 0

    def start(self) -> bool:
        """Start the background listener. Returns True if global hotkeys are active."""
        if self._thread is not None and self._thread.is_alive():
            return self.available
        if self._platform == "win32":
            return self._start_native(self._run_win32)
        if self._platform == "darwin":
            return self._start_native(self._run_macos)
        return self._start_evdev()

    # ------------------------------------------------------------------
    # Windows & macOS
    # ------------------------------------------------------------------
    def _start_native(self, run: Callable[[threading.Event], None]) -> bool:
        """Run a listener thread and wait until it knows whether hotkeys work.

        Both OSes deliver hotkeys only to the thread that asked for them.
        """
        self.available = False
        self._stop_event.clear()
        ready = threading.Event()

        def guarded() -> None:
            try:
                run(ready)
            except Exception as exc:
                self.available = False
                self.status_message = f"Phím tắt chỉ dùng được trong cửa sổ: F6 • F7 • F8 ({exc})"
            finally:
                ready.set()

        self._thread = threading.Thread(target=guarded, name="GlobalInputMonitor", daemon=True)
        self._thread.start()
        ready.wait(3.0)
        return self.available

    def _run_win32(self, ready: threading.Event) -> None:
        user32 = load_user32()
        registered = [
            vk for vk in WIN32_KEYS if user32.RegisterHotKey(None, vk, MOD_NOREPEAT, vk)
        ]
        try:
            taken = [name for vk, name in WIN32_KEYS.items() if vk not in registered]
            self.available = not taken
            self.status_message = (
                GLOBAL_READY_MESSAGE
                if not taken
                else f"Ứng dụng khác đang dùng phím {', '.join(taken)}; "
                "phím đó chỉ hoạt động trong cửa sổ Auto-Clicker"
            )
            ready.set()

            msg = MSG()
            while not self._stop_event.wait(POLL_SEC):
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_HOTKEY:
                        self._press(WIN32_KEYS.get(msg.wParam))
                self._poll_failsafe()
        finally:
            for vk in registered:
                user32.UnregisterHotKey(None, vk)

    def _run_macos(self, ready: threading.Event) -> None:
        lib = load_application_services()
        if not lib.AXIsProcessTrusted():
            # Real clicks need the same permission, so there is no fail-safe to run either.
            self.status_message = (
                f"Phím tắt chỉ dùng được trong cửa sổ: F6 • F7 • F8. {MACOS_PERMISSION_MESSAGE}"
            )
            return

        pressed: list[str] = []
        tap: Any = None

        def on_event(_proxy: Any, kind: int, event: Any, _info: Any) -> Any:
            # macOS disables slow taps, so only take note of the key here.
            if kind in (kCGEventTapDisabledByTimeout, kCGEventTapDisabledByUserInput):
                lib.CGEventTapEnable(tap, True)
            elif kind == kCGEventKeyDown and not lib.CGEventGetIntegerValueField(
                event, kCGKeyboardEventAutorepeat
            ):
                code = lib.CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode)
                if code in MACOS_KEYS:
                    pressed.append(MACOS_KEYS[code])
            return event

        callback = CGEventTapCallBack(on_event)  # must outlive the tap
        source: Any = None
        tap = lib.CGEventTapCreate(
            kCGSessionEventTap,
            kCGHeadInsertEventTap,
            kCGEventTapOptionListenOnly,
            1 << kCGEventKeyDown,
            callback,
            None,
        )
        try:
            if tap:
                source = lib.CFMachPortCreateRunLoopSource(None, tap, 0)
                mode = ctypes.c_void_p.in_dll(lib, "kCFRunLoopDefaultMode")
                lib.CFRunLoopAddSource(lib.CFRunLoopGetCurrent(), source, mode)
                lib.CGEventTapEnable(tap, True)
                self.available = True
                self.status_message = GLOBAL_READY_MESSAGE
            else:
                self.status_message = (
                    "Phím tắt chỉ dùng được trong cửa sổ: F6 • F7 • F8. Hãy bật Auto-Clicker trong "
                    "System Settings → Privacy & Security → Input Monitoring"
                )
            ready.set()

            while not self._stop_event.is_set():
                if tap:
                    lib.CFRunLoopRunInMode(mode, POLL_SEC, False)
                    while pressed:
                        self._press(pressed.pop(0))
                else:
                    self._stop_event.wait(POLL_SEC)
                self._poll_failsafe()
        finally:
            if tap:
                lib.CFMachPortInvalidate(tap)
                if source:
                    lib.CFRelease(source)
                lib.CFRelease(tap)

    def _press(self, key: str | None) -> None:
        action = self._key_actions.get(key or "")
        if action is not None:
            self._safe_call(action)

    def _poll_failsafe(self) -> None:
        """Fire once the cursor has clearly left the path the engine is driving it along."""
        with self._failsafe_lock:
            if not self._failsafe_armed or self._expected_pos_provider is None:
                return
        # Both calls below may take other locks, so ours must not be held here.
        expected = self._expected_pos_provider()
        actual = get_cursor_position(self._platform)
        if expected is None or actual is None:
            return

        with self._failsafe_lock:
            if not self._failsafe_armed:
                return
            # The engine covers a lot of ground between samples. Anywhere along that
            # stretch is our own movement, not the user's.
            previous = self._last_expected or expected
            self._last_expected = expected
            if _distance_to_segment(actual, previous, expected) <= FAILSAFE_DISTANCE_PX:
                self._deviating_samples = 0
                return
            self._deviating_samples += 1
            if self._deviating_samples < FAILSAFE_SAMPLES:
                return
            self._failsafe_armed = False
            self._deviating_samples = 0
        self._safe_call(self._on_manual_mouse_move)

    # ------------------------------------------------------------------
    # Linux
    # ------------------------------------------------------------------
    def _start_evdev(self) -> bool:
        try:
            import evdev
            from evdev import ecodes
        except Exception as exc:
            self.available = False
            self.status_message = f"Không có evdev ({exc}) — dùng phím tắt trong cửa sổ"
            return False

        keyboards: list[evdev.InputDevice] = []
        pointers: list[evdev.InputDevice] = []

        for path in evdev.list_devices():
            try:
                dev = evdev.InputDevice(path)
            except Exception:
                continue

            if dev.name.lower() in IGNORED_DEVICE_NAMES:
                dev.close()
                continue

            caps = dev.capabilities()
            keys = set(caps.get(ecodes.EV_KEY, []))
            rels = set(caps.get(ecodes.EV_REL, []))
            abs_codes = {code for code, _ in caps.get(ecodes.EV_ABS, [])}

            is_kbd = ecodes.KEY_F6 in keys and ecodes.KEY_F7 in keys
            is_ptr = (ecodes.REL_X in rels and ecodes.REL_Y in rels) or (
                ecodes.BTN_TOOL_FINGER in keys and ecodes.ABS_X in abs_codes
            )

            if is_kbd:
                keyboards.append(dev)
            elif is_ptr:
                pointers.append(dev)
            else:
                dev.close()

        self.keyboard_count = len(keyboards)
        self.pointer_count = len(pointers)

        if not keyboards and not pointers:
            self.available = False
            self.status_message = "Không đọc được /dev/input (dùng phím tắt trong cửa sổ)"
            return False

        self.available = len(keyboards) > 0
        if self.available:
            self.status_message = "Phím tắt toàn cục: F6 Chạy/Dừng • F7 Lưu vị trí • F8 Tạm dừng"
        else:
            self.status_message = "Phím tắt trong cửa sổ: F6 • F7 • F8"

        self._stop_event.clear()
        self._wake_r, self._wake_w = os.pipe()
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(keyboards, pointers),
            name="GlobalInputMonitor",
            daemon=True,
        )
        self._thread.start()
        return self.available

    def _run_loop(self, keyboards: list, pointers: list) -> None:
        from evdev import ecodes

        sel = selectors.DefaultSelector()
        devices = [*keyboards, *pointers]
        kbd_fds = {d.fd for d in keyboards}
        ptr_fds = {d.fd for d in pointers}

        try:
            if self._wake_r is not None:
                sel.register(self._wake_r, selectors.EVENT_READ, data=None)
            for dev in devices:
                sel.register(dev.fd, selectors.EVENT_READ, data=dev)

            while not self._stop_event.is_set():
                events = sel.select(timeout=0.5)
                for key, _ in events:
                    if key.fileobj == self._wake_r:
                        try:
                            os.read(self._wake_r, 64)
                        except OSError:
                            pass
                        continue

                    dev = key.data
                    if dev is None:
                        continue

                    try:
                        for ev in dev.read():
                            if dev.fd in kbd_fds and ev.type == ecodes.EV_KEY and ev.value == 1:
                                if ev.code == ecodes.KEY_F6:
                                    self._safe_call(self._on_toggle_start_stop)
                                elif ev.code == ecodes.KEY_F7:
                                    self._safe_call(self._on_capture_position)
                                elif ev.code == ecodes.KEY_F8:
                                    self._safe_call(self._on_toggle_pause)
                            elif dev.fd in ptr_fds:
                                self._handle_pointer_event(dev.fd, ev, ecodes)
                    except OSError:
                        # Device unplugged or temporarily unavailable
                        try:
                            sel.unregister(dev.fd)
                        except Exception:
                            pass
        finally:
            sel.close()
            for dev in devices:
                try:
                    dev.close()
                except Exception:
                    pass

    def _handle_pointer_event(self, fd: int, ev, ecodes) -> None:
        with self._failsafe_lock:
            if not self._failsafe_armed:
                return

            delta = 0.0
            if ev.type == ecodes.EV_REL and ev.code in (ecodes.REL_X, ecodes.REL_Y):
                delta = abs(float(ev.value))
            elif ev.type == ecodes.EV_ABS and ev.code in (ecodes.ABS_X, ecodes.ABS_Y):
                prev_x, prev_y = self._last_abs_touch.get(fd, (None, None))
                if ev.code == ecodes.ABS_X:
                    if prev_x is not None:
                        delta = abs(ev.value - prev_x) * 0.25
                    self._last_abs_touch[fd] = (ev.value, prev_y)
                else:
                    if prev_y is not None:
                        delta = abs(ev.value - prev_y) * 0.25
                    self._last_abs_touch[fd] = (prev_x, ev.value)
            elif ev.type == ecodes.EV_KEY and ev.code == ecodes.BTN_TOUCH and ev.value == 0:
                self._last_abs_touch.pop(fd, None)

            if delta <= 0:
                return

            self._motion_accum += delta
            if self._motion_accum >= 45.0:
                self._failsafe_armed = False
                self._motion_accum = 0.0
                self._last_abs_touch.clear()
                trigger = True
            else:
                trigger = False

        if trigger:
            self._safe_call(self._on_manual_mouse_move)

    @staticmethod
    def _safe_call(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:
            pass

    def stop(self) -> None:
        """Stop the background monitor thread cleanly."""
        self._stop_event.set()
        if self._wake_w is not None:
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self._thread = None
        for fd in (self._wake_r, self._wake_w):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self._wake_r = None
        self._wake_w = None
