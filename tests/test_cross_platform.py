"""Tests for the Windows/macOS code paths and packaging, runnable on any OS.

The OS libraries are replaced by fakes that receive the real ctypes structures, so no
test moves the pointer or registers a hotkey.
"""

from __future__ import annotations

import ast
import ctypes
import io
import json
import os
import queue
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from auto_clicker import __main__ as cli
from auto_clicker import hotkeys, input_backend, picker, picker_tk
from auto_clicker.controller import AutoClickerController
from auto_clicker.input_backend import (
    MACOS_PERMISSION_MESSAGE,
    CGPoint,
    CGRect,
    MacOSBackend,
    UInputAbsBackend,
    Win32Backend,
    available_backends_for_platform,
    create_backend,
    detect_screen_geometry_fallback,
    map_logical_to_win32_abs,
)
from auto_clicker.models import BackendPreference, SavedPoint, ScreenGeometry
from auto_clicker.storage import default_config_path

ROOT = Path(__file__).resolve().parents[1]
MOVE_ABS_VIRTUAL = 0x0001 | 0x8000 | 0x4000


class FakeUser32:
    """Behaves like Windows: SendInput moves the cursor GetCursorPos reports."""

    def __init__(self, x: int = 0, y: int = 0, width: int = 1920, height: int = 1080) -> None:
        self.metrics = {76: x, 77: y, 78: width, 79: height}
        self.cursor = (x + width // 2, y + height // 2)
        self.sent: list[tuple[int, int, int]] = []
        self.blocked = False
        self.taken_keys: set[int] = set()
        self.registered: dict[int, tuple[int, int]] = {}
        self.messages: queue.Queue = queue.Queue()

    def GetSystemMetrics(self, index):
        return self.metrics[index]

    def GetCursorPos(self, ref):
        ref._obj.x, ref._obj.y = self.cursor
        return 1

    def SendInput(self, count, events, size):
        assert count == 1 and size == ctypes.sizeof(input_backend.INPUT)
        if self.blocked:
            return 0
        assert events[0].type == 0
        mi = events[0].mi
        self.sent.append((mi.dwFlags, mi.dx, mi.dy))
        if mi.dwFlags & 0x0001:
            self.cursor = to_pixel((mi.dx, mi.dy), self.metrics)
        return 1

    def RegisterHotKey(self, hwnd, key_id, modifiers, vk):
        if vk in self.taken_keys:
            return 0
        self.registered[key_id] = (modifiers, vk)
        return 1

    def UnregisterHotKey(self, hwnd, key_id):
        return int(self.registered.pop(key_id, None) is not None)

    def PeekMessageW(self, ref, hwnd, low, high, remove):
        try:
            ref._obj.message, ref._obj.wParam = self.messages.get_nowait()
        except queue.Empty:
            return 0
        return 1


def to_pixel(absolute: tuple[int, int], metrics: dict[int, int]) -> tuple[int, int]:
    """How Windows converts 0..65535 back to pixels."""
    return (
        metrics[76] + absolute[0] * metrics[78] // 65536,
        metrics[77] + absolute[1] * metrics[79] // 65536,
    )


class FakeAppServices:
    """Records CoreGraphics events and checks that each one is released."""

    def __init__(self, trusted: bool = True) -> None:
        self.trusted = trusted
        self.cursor = (100.0, 200.0)
        self.displays = {1: CGRect(0, 0, 1440, 900)}
        self.posted: list[dict] = []
        self.live: dict[int, dict] = {}
        self._next = 1

    def _new(self, event: dict) -> int:
        handle, self._next = self._next, self._next + 1
        self.live[handle] = event
        return handle

    def AXIsProcessTrusted(self):
        return self.trusted

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, display):
        return self.displays[display]

    def CGGetActiveDisplayList(self, limit, ids, count_ref):
        for i, display in enumerate(self.displays):
            ids[i] = display
        count_ref._obj.value = len(self.displays)
        return 0

    def CGEventCreate(self, source):
        return self._new({})

    def CGEventGetLocation(self, event):
        assert event in self.live
        return CGPoint(*self.cursor)

    def CGEventCreateMouseEvent(self, source, kind, point, button):
        return self._new({"kind": kind, "pos": (point.x, point.y), "clicks": None})

    def CGEventSetIntegerValueField(self, event, field, value):
        assert field == 1
        self.live[event]["clicks"] = value

    def CGEventPost(self, tap, event):
        self.posted.append(self.live[event])

    def CGEventTapCreate(self, *args):
        return None  # as when Input Monitoring is denied

    def CFRelease(self, event):
        del self.live[event]


