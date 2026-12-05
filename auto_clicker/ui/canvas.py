"""Interactive Cairo screen map visualizing saved points, random zones, paths & clicks."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from ..models import AppConfig, EngineTelemetry, ScreenGeometry, TargetMode


@dataclass
class _ClickRipple:
    x: float
    y: float
    created_at: float
    duration: float = 0.75


class ScreenPreviewCanvas(Gtk.DrawingArea):
    """Live mini-map of the desktop screen with animated Bezier cursor trails."""

    def __init__(
        self,
        screen: ScreenGeometry,
        on_quick_add_point: Callable[[int, int], None] | None = None,
    ) -> None:
        super().__init__()
        self._screen = screen
        self._config = AppConfig()
        self._telemetry = EngineTelemetry()
        self._on_quick_add_point = on_quick_add_point

        self._hover_screen_pos: tuple[int, int] | None = None
        self._ripples: list[_ClickRipple] = []
        self._last_seen_click_seq: int = 0
        self._anim_source_id: int | None = None
        self._map_rect: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)

        self.set_content_width(360)
        self.set_content_height(225)
        self.set_hexpand(True)
        self.set_vexpand(False)
        self.set_draw_func(self._on_draw)
        self.set_cursor(Gdk.Cursor.new_from_name("crosshair", None))

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.add_controller(motion)

        click = Gtk.GestureClick()
        click.set_button(1)
        click.connect("pressed", self._on_click)
        self.add_controller(click)

    def update_state(
        self,
        screen: ScreenGeometry,
        config: AppConfig,
        telemetry: EngineTelemetry,
    ) -> None:
        self._screen = screen
        self._config = config
        self._telemetry = telemetry

        if (
            telemetry.last_click_seq > self._last_seen_click_seq
            and telemetry.last_click_pos is not None
        ):
            self._last_seen_click_seq = telemetry.last_click_seq
            cx, cy = telemetry.last_click_pos
            self._ripples.append(_ClickRipple(x=cx, y=cy, created_at=time.monotonic()))
            self._ensure_anim_running()

        self.queue_draw()

    def _ensure_anim_running(self) -> None:
        if self._anim_source_id is None:
            self._anim_source_id = GLib.timeout_add(33, self._tick_animation)

    def _tick_animation(self) -> bool:
        now = time.monotonic()
        self._ripples = [r for r in self._ripples if (now - r.created_at) < r.duration]
        self.queue_draw()
        if not self._ripples:
            self._anim_source_id = None
            return False
        return True

    def _compute_map_rect(self, width: int, height: int) -> tuple[float, float, float, float]:
        pad = 12.0
        avail_w = max(10.0, width - 2 * pad)
        avail_h = max(10.0, height - 2 * pad)
        aspect = max(0.2, self._screen.width / max(1.0, float(self._screen.height)))

        if avail_w / avail_h > aspect:
            mh = avail_h
            mw = mh * aspect
        else:
            mw = avail_w
            mh = mw / aspect

        mx = (width - mw) / 2.0
        my = (height - mh) / 2.0
        return mx, my, mw, mh

    def _screen_to_canvas(self, sx: float, sy: float) -> tuple[float, float]:
        mx, my, mw, mh = self._map_rect
        nx = (sx - self._screen.x) / max(1.0, float(self._screen.width))
        ny = (sy - self._screen.y) / max(1.0, float(self._screen.height))
        return mx + nx * mw, my + ny * mh

    def _canvas_to_screen(self, cx: float, cy: float) -> tuple[int, int] | None:
        mx, my, mw, mh = self._map_rect
        if not (mx <= cx <= mx + mw and my <= cy <= my + mh):
            return None
        nx = (cx - mx) / max(1.0, mw)
        ny = (cy - my) / max(1.0, mh)
        sx = int(round(self._screen.x + nx * (self._screen.width - 1)))
        sy = int(round(self._screen.y + ny * (self._screen.height - 1)))
        clamped_x, clamped_y = self._screen.clamp(sx, sy)
        return int(round(clamped_x)), int(round(clamped_y))

    def _on_motion(self, _ctrl: Gtk.EventControllerMotion, x: float, y: float) -> None:
        self._hover_screen_pos = self._canvas_to_screen(x, y)
        self.queue_draw()

    def _on_leave(self, _ctrl: Gtk.EventControllerMotion) -> None:
        self._hover_screen_pos = None
        self.queue_draw()

    def _on_click(self, _gesture: Gtk.GestureClick, _n_press: int, x: float, y: float) -> None:
        pos = self._canvas_to_screen(x, y)
        if pos is not None and self._on_quick_add_point is not None:
            self._on_quick_add_point(pos[0], pos[1])

    def _on_draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        # Outer dark slate canvas
        cr.set_source_rgb(0.06, 0.09, 0.15)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        self._map_rect = self._compute_map_rect(width, height)
        mx, my, mw, mh = self._map_rect
        scale_x = mw / max(1.0, float(self._screen.width))
        scale_y = mh / max(1.0, float(self._screen.height))

        # Screen viewport surface
        cr.set_source_rgb(0.09, 0.13, 0.21)
        cr.rectangle(mx, my, mw, mh)
        cr.fill()

        # Subtle coordinate grid
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.06)
        cr.set_line_width(1.0)
        for i in range(1, 6):
            gx = mx + (mw * i / 6.0)
            cr.move_to(gx, my)
            cr.line_to(gx, my + mh)
        for j in range(1, 4):
            gy = my + (mh * j / 4.0)
            cr.move_to(mx, gy)
            cr.line_to(mx + mw, gy)
        cr.stroke()

        # Screen border
        cr.set_source_rgba(0.38, 0.56, 0.90, 0.45)
        cr.set_line_width(1.2)
        cr.rectangle(mx, my, mw, mh)
        cr.stroke()

        # Draw target zone depending on TargetMode
        mv = self._config.movement
        if mv.target_mode == TargetMode.CUSTOM_REGION:
            l, t, r, b = mv.region.normalized()
            rx1, ry1 = self._screen_to_canvas(l, t)
            rx2, ry2 = self._screen_to_canvas(r, b)
            cr.set_source_rgba(0.23, 0.51, 0.96, 0.16)
            cr.rectangle(rx1, ry1, max(2.0, rx2 - rx1), max(2.0, ry2 - ry1))
            cr.fill()
            cr.set_source_rgba(0.38, 0.65, 0.98, 0.85)
            cr.set_dash([5.0, 3.0])
            cr.set_line_width(1.5)
            cr.rectangle(rx1, ry1, max(2.0, rx2 - rx1), max(2.0, ry2 - ry1))
            cr.stroke()
            cr.set_dash([])
        elif mv.target_mode == TargetMode.FULL_SCREEN or not self._config.saved_points:
            margin = mv.screen_margin
            rx1, ry1 = self._screen_to_canvas(self._screen.x + margin, self._screen.y + margin)
            rx2, ry2 = self._screen_to_canvas(
                self._screen.x + self._screen.width - margin,
                self._screen.y + self._screen.height - margin,
            )
            cr.set_source_rgba(0.06, 0.72, 0.51, 0.08)
            cr.rectangle(rx1, ry1, max(2.0, rx2 - rx1), max(2.0, ry2 - ry1))
            cr.fill()
            cr.set_source_rgba(0.06, 0.72, 0.51, 0.55)
            cr.set_dash([4.0, 4.0])
            cr.set_line_width(1.2)
            cr.rectangle(rx1, ry1, max(2.0, rx2 - rx1), max(2.0, ry2 - ry1))
            cr.stroke()
            cr.set_dash([])

        # Saved points + random radius circles
        show_radius = mv.target_mode in (TargetMode.AROUND_SAVED, TargetMode.RANDOM_SAVED)
        for idx, pt in enumerate(self._config.saved_points):
            px, py = self._screen_to_canvas(pt.x, pt.y)
            is_active = idx == self._telemetry.active_point_index and self._telemetry.running

            if show_radius and mv.random_radius > 0:
                rad_c = max(4.0, mv.random_radius * ((scale_x + scale_y) / 2.0))
                if is_active:
                    cr.set_source_rgba(0.06, 0.72, 0.51, 0.22)
                else:
                    cr.set_source_rgba(0.23, 0.51, 0.96, 0.16)
                cr.arc(px, py, rad_c, 0, 2 * math.pi)
                cr.fill()

                if is_active:
                    cr.set_source_rgba(0.06, 0.72, 0.51, 0.85)
                else:
                    cr.set_source_rgba(0.38, 0.65, 0.98, 0.65)
                cr.set_dash([3.0, 3.0])
                cr.set_line_width(1.2)
                cr.arc(px, py, rad_c, 0, 2 * math.pi)
                cr.stroke()
                cr.set_dash([])

            # Point pin
            cr.set_source_rgb(0.06, 0.72, 0.51) if is_active else cr.set_source_rgb(0.23, 0.51, 0.96)
            cr.arc(px, py, 6.5, 0, 2 * math.pi)
            cr.fill()
            cr.set_source_rgb(1.0, 1.0, 1.0)
            cr.set_line_width(1.5)
            cr.arc(px, py, 6.5, 0, 2 * math.pi)
            cr.stroke()

            # Point index number
            cr.set_source_rgb(1.0, 1.0, 1.0)
            cr.select_font_face("Sans", 0, 1)
            cr.set_font_size(8.5)
            label = str(idx + 1)
            ext = cr.text_extents(label)
            cr.move_to(px - ext.width / 2.0, py + ext.height / 2.0 - 0.5)
            cr.show_text(label)

        # Active Bezier movement trajectory trail
        path = self._telemetry.active_path
        if len(path) >= 2:
            # Glow stroke
            cr.set_source_rgba(0.96, 0.62, 0.04, 0.28)
            cr.set_line_width(5.0)
            sx0, sy0 = self._screen_to_canvas(path[0][0], path[0][1])
            cr.move_to(sx0, sy0)
            for bx, by in path[1:]:
                cx, cy = self._screen_to_canvas(bx, by)
                cr.line_to(cx, cy)
            cr.stroke()

            # Core curve stroke
            cr.set_source_rgba(0.98, 0.75, 0.14, 0.95)
            cr.set_line_width(2.0)
            cr.move_to(sx0, sy0)
            for bx, by in path[1:]:
                cx, cy = self._screen_to_canvas(bx, by)
                cr.line_to(cx, cy)
            cr.stroke()

            # Target endpoint diamond
            tx, ty = self._screen_to_canvas(path[-1][0], path[-1][1])
            cr.set_source_rgba(0.98, 0.75, 0.14, 0.95)
            cr.arc(tx, ty, 3.5, 0, 2 * math.pi)
            cr.fill()

        # Animated click ripple rings
        now = time.monotonic()
        for rip in self._ripples:
            p = max(0.0, min(1.0, (now - rip.created_at) / rip.duration))
            rx, ry = self._screen_to_canvas(rip.x, rip.y)
            radius = 4.0 + p * 22.0
            alpha = (1.0 - p) * 0.90
            cr.set_source_rgba(0.94, 0.27, 0.27, alpha)
            cr.set_line_width(2.2 * (1.0 - 0.4 * p))
            cr.arc(rx, ry, radius, 0, 2 * math.pi)
            cr.stroke()

        # Current live cursor indicator
        if self._telemetry.current_pos is not None:
            cx, cy = self._screen_to_canvas(*self._telemetry.current_pos)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.95)
            cr.arc(cx, cy, 4.5, 0, 2 * math.pi)
            cr.fill()
            cr.set_source_rgba(0.06, 0.72, 0.51, 1.0)
            cr.set_line_width(1.6)
            cr.arc(cx, cy, 4.5, 0, 2 * math.pi)
            cr.stroke()

        # Corner resolution badge & hover hint
        cr.select_font_face("Monospace", 0, 0)
        cr.set_font_size(10.0)
        if self._hover_screen_pos is not None:
            hint = f"Click bản đồ để thêm: ({self._hover_screen_pos[0]}, {self._hover_screen_pos[1]})"
            cr.set_source_rgba(0.58, 0.78, 1.0, 0.92)
        else:
            hint = f"Màn hình {self._screen.width}×{self._screen.height} • Click bản đồ để thêm nhanh điểm"
            cr.set_source_rgba(0.85, 0.90, 0.98, 0.55)
        cr.move_to(mx + 6, my + mh - 6)
        cr.show_text(hint)
