"""Headless/offscreen GTK4 + Libadwaita + Cairo UI smoke tests."""

from __future__ import annotations

import os
import tempfile
import time
import unittest

try:
    import cairo
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk
except (ImportError, ValueError) as exc:  # e.g. on Windows and macOS
    raise unittest.SkipTest(f"GTK4 + Libadwaita not available: {exc}") from None

from auto_clicker.models import (
    AppConfig,
    BackendPreference,
    EnginePhase,
    EngineTelemetry,
    LoopMode,
    MovementConfig,
    SavedPoint,
    ScreenGeometry,
    TargetMode,
    TimerConfig,
)
from auto_clicker.ui.canvas import ScreenPreviewCanvas
from auto_clicker.ui.overlay import ScreenPickerOverlay
from auto_clicker.ui.styles import APP_CSS
from auto_clicker.ui.window import AutoClickerWindow


class TestUISmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            raise unittest.SkipTest("No display available for GTK4 UI smoke tests")
        if not Gtk.init_check():
            raise unittest.SkipTest("GTK4 cannot open the display")
        Adw.init()

    def test_css_parses_cleanly_without_errors(self) -> None:
        errors: list[str] = []
        provider = Gtk.CssProvider()
        provider.connect(
            "parsing-error",
            lambda _p, _sec, err: errors.append(err.message),
        )
        provider.load_from_string(APP_CSS)
        self.assertEqual(errors, [], f"CSS parsing errors: {errors}")

    def test_canvas_and_overlay_cairo_rendering(self) -> None:
        screen = ScreenGeometry(x=0, y=0, width=1536, height=960, scale=2.0)
        cfg = AppConfig(
            saved_points=[SavedPoint(320, 240, "A"), SavedPoint(1100, 620, "B")],
            movement=MovementConfig(target_mode=TargetMode.AROUND_SAVED, random_radius=40),
        )
        telemetry = EngineTelemetry(
            phase=EnginePhase.MOVING,
            running=True,
            active_point_index=0,
            current_pos=(500.0, 380.0),
            active_path=[(320.0, 240.0), (500.0, 380.0), (1100.0, 620.0)],
            last_click_pos=(320.0, 240.0),
            last_click_seq=1,
        )

        # Render ScreenPreviewCanvas offscreen
        canvas = ScreenPreviewCanvas(screen)
        canvas.update_state(screen, cfg, telemetry)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 480, 300)
        cr = cairo.Context(surf)
        canvas._on_draw(canvas, cr, 480, 300)
        # Also test Custom Region & Full Screen draw branches
        cfg.movement.target_mode = TargetMode.CUSTOM_REGION
        canvas.update_state(screen, cfg, telemetry)
        canvas._on_draw(canvas, cr, 480, 300)
        cfg.movement.target_mode = TargetMode.FULL_SCREEN
        canvas.update_state(screen, cfg, telemetry)
        canvas._on_draw(canvas, cr, 480, 300)

        # Clean up animation source if started
        if canvas._anim_source_id is not None:
            GLib.source_remove(canvas._anim_source_id)
            canvas._anim_source_id = None

        # Render ScreenPickerOverlay offscreen in point & region modes
        overlay = ScreenPickerOverlay(None, screen, cfg.saved_points, mode="point")
        overlay._cursor_x = 640.0
        overlay._cursor_y = 420.0
        ov_surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1536, 960)
        ov_cr = cairo.Context(ov_surf)
        overlay._on_draw(overlay._area, ov_cr, 1536, 960)

        overlay_reg = ScreenPickerOverlay(None, screen, cfg.saved_points, mode="region")
        overlay_reg._cursor_x = 800.0
        overlay_reg._cursor_y = 500.0
        overlay_reg._drag_start = (200.0, 150.0)
        overlay_reg._drag_curr = (800.0, 500.0)
        overlay_reg._on_draw(overlay_reg._area, ov_cr, 1536, 960)

        overlay.destroy()
        overlay_reg.destroy()

    def test_window_instantiation_and_simulated_continuous_loop(self) -> None:
        app = Adw.Application(
            application_id=None,
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        app.register(None)

        prev_xdg = os.environ.get("XDG_CONFIG_HOME")
        with tempfile.TemporaryDirectory() as tmp_xdg:
            os.environ["XDG_CONFIG_HOME"] = tmp_xdg
            cfg = AppConfig(
                saved_points=[SavedPoint(400, 300, "Điểm test")],
                movement=MovementConfig(
                    target_mode=TargetMode.AROUND_SAVED,
                    random_radius=25,
                    duration_min=0.05,
                    duration_max=0.06,
                ),
                timer=TimerConfig(
                    loop_mode=LoopMode.FIXED_CYCLES,
                    max_cycles=2,
                    interval_sec=0.05,
                    interval_jitter_sec=0.0,
                    start_delay_sec=0,
                ),
                backend=BackendPreference.SIMULATION,
                simulation_mode=True,
            )

            win = AutoClickerWindow(app, config=cfg, enable_global_hotkeys=False)
            try:
                # Add another point via window helper
                win._add_saved_point(750, 480, "test")
                self.assertEqual(len(win._config.saved_points), 2)

                # Start simulated loop through UI toggle
                win._toggle_start_stop()
                ctx = GLib.MainContext.default()
                deadline = time.monotonic() + 4.0
                while win._engine.is_running() and time.monotonic() < deadline:
                    while ctx.pending():
                        ctx.iteration(False)
                    time.sleep(0.02)
                # Flush pending GLib idle callbacks
                for _ in range(20):
                    while ctx.pending():
                        ctx.iteration(False)
                    time.sleep(0.005)

                self.assertFalse(win._engine.is_running())
                self.assertEqual(win._telemetry.cycles_completed, 2)
                self.assertEqual(win._telemetry.clicks_performed, 2)
                self.assertEqual(win._kpi_cycles_lbl.get_text(), "2 / 2")
            finally:
                win._on_close_request(win)
                win.destroy()
                if prev_xdg is None:
                    os.environ.pop("XDG_CONFIG_HOME", None)
                else:
                    os.environ["XDG_CONFIG_HOME"] = prev_xdg


if __name__ == "__main__":
    unittest.main()