class FakeOSTestCase(unittest.TestCase):
    def use_windows(self, **kwargs) -> FakeUser32:
        fake = FakeUser32(**kwargs)
        for module in (input_backend, hotkeys):
            patcher = mock.patch.object(module, "load_user32", lambda: fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake

    def use_macos(self, **kwargs) -> FakeAppServices:
        fake = FakeAppServices(**kwargs)
        for module in (input_backend, hotkeys):
            patcher = mock.patch.object(module, "load_application_services", lambda: fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake


class TestWin32Mapping(unittest.TestCase):
    SCREENS = {
        "full hd": ScreenGeometry(0, 0, 1920, 1080),
        "scaled laptop": ScreenGeometry(0, 0, 1536, 864, scale=1.25),
        "4k": ScreenGeometry(0, 0, 3840, 2160),
        "monitor on the left": ScreenGeometry(-1920, 0, 3840, 1080),
        "monitor above": ScreenGeometry(0, -1440, 2560, 2520),
    }

    def test_corners_span_the_whole_range(self) -> None:
        for name, screen in self.SCREENS.items():
            with self.subTest(name):
                right, bottom = screen.x + screen.width - 1, screen.y + screen.height - 1
                self.assertEqual(map_logical_to_win32_abs(screen.x, screen.y, screen), (0, 0))
                self.assertEqual(map_logical_to_win32_abs(right, bottom, screen), (65535, 65535))

    def test_every_pixel_survives_the_round_trip(self) -> None:
        for name, s in self.SCREENS.items():
            metrics = {76: s.x, 77: s.y, 78: s.width, 79: s.height}
            with self.subTest(name):
                for x in range(s.x, s.x + s.width):
                    y = s.y + (x - s.x) % s.height
                    self.assertEqual(to_pixel(map_logical_to_win32_abs(x, y, s), metrics), (x, y))

    def test_outside_coordinates_are_clamped(self) -> None:
        screen = self.SCREENS["monitor on the left"]
        self.assertEqual(map_logical_to_win32_abs(-99999, -5, screen), (0, 0))
        self.assertEqual(map_logical_to_win32_abs(99999, 99999, screen), (65535, 65535))
        # The seam between both monitors is the middle of the range.
        self.assertAlmostEqual(map_logical_to_win32_abs(0, 0, screen)[0], 32768, delta=20)


class TestWin32Backend(FakeOSTestCase):
    def test_struct_layout_matches_windows(self) -> None:
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(input_backend.INPUT), 40)
            self.assertEqual(ctypes.sizeof(input_backend.MSG), 48)

    def test_move_and_click(self) -> None:
        fake = self.use_windows(x=-1920, width=3840)
        screen = detect_screen_geometry_fallback("win32")
        self.assertEqual((screen.x, screen.y, screen.width, screen.height), (-1920, 0, 3840, 1080))
        backend = Win32Backend(screen)
        self.assertEqual((backend.name, backend.preferred_hz), ("win32", 90))
        self.assertEqual(backend.last_position(), (0.0, 540.0))  # the live cursor

        backend.move_to(-1500, 300)
        self.assertEqual(fake.sent[0][0], MOVE_ABS_VIRTUAL)
        self.assertEqual(backend.get_cursor_position(), (-1500.0, 300.0))
        self.assertEqual(backend.last_position(), (-1500.0, 300.0))

        backend.left_click(0.005)
        self.assertEqual([flags for flags, _, _ in fake.sent[1:]], [0x0002, 0x0004])

    def test_resolution_change_keeps_clicks_on_target(self) -> None:
        fake = self.use_windows()
        backend = Win32Backend(ScreenGeometry(0, 0, 1920, 1080))
        fake.metrics.update({76: -1280, 78: 3200})  # a second monitor was plugged in
        backend.move_to(640, 480)
        self.assertEqual(fake.cursor, (640, 480))

    def test_close_releases_a_held_button(self) -> None:
        fake = self.use_windows()
        backend = Win32Backend(ScreenGeometry())
        backend.left_down()
        backend.close()
        backend.close()
        self.assertEqual([flags for flags, _, _ in fake.sent], [0x0002, 0x0004])

    def test_blocked_input_is_reported(self) -> None:
        fake = self.use_windows()
        backend = Win32Backend(ScreenGeometry())
        fake.blocked = True
        with self.assertRaisesRegex(RuntimeError, "Windows đang chặn"):
            backend.move_to(1, 1)

    def test_dpi_awareness(self) -> None:
        user32 = mock.Mock()
        user32.SetProcessDpiAwarenessContext.return_value = 1
        with mock.patch.object(input_backend, "load_user32", return_value=user32):
            self.assertTrue(input_backend.enable_windows_dpi_awareness())
            user32.SetProcessDpiAwarenessContext.assert_called_once_with(-4)
            user32.SetProcessDPIAware.assert_not_called()

            del user32.SetProcessDpiAwarenessContext  # Windows before 1703
            user32.SetProcessDPIAware.return_value = 1
            self.assertTrue(input_backend.enable_windows_dpi_awareness())
        with mock.patch.object(input_backend, "load_user32", side_effect=OSError):
            self.assertFalse(input_backend.enable_windows_dpi_awareness())


class TestWindowsCoordinateConsistency(FakeOSTestCase):
    """F7, the picker and SendInput must all count in physical pixels."""

    def test_dpi_awareness_comes_first(self) -> None:
        from auto_clicker.webui import launcher

        for argv, target, name in (
            (["--no-window"], launcher, "launch_webui"),
            (["--internal-picker", "--mode", "point"], picker_tk, "main"),
        ):
            order: list[str] = []
            with (
                self.subTest(argv),
                mock.patch.object(cli.sys, "platform", "win32"),
                mock.patch.object(
                    input_backend, "enable_windows_dpi_awareness", lambda: order.append("dpi")
                ),
                mock.patch.object(target, name, lambda *a, **k: order.append(name) or 0),
            ):
                self.assertEqual(cli.main(argv), 0)
            self.assertEqual(order, ["dpi", name])

    def test_entry_points_import_no_ui_toolkit_before_main(self) -> None:
        script = (
            "import runpy, sys; runpy.run_path(sys.argv[1], run_name='launch');"
            "print([m for m in ('tkinter', 'webview', 'auto_clicker.webui',"
            " 'auto_clicker.picker') if m in sys.modules])"
        )
        for entry in ("packaging/launch.py", "auto_clicker/__main__.py"):
            with self.subTest(entry):
                out = subprocess.run(
                    [sys.executable, "-c", script, str(ROOT / entry)],
                    env={**os.environ, "PYTHONPATH": str(ROOT)},
                    capture_output=True, text=True, timeout=30, check=True,
                ).stdout  # fmt: skip
                self.assertEqual(out.strip(), "[]")

    def test_physical_pixels_even_if_the_process_is_dpi_virtualized(self) -> None:
        fake = self.use_windows(width=1920, height=1080)
        physical = {"aware": False}

        def set_context(context):
            previous, physical["aware"] = physical["aware"], context == -4
            return -4 if previous else -1

        def metrics(index, original=fake.GetSystemMetrics):
            return original(index) if physical["aware"] else int(original(index) / 1.5)

        def cursor(ref):
            scale = 1 if physical["aware"] else 1.5
            ref._obj.x, ref._obj.y = (int(v / scale) for v in fake.cursor)
            return 1

        fake.SetThreadDpiAwarenessContext = mock.Mock(side_effect=set_context)
        fake.GetSystemMetrics, fake.GetCursorPos = metrics, cursor
        fake.cursor = (1500, 900)
        self.assertEqual(input_backend.get_cursor_position("win32"), (1500.0, 900.0))
        self.assertEqual(detect_screen_geometry_fallback("win32").width, 1920)
        self.assertFalse(physical["aware"], "the thread's own setting is restored")

    def tk_overlay(self, mode: str, events: list) -> tuple:
        """PickerOverlay's Windows branch on a fake Tk."""
        tk = mock.MagicMock()
        root, layer, canvas = tk.Tk.return_value, tk.Toplevel.return_value, tk.Canvas.return_value
        root.tk.call.return_value = "win32"
        root.winfo_screenwidth.return_value = 1920
        canvas.bbox.return_value = (0, 0, 10, 10)
        session = picker_tk.PickerSession(
            mode, ScreenGeometry(-2560, 0, 4480, 1440), [], events.append
        )
        with mock.patch.dict(sys.modules, {"tkinter": tk}):
            return picker_tk.PickerOverlay(session), root, layer

    def test_picker_reports_what_f7_would(self) -> None:
        fake = self.use_windows(x=-2560, width=4480, height=1440)
        wrong = mock.Mock(x_root=7, y_root=7, state=0)  # as if Tk scaled them
        with mock.patch.object(sys, "platform", "win32"):
            events: list = []
            overlay, root, _ = self.tk_overlay("point", events)
            fake.cursor = (-2000, 1300)
            overlay._on_press(wrong)
            root.destroy.assert_called_once()
            overlay._on_confirm(wrong)
            f7: list = []
            picker.TkSubprocessPicker("win32").open(
                "quick_capture", ScreenGeometry(), [], lambda *p: f7.append(p), None, mock.Mock()
            )
            self.assertEqual([(e["x"], e["y"]) for e in events], [*f7, *f7])

            backend = Win32Backend(detect_screen_geometry_fallback("win32"))
            fake.cursor = (0, 0)
            backend.move_to(*f7[0])
            self.assertEqual(fake.cursor, (-2000, 1300))

            events.clear()
            overlay, _, _ = self.tk_overlay("region", events)
            fake.cursor = (-100, 200)
            overlay._on_press(wrong)
            fake.cursor = (300, 50)
            overlay._on_motion(wrong)
            overlay._on_release(wrong)
            self.assertEqual(
                events, [{"type": "region", "x1": -100, "y1": 50, "x2": 300, "y2": 200}]
            )

    def test_drawing_layer_is_never_opaque(self) -> None:
        self.use_windows()
        with mock.patch.object(sys, "platform", "win32"):
            _, root, layer = self.tk_overlay("point", [])
        root.attributes.assert_any_call("-alpha", 0.22)
        layer.attributes.assert_any_call("-transparentcolor", picker_tk.KEY_COLOR)
        self.assertEqual(
            layer.configure.call_args.kwargs["background"], picker_tk.KEY_COLOR,
            "any other color would hide the desktop until the canvas is painted",
        )  # fmt: skip
        names = [call[0] for call in layer.mock_calls]
        self.assertGreater(
            names.index("deiconify"), len(names) - 1 - names[::-1].index("configure")
        )


class TestUInputMapping(unittest.TestCase):
    def test_every_logical_pixel_survives_the_round_trip(self) -> None:
        """libinput turns the value back into ``value * size / 65536`` logical pixels."""
        for screen in (
            ScreenGeometry(0, 0, 1536, 960, scale=2.0),
            ScreenGeometry(0, 0, 1920, 1080),
            ScreenGeometry(100, 50, 5376, 1440),
        ):
            backend = object.__new__(UInputAbsBackend)  # without creating a real device
            backend._screen = screen
            for i in range(screen.width):
                x, y = screen.x + i, screen.y + i % screen.height
                ax, ay = backend._logical_to_abs(x, y)
                self.assertLessEqual(max(ax, ay), 65535)
                back = (
                    screen.x + ax * screen.width / 65536,
                    screen.y + ay * screen.height / 65536,
                )
                for got, wanted in zip(back, (x, y), strict=True):
                    self.assertGreaterEqual(got, wanted)
                    self.assertLess(got - wanted, 0.1)


class TestMacOSBackend(FakeOSTestCase):
    def test_move_click_and_release(self) -> None:
        fake = self.use_macos()
        backend = MacOSBackend(ScreenGeometry(0, 0, 1440, 900))
        self.assertEqual((backend.name, backend.preferred_hz), ("macos", 90))
        self.assertEqual(backend.last_position(), (100.0, 200.0))
        self.assertEqual(backend.get_cursor_position(), (100.0, 200.0))

        backend.move_to(300, 5000)
        backend.left_click(0.005)
        backend.left_click(0.005)  # quick second click in place: a double click
        backend.move_to(600, 400)
        backend.left_click(0.005)
        self.assertEqual(
            [(e["kind"], e["pos"], e["clicks"]) for e in fake.posted],
            [
                (5, (300, 899), None),
                (1, (300, 899), 1),
                (2, (300, 899), 1),
                (1, (300, 899), 2),
                (2, (300, 899), 2),
                (5, (600, 400), None),
                (1, (600, 400), 1),
                (2, (600, 400), 1),
            ],
        )
        self.assertEqual(fake.live, {}, "every created event must be released")

    def test_slow_second_click_is_not_a_double_click(self) -> None:
        fake = self.use_macos()
        backend = MacOSBackend(ScreenGeometry(0, 0, 1440, 900))
        with mock.patch.object(input_backend.time, "monotonic", side_effect=[10.0, 10.8]):
            for _ in range(2):
                backend.left_down()
                backend.left_up()
        self.assertEqual([e["clicks"] for e in fake.posted], [1, 1, 1, 1])

    def test_geometry_is_the_union_of_displays(self) -> None:
        fake = self.use_macos()
        fake.displays = {1: CGRect(0, 0, 1440, 900), 7: CGRect(-1920, -180, 1920, 1080)}
        geo = detect_screen_geometry_fallback("darwin")
        self.assertEqual((geo.x, geo.y, geo.width, geo.height), (-1920, -180, 3360, 1080))

    def test_missing_permission_is_explained(self) -> None:
        self.use_macos(trusted=False)
        for preference in (BackendPreference.AUTO, BackendPreference.MACOS):
            backend, warning = create_backend(preference, ScreenGeometry(), platform="darwin")
            self.assertTrue(backend.is_simulation)
            self.assertIn(MACOS_PERMISSION_MESSAGE, warning)


class TestBackendSelection(FakeOSTestCase):
    def test_auto_picks_the_native_backend(self) -> None:
        self.use_windows()
        self.use_macos()
        for platform, expected in (("win32", "win32"), ("darwin", "macos")):
            for preference in (BackendPreference.AUTO, BackendPreference(expected)):
                with self.subTest(platform=platform, preference=preference):
                    backend, warning = create_backend(
                        preference, ScreenGeometry(), platform=platform
                    )
                    self.assertEqual((backend.name, warning), (expected, None))

    def test_auto_on_linux_prefers_uinput_then_ydotool(self) -> None:
        with (
            mock.patch.object(input_backend, "UInputAbsBackend") as uinput,
            mock.patch.object(input_backend, "YdotoolBackend") as ydotool,
        ):
            auto = lambda: create_backend(  # noqa: E731
                BackendPreference.AUTO, ScreenGeometry(), platform="linux"
            )
            self.assertEqual(auto(), (uinput.return_value, None))
            uinput.side_effect = OSError("no access")
            self.assertEqual(auto(), (ydotool.return_value, None))
            ydotool.side_effect = RuntimeError("no daemon")
            backend, warning = auto()
            self.assertTrue(backend.is_simulation)
            self.assertIn("no access", warning)
            self.assertIn("no daemon", warning)

            ydotool.side_effect = None
            backend, warning = create_backend(
                BackendPreference.UINPUT, ScreenGeometry(), platform="linux"
            )
            self.assertTrue(backend.is_simulation, "an explicit choice must not be swapped")

    def test_foreign_preferences_fall_back_to_simulation(self) -> None:
        for platform, preference in (
            ("win32", BackendPreference.UINPUT),
            ("win32", BackendPreference.MACOS),
            ("darwin", BackendPreference.WIN32),
            ("darwin", BackendPreference.YDOTOOL),
            ("linux", BackendPreference.WIN32),
            ("linux", BackendPreference.MACOS),
        ):
            with self.subTest(platform=platform, preference=preference):
                backend, warning = create_backend(preference, ScreenGeometry(), platform=platform)
                self.assertTrue(backend.is_simulation)
                self.assertIn("Mô phỏng", warning)

    def test_simulation_never_warns(self) -> None:
        for platform in ("win32", "darwin", "linux"):
            for args in ((BackendPreference.SIMULATION, False), (BackendPreference.AUTO, True)):
                backend, warning = create_backend(args[0], ScreenGeometry(), args[1], platform)
                self.assertTrue(backend.is_simulation)
                self.assertIsNone(warning)

    def test_choices_per_platform(self) -> None:
        def values(platform):
            return [choice["value"] for choice in available_backends_for_platform(platform)]

        self.assertEqual(values("win32"), ["auto", "win32", "simulation"])
        self.assertEqual(values("darwin"), ["auto", "macos", "simulation"])
        self.assertEqual(values("linux"), ["auto", "uinput", "ydotool", "simulation"])
        self.assertEqual(
            [choice["label"] for choice in available_backends_for_platform("win32")],
            ["Tự động", "Windows Native (SendInput)", "Mô phỏng"],
        )
        for platform in ("win32", "darwin", "linux"):
            for value in values(platform):
                BackendPreference(value)  # must be accepted back from the UI


class TestConfigPath(unittest.TestCase):
    def path(self, platform: str, **env: str) -> Path:
        with mock.patch.dict(os.environ, env):
            for name in {"XDG_CONFIG_HOME", "APPDATA"} - env.keys():
                os.environ.pop(name, None)
            return default_config_path(platform)

    def test_per_platform_locations(self) -> None:
        home = Path.home()
        self.assertEqual(
            self.path("win32", APPDATA="/roaming"), Path("/roaming/AutoClicker/config.json")
        )
        self.assertEqual(
            self.path("win32"), home / "AppData" / "Roaming" / "AutoClicker" / "config.json"
        )
        self.assertEqual(
            self.path("darwin"),
            home / "Library" / "Application Support" / "AutoClicker" / "config.json",
        )
        self.assertEqual(self.path("linux"), home / ".config" / "auto-clicker" / "config.json")

    def test_xdg_override_wins_everywhere(self) -> None:
        for platform in ("win32", "darwin", "linux"):
            self.assertEqual(
                self.path(platform, XDG_CONFIG_HOME="/xdg", APPDATA="/roaming"),
                Path("/xdg/auto-clicker/config.json"),
            )


class TestHotkeys(FakeOSTestCase):
    def monitor(self, platform: str, expected=None) -> tuple[hotkeys.GlobalInputMonitor, queue.Queue]:
        events: queue.Queue = queue.Queue()
        monitor = hotkeys.GlobalInputMonitor(
            on_toggle_start_stop=lambda: events.put("F6"),
            on_capture_position=lambda: events.put("F7"),
            on_toggle_pause=lambda: events.put("F8"),
            on_manual_mouse_move=lambda: events.put("failsafe"),
            expected_pos_provider=expected,
            platform=platform,
        )
        self.addCleanup(monitor.stop)
        return monitor, events

    def test_windows_hotkeys(self) -> None:
        fake = self.use_windows()
        monitor, events = self.monitor("win32")
        self.assertTrue(monitor.start())
        self.assertEqual(monitor.status_message, "Phím tắt toàn cục: F6 • F7 • F8")
        self.assertEqual(sorted(fake.registered.values()), [(0x4000, vk) for vk in (0x75, 0x76, 0x77)])
        for key_id in fake.registered:
            fake.messages.put((0x0312, key_id))
        self.assertEqual({events.get(timeout=3) for _ in range(3)}, {"F6", "F7", "F8"})
        monitor.stop()
        self.assertEqual(fake.registered, {})

    def test_windows_key_taken_by_another_app(self) -> None:
        fake = self.use_windows()
        fake.taken_keys = {0x76}
        monitor, _ = self.monitor("win32")
        self.assertFalse(monitor.start())
        self.assertIn("F7", monitor.status_message)

    def test_failsafe_fires_once_when_the_user_moves_the_mouse(self) -> None:
        fake = self.use_windows()
        monitor, events = self.monitor("win32", lambda: (500.0, 500.0))
        fake.cursor = (500, 900)
        monitor.start()
        with self.assertRaises(queue.Empty):  # not armed yet
            events.get(timeout=0.2)
        fake.cursor = (520, 520)
        monitor.set_failsafe_armed(True)
        with self.assertRaises(queue.Empty):  # within tolerance
            events.get(timeout=0.2)
        fake.cursor = (560, 500)
        self.assertEqual(events.get(timeout=3), "failsafe")
        with self.assertRaises(queue.Empty):
            events.get(timeout=0.2)

    def test_failsafe_needs_two_samples_and_tolerates_our_own_speed(self) -> None:
        fake = self.use_windows()
        expected = [(0.0, 0.0)]
        monitor, events = self.monitor("win32", lambda: expected[0])
        monitor.set_failsafe_armed(True)

        def sample(engine, cursor):
            expected[0], fake.cursor = engine, cursor
            monitor._poll_failsafe()
            return not events.empty()

        self.assertFalse(sample((0.0, 0.0), (0, 0)))
        for x in range(300, 1800, 300):  # the cursor lags far behind, but on our path
            self.assertFalse(sample((float(x), 0.0), (x - 200, 0)))
        self.assertFalse(sample((1500.0, 0.0), (1500, 300)))
        self.assertFalse(sample((1500.0, 0.0), (1500, 0)))  # one glitch is forgiven
        self.assertFalse(sample((1500.0, 0.0), (1500, 300)))
        self.assertTrue(sample((1500.0, 0.0), (1500, 300)))

    def test_macos_without_permission_degrades(self) -> None:
        self.use_macos(trusted=False)
        monitor, _ = self.monitor("darwin")
        self.assertFalse(monitor.start())
        self.assertIn(MACOS_PERMISSION_MESSAGE, monitor.status_message)

    def test_macos_without_event_tap_keeps_the_failsafe(self) -> None:
        self.use_macos()
        monitor, events = self.monitor("darwin", lambda: (900.0, 900.0))
        self.assertFalse(monitor.start())
        self.assertIn("Input Monitoring", monitor.status_message)
        monitor.set_failsafe_armed(True)
        self.assertEqual(events.get(timeout=3), "failsafe")

    def test_library_failure_is_reported(self) -> None:
        with mock.patch.object(hotkeys, "load_user32", side_effect=OSError("boom")):
            monitor, _ = self.monitor("win32")
            self.assertFalse(monitor.start())
        self.assertIn("boom", monitor.status_message)


# Shift+click then click in point mode; a drag in region mode. Either must end the overlay.
TK_INPUT_SCRIPT = """
import sys
from auto_clicker import picker_tk
from auto_clicker.models import ScreenGeometry
from auto_clicker.picker_tk import PickerOverlay, PickerSession

mode = sys.argv[1]
cursor = [0.0, 0.0]
if sys.platform == "win32":
    # event_generate does not move the OS pointer, which PickerOverlay reads on Windows.
    picker_tk.get_cursor_position = lambda: (cursor[0], cursor[1])

closed = []
overlay = PickerOverlay(PickerSession(mode, ScreenGeometry(0, 0, 640, 480), []))
overlay.root.bind("<Destroy>", closed.append)
overlay.root.update()

def fire(kind, x, y, **extra):
    cursor[0], cursor[1] = float(x), float(y)
    overlay._canvas.event_generate(kind, x=x, y=y, rootx=x, rooty=y, **extra)
    overlay.root.update_idletasks()

fire("<ButtonPress-1>", 60, 70, state=1)
fire("<Motion>", 200, 180)
assert not closed, "closed too early"
fire("<ButtonRelease-1>" if mode == "region" else "<ButtonPress-1>", 200, 180)
assert closed, "still open"
"""


class TestPicker(FakeOSTestCase):
    def test_platform_routing(self) -> None:
        for platform in ("win32", "darwin"):
            self.assertIsInstance(picker.create_screen_picker(platform), picker.TkSubprocessPicker)
        self.assertIsInstance(picker.create_screen_picker("linux"), picker.LinuxSubprocessPicker)

    def test_commands_from_source_and_frozen(self) -> None:
        screen = ScreenGeometry(-1920, 0, 3840, 1080)
        points = [SavedPoint(-5, 7, "Nút")]
        for platform, module in (
            ("win32", "auto_clicker.picker_tk"),
            ("darwin", "auto_clicker.picker_tk"),
            ("linux", "auto_clicker.ui.overlay_cli"),
        ):
            with self.subTest(platform):
                chooser = picker.create_screen_picker(platform)
                source = chooser._build_command("region", screen, points)
                self.assertEqual(source[:3], [sys.executable, "-m", module])
                with (
                    mock.patch.object(sys, "frozen", True, create=True),
                    mock.patch.object(sys, "executable", "AutoClicker.exe"),
                ):
                    frozen = chooser._build_command("region", screen, points)
                self.assertEqual(frozen[:2], ["AutoClicker.exe", "--internal-picker"])
                self.assertEqual(frozen[2:], source[3:])

        args = picker_tk.build_parser().parse_args(
            picker.TkSubprocessPicker()._build_command("region", screen, points)[3:]
        )
        self.assertEqual((args.mode, args.x, args.width), ("region", -1920, 3840))
        self.assertTrue(args.exit_with_stdin)
        [point] = picker_tk.parse_points(args.points_json)
        self.assertEqual((point.x, point.y), (-5, 7))

    def test_long_point_lists_fit_the_windows_command_line(self) -> None:
        points = [SavedPoint(-1900 + i, 1000, "Nhãn rất dài " * 4) for i in range(800)]
        command = picker.TkSubprocessPicker("win32")._build_command(
            "point", ScreenGeometry(), points
        )
        self.assertLess(len(subprocess.list2cmdline(command)), 32_000)

    def test_quick_capture_is_instant_and_opens_no_window(self) -> None:
        self.use_windows().cursor = (-300, 40)
        self.use_macos().cursor = (12.4, 99.6)
        for platform, expected in (("win32", (-300, 40)), ("darwin", (12, 100))):
            events: list = []
            with mock.patch.object(subprocess, "Popen") as popen:
                opened = picker.create_screen_picker(platform).open(
                    "quick_capture", ScreenGeometry(), [],
                    lambda *a: events.append(a), mock.Mock(), events.append,
                )  # fmt: skip
            self.assertTrue(opened)
            popen.assert_not_called()
            self.assertEqual(events, [expected, None])

    def test_geometry_comes_from_the_os(self) -> None:
        self.use_windows(x=-1920, width=3840)
        with mock.patch.object(subprocess, "run") as run:
            geo = picker.probe_screen_geometry(platform="win32")
            run.assert_not_called()
        self.assertEqual((geo.x, geo.width), (-1920, 3840))

    def test_internal_picker_dispatch(self) -> None:
        args = ["--mode", "region"]
        for platform in ("win32", "darwin"):
            with (
                mock.patch.object(cli.sys, "platform", platform),
                mock.patch.object(picker_tk, "main", return_value=7) as overlay,
                mock.patch.object(cli, "build_parser") as app_parser,
            ):
                self.assertEqual(cli.main(["--internal-picker", *args]), 7)
            overlay.assert_called_once_with(args)
            app_parser.assert_not_called()

        from auto_clicker.ui import overlay_cli

        with (
            mock.patch.object(cli.sys, "platform", "linux"),
            mock.patch.object(overlay_cli, "main", return_value=0) as overlay,
            mock.patch.object(sys, "argv", ["AutoClicker", "--internal-picker", *args]),
        ):
            self.assertEqual(cli.main(), 0)
        overlay.assert_called_once_with(args)

    def test_session_points(self) -> None:
        events: list = []
        screen = ScreenGeometry(-1920, 0, 3840, 1080)
        session = picker_tk.PickerSession("point", screen, [], events.append)
        self.assertFalse(session.press(-100, 20, keep_open=True))
        self.assertTrue(session.press(9999, 30))
        self.assertTrue(session.confirm(5, 6))
        self.assertEqual([(e["x"], e["y"]) for e in events], [(-100, 20), (1919, 30), (5, 6)])
        self.assertEqual(len(session.points), 3)

    def test_session_region(self) -> None:
        events: list = []
        session = picker_tk.PickerSession("region", ScreenGeometry(), [], events.append)
        self.assertFalse(session.release(5, 5))
        self.assertFalse(session.confirm(5, 5))
        session.press(400, 300)
        self.assertFalse(session.release(403, 500), "a stray click is not a region")
        session.press(400, 300)
        self.assertTrue(session.release(100, 120))
        self.assertEqual(
            events, [{"type": "region", "x1": 100, "y1": 120, "x2": 400, "y2": 300}]
        )

    def require_tk(self) -> None:
        probe = "import tkinter; tkinter.Tk().destroy()"
        if subprocess.run([sys.executable, "-c", probe], capture_output=True).returncode:
            self.skipTest("Tkinter or a display is not available")

    def test_real_tk_overlay_handles_mouse_input(self) -> None:
        self.require_tk()
        for mode, expected in (
            (
                "point",
                [{"type": "point", "x": 60, "y": 70}, {"type": "point", "x": 200, "y": 180}],
            ),
            ("region", [{"type": "region", "x1": 60, "y1": 70, "x2": 200, "y2": 180}]),
        ):
            with self.subTest(mode):
                result = subprocess.run(
                    [sys.executable, "-c", TK_INPUT_SCRIPT, mode],
                    env={**os.environ, "PYTHONPATH": str(ROOT)},
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn("Traceback", result.stderr)  # Tk only logs callback errors
                events = [json.loads(line) for line in result.stdout.splitlines()]
                self.assertEqual(events, expected)

    def test_real_tk_overlay_opens_and_closes(self) -> None:
        self.require_tk()
        chooser = picker.TkSubprocessPicker()
        self.addCleanup(chooser.close)
        closed: queue.Queue = queue.Queue()
        self.assertTrue(
            chooser.open(
                "region", ScreenGeometry(0, 0, 640, 480), [SavedPoint(100, 100)],
                mock.Mock(), mock.Mock(), closed.put,
            )  # fmt: skip
        )
        with self.assertRaises(queue.Empty):  # a startup crash would report within this time
            closed.get(timeout=2.0)
        started = time.monotonic()
        chooser.close()
        self.assertIsNone(closed.get(timeout=5))
        self.assertLess(time.monotonic() - started, 1.4, "had to be killed")


class TestControllerIntegration(FakeOSTestCase):
    def test_windows_backend_through_the_controller(self) -> None:
        fake = self.use_windows()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        create = input_backend.create_backend
        with (
            mock.patch(
                "auto_clicker.controller.create_backend",
                lambda *args, **kwargs: create(*args, **kwargs, platform="win32"),
            ),
            mock.patch(
                "auto_clicker.controller.GlobalInputMonitor",
                lambda **kwargs: hotkeys.GlobalInputMonitor(**kwargs, platform="win32"),
            ),
            mock.patch(
                "auto_clicker.controller.available_backends_for_platform",
                lambda: available_backends_for_platform("win32"),
            ),
        ):
            ctl = AutoClickerController(
                screen=ScreenGeometry(),
                config_path=Path(tmp.name) / "config.json",
                picker=picker.TkSubprocessPicker("win32"),
            )
            self.addCleanup(ctl.shutdown)
            state = ctl.get_state()
        self.assertEqual(state["backend"]["name"], "win32")
        self.assertTrue(state["hotkeys"]["available"])
        self.assertEqual(
            [choice["value"] for choice in state["available_backends"]],
            ["auto", "win32", "simulation"],
        )

        fake.cursor = (321, 654)
        state = ctl.open_picker("quick_capture")
        self.assertEqual(state["config"]["saved_points"][0]["x"], 321)
        self.assertFalse(state["picker_active"])

        # A monitor plugged in on the left after startup is not clamped away.
        fake.metrics.update({76: -1280, 78: 3200})
        fake.cursor = (-700, 400)
        state = ctl.open_picker("quick_capture")
        self.assertEqual(state["config"]["saved_points"][1]["x"], -700)
        self.assertEqual((state["screen"]["x"], state["screen"]["width"]), (-1280, 3200))

        # The user moved the mouse since then. That must not trip the fail-safe on start.
        ctl.update_config({"failsafe_on_manual_move": True})
        fake.cursor = (1500, 100)
        self.assertTrue(ctl.start()["running"])
        time.sleep(0.25)
        self.assertTrue(ctl.get_state()["running"])
        fake.cursor = (900, 900)
        deadline = time.monotonic() + 3
        while ctl.get_state()["running"] and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(ctl.get_state()["running"], "the fail-safe should have stopped it")
        self.assertEqual(fake.sent, [], "stopped before the first move")


class TestPackaging(unittest.TestCase):
    def test_icons_are_valid(self) -> None:
        png = (ROOT / "packaging" / "icon.png").read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", png[16:24]), (256, 256))

        ico = (ROOT / "packaging" / "icon.ico").read_bytes()
        reserved, kind, count = struct.unpack("<HHH", ico[:6])
        self.assertEqual((reserved, kind), (0, 1))
        sizes = []
        for i in range(count):
            entry = struct.unpack("<BBBBHHII", ico[6 + 16 * i : 22 + 16 * i])
            size, length, offset = entry[0] or 256, entry[6], entry[7]
            sizes.append(size)
            self.assertLessEqual(offset + length, len(ico))
            magic = b"\x89PNG" if size == 256 else struct.pack("<I", 40)
            self.assertEqual(ico[offset : offset + 4], magic)
        self.assertLessEqual({16, 32, 48, 256}, set(sizes))

        icns = (ROOT / "packaging" / "icon.icns").read_bytes()
        self.assertEqual(icns[:8], b"icns" + struct.pack(">I", len(icns)))

    def test_spec_is_valid_python(self) -> None:
        ast.parse((ROOT / "packaging" / "auto_clicker.spec").read_text(encoding="utf-8"))

    @unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb not available")
    def test_deb_builds_and_runs_from_its_installed_layout(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        subprocess.run(
            ["bash", str(ROOT / "packaging" / "build_deb.sh"), str(out)],
            env={**os.environ, "AC_VERSION": "v9.8.7"},
            check=True,
            capture_output=True,
        )
        deb = out / "auto-clicker_9.8.7_all.deb"
        control = subprocess.check_output(["dpkg-deb", "--field", str(deb)], text=True)
        self.assertIn("Version: 9.8.7\n", control)
        self.assertRegex(control, r"Installed-Size: \d+\n")

        archive = subprocess.check_output(["dpkg-deb", "--fsys-tarfile", str(deb)])
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            files = {m.name.removeprefix("./"): m for m in tar.getmembers() if m.isfile()}
            tar.extractall(out / "root", filter="data")
        for name in (
            "usr/bin/auto-clicker",
            "usr/lib/auto-clicker/auto_clicker/webui/static/index.html",
            "usr/share/applications/auto-clicker.desktop",
            "usr/share/icons/hicolor/256x256/apps/auto-clicker.png",
            "etc/udev/rules.d/99-auto-clicker-uinput.rules",
        ):
            self.assertIn(name, files)
        self.assertEqual(files["usr/bin/auto-clicker"].mode, 0o755)
        self.assertEqual({m.uname for m in files.values()}, {"root"})
        self.assertFalse([name for name in files if "__pycache__" in name])

        postinst = subprocess.check_output(
            ["dpkg-deb", "--info", str(deb), "postinst"], text=True
        )
        subprocess.run(["sh", "-n"], input=postinst, text=True, check=True)
        usage = subprocess.check_output(
            [sys.executable, str(out / "root/usr/lib/auto-clicker/launch.py"), "--help"],
            cwd=out,
            text=True,
        )
        self.assertIn("--no-window", usage)

    def load_workflow(self, name: str) -> dict:
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")
        text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        data["on"] = data.pop(True)  # YAML 1.1 reads a bare "on" as a boolean
        for job in data["jobs"].values():
            for step in job["steps"]:
                self.assertEqual(len({"uses", "run"} & step.keys()), 1, step)
        return data

    def test_ci_workflow(self) -> None:
        ci = self.load_workflow("ci.yml")
        self.assertEqual(ci["on"].keys(), {"push", "pull_request"})
        self.assertEqual(
            ci["jobs"]["test"]["strategy"]["matrix"]["os"],
            ["ubuntu-latest", "windows-latest", "macos-latest"],
        )

    def test_release_workflow(self) -> None:
        release = self.load_workflow("release.yml")
        self.assertEqual(release["on"]["push"]["tags"], ["v*"])
        self.assertIn("tag", release["on"]["workflow_dispatch"]["inputs"])
        self.assertEqual(release["permissions"], {"contents": "write"})
        jobs = release["jobs"]
        builds = {"build-windows", "build-macos", "build-linux"}
        self.assertEqual(jobs.keys(), builds | {"release"})
        self.assertEqual(set(jobs["release"]["needs"]), builds)

        uploaded = {
            step["with"]["path"]
            for name in builds
            for step in jobs[name]["steps"]
            if step.get("uses", "").startswith("actions/upload-artifact")
        }
        publish = jobs["release"]["steps"][-1]
        self.assertEqual(publish["uses"], "softprops/action-gh-release@v2")
        published = {Path(line).name for line in publish["with"]["files"].split()}
        self.assertEqual(published, uploaded | {"SHA256SUMS.txt"})


if __name__ == "__main__":
    unittest.main()
