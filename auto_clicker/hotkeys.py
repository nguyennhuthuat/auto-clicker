"""Global keyboard hotkeys and optional manual-mouse fail-safe via Linux evdev."""

from __future__ import annotations

import os
import selectors
import threading
from collections.abc import Callable

from .input_backend import VIRTUAL_DEVICE_NAME

IGNORED_DEVICE_NAMES = {
    VIRTUAL_DEVICE_NAME.lower(),
    "ydotoold virtual device",
}


class GlobalInputMonitor:
    """Listens to physical keyboards for global hotkeys (F6/F7/F8) on Wayland/X11.

    Also supports an optional fail-safe that fires when the user physically moves
    their real mouse or touchpad while the auto-clicker is running.
    """

    def __init__(
        self,
        on_toggle_start_stop: Callable[[], None],
        on_capture_position: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_manual_mouse_move: Callable[[], None],
    ) -> None:
        self._on_toggle_start_stop = on_toggle_start_stop
        self._on_capture_position = on_capture_position
        self._on_toggle_pause = on_toggle_pause
        self._on_manual_mouse_move = on_manual_mouse_move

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

    def start(self) -> bool:
        """Start background evdev listener. Returns True if global hotkeys are active."""
        if self._thread is not None and self._thread.is_alive():
            return self.available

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
