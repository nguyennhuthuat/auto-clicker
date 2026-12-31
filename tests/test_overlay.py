"""Linux overlay: see-through on GNOME Wayland, and exact coordinates for F7 and clicks."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

try:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk
except (ImportError, ValueError) as exc:  # e.g. on Windows and macOS
    raise unittest.SkipTest(f"GTK4 + Libadwaita not available: {exc}") from None

from auto_clicker.models import AppConfig, BackendPreference, ScreenGeometry
from auto_clicker.ui import overlay_cli
from auto_clicker.ui.overlay import WAYLAND_SETTLE_SEC, ScreenPickerOverlay
from auto_clicker.ui.styles import APP_CSS
from auto_clicker.ui.window import AutoClickerWindow

ROOT = Path(__file__).resolve().parents[1]
LAPTOP = ScreenGeometry(0, 0, 1536, 960, scale=2.0)

# Runs the real overlay briefly and prints which GDK backend it ended up on.
BACKEND_SCRIPT = """
import os, sys
from auto_clicker.ui import overlay_cli
os.environ["GDK_BACKEND"] = overlay_cli.OVERLAY_GDK_BACKENDS  # as main() does before GTK loads
from auto_clicker.ui import overlay
from gi.repository import GLib

def launch(self, original=overlay.ScreenPickerOverlay.launch):
    original(self)
    print(self.get_display().__gtype__.name, flush=True)
    GLib.timeout_add(100, self._finish_close)

overlay.ScreenPickerOverlay.launch = launch
sys.exit(overlay_cli.main(["--mode", "point"]))
"""


class TestOverlayBackend(unittest.TestCase):
    def test_overlay_avoids_wayland_but_the_geometry_probe_does_not(self) -> None:
        for mode, expected in (
            ("point", "x11,wayland"),
            ("region", "x11,wayland"),
            ("quick_capture", "x11,wayland"),
            ("geometry", "wayland"),  # must keep reporting logical pixels
        ):
            with (
                self.subTest(mode),
                mock.patch.dict(os.environ, {"GDK_BACKEND": "wayland"}),
                mock.patch.object(overlay_cli, "print_geometry", return_value=0),
                mock.patch.object(overlay_cli, "run_overlay", return_value=0),
            ):
                overlay_cli.main(["--mode", mode])
                self.assertEqual(os.environ["GDK_BACKEND"], expected)

    @unittest.skipUnless(os.environ.get("DISPLAY"), "needs X11 or XWayland")
    def test_the_real_overlay_is_an_x11_client(self) -> None:
        result = subprocess.run(
            [sys.executable, "-c", BACKEND_SCRIPT],
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("X11Display", result.stdout)

    def test_backdrop_css_is_translucent(self) -> None:
        for name in ("picker-overlay", "picker-overlay-stealth"):
            rule = re.search(rf"window\.{name}\.background \{{(.*?)\}}", APP_CSS, re.S)
            assert rule is not None
            alpha = re.search(r"background-color: rgba\(.*, ([\d.]+)\);", rule[1])
            assert alpha is not None
            self.assertLess(float(alpha[1]), 0.5)


class GtkTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            raise unittest.SkipTest("No display available")
        if not Gtk.init_check():
            raise unittest.SkipTest("GTK4 cannot open the display")
        Adw.init()


class TestOverlayCoordinates(GtkTestCase):
    def overlay(self, screen=LAPTOP, monitor=None, desktop=None, **kwargs) -> ScreenPickerOverlay:
        full = (screen.x, screen.y, screen.width, screen.height)
        win = ScreenPickerOverlay(None, screen, [], **kwargs)
        self.addCleanup(win.destroy)
        win._monitor_rect = lambda: monitor or full
        win._desktop_rect = lambda: desktop or full
        return win

    def settle(self, win, size=(1536, 960), fullscreen=True, wayland=False, age=0.0) -> None:
        win._is_wayland = wayland
        win._mapped_at = time.monotonic() - age
        win.is_fullscreen = lambda: fullscreen
        win._area = mock.Mock()
        win._area.get_width.return_value, win._area.get_height.return_value = size

    def test_only_a_fullscreen_window_at_rest_is_trusted(self) -> None:
        win = self.overlay(mode="quick_capture")
        self.assertFalse(win._is_settled(), "not on screen yet")
        for trusted, state in (
            (True, {}),
            (False, {"fullscreen": False}),
            (False, {"size": (1536, 928)}),  # below the GNOME top bar
            (False, {"size": (200, 200)}),
            (False, {"wayland": True, "age": 0.06}),  # GNOME is still animating it open
            (True, {"wayland": True, "age": WAYLAND_SETTLE_SEC + 0.1}),
        ):
            with self.subTest(state):
                self.settle(win, **state)
                self.assertEqual(win._is_settled(), trusted)

    def test_quick_capture_skips_the_misplaced_first_event(self) -> None:
        picked: list = []
        win = self.overlay(mode="quick_capture", on_point_picked=lambda *p: picked.append(p))
        # Measured on GNOME 50.1 with the pointer resting at (400, 300).
        self.settle(win, wayland=True, age=0.06)
        win._on_pointer_enter_or_move(None, 233.6, 18.6)
        self.assertEqual(picked, [])
        self.settle(win, wayland=True, age=1.0)
        win._on_pointer_enter_or_move(None, 400.0, 300.0)
        win._on_pointer_enter_or_move(None, 410.0, 300.0)
        self.assertEqual(picked, [(400, 300)], "captured exactly once")

    def test_coordinates_on_a_second_monitor(self) -> None:
        win = self.overlay(
            screen=ScreenGeometry(0, 0, 3456, 1080),
            monitor=(1536, 0, 1920, 1080),
            desktop=(0, 0, 3456, 1080),
        )
        self.assertEqual(win._to_screen_coords(100, 50), (1636, 50))
        self.assertEqual(win._to_local_coords(1636, 50), (100, 50))

    def test_x11_units_are_converted_to_logical_ones(self) -> None:
        win = self.overlay(monitor=(0, 0, 3072, 1920), desktop=(0, 0, 3072, 1920))
        self.assertEqual(win._to_screen_coords(800, 600), (400, 300))
        self.assertEqual(win._to_local_coords(400, 300), (800, 600))
        self.assertEqual(win._to_screen_coords(3071.9, 1919.9), (1535, 959))


class TestGtkWindowPicker(GtkTestCase):
    def test_window_uses_the_separate_overlay_process(self) -> None:
        app = Adw.Application(
            application_id="io.github.autoclicker.TestOverlayPicker",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        app.register(None)
        config = AppConfig(backend=BackendPreference.SIMULATION, simulation_mode=True)
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}),
            mock.patch("auto_clicker.ui.window.create_screen_picker") as create,
        ):
            chooser = create.return_value
            chooser.is_active = False
            win = AutoClickerWindow(app, config=config, enable_global_hotkeys=False)
            try:
                win._handle_hotkey_capture()
                self.assertEqual(chooser.open.call_args.args[0], "quick_capture")
                chooser.open.call_args.kwargs["on_point"](321, 234)
                context = GLib.MainContext.default()
                while context.pending():
                    context.iteration(False)
                self.assertEqual([(p.x, p.y) for p in win._config.saved_points], [(321, 234)])
            finally:
                win._on_close_request(win)
                win.destroy()
            chooser.close.assert_called()


if __name__ == "__main__":
    unittest.main()
