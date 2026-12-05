"""Fullscreen translucent Wayland/X11 overlay for picking mouse coordinates & zones."""

from __future__ import annotations

import math
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from ..models import SavedPoint, ScreenGeometry


class ScreenPickerOverlay(Gtk.Window):
    """Fullscreen transparent GTK4 overlay for accurate Wayland coordinate capture.

    Modes:
    - 'point': Interactive crosshair picker (click to add, Shift+Click for multi-pick, Esc to close).
    - 'quick_capture': Nearly invisible fullscreen capture triggered by F7 or 3s timer;
      captures immediately on the first Wayland wl_pointer enter/motion event, falling
      back to visible crosshair mode if Wayland hasn't emitted enter within 350ms.
    - 'region': Drag rectangle to select a custom random target zone.
    """

    def __init__(
        self,
        parent: Gtk.Window | None,
        screen: ScreenGeometry,
        existing_points: list[SavedPoint],
        mode: str = "point",
        on_point_picked: Callable[[int, int], None] | None = None,
        on_region_picked: Callable[[int, int, int, int], None] | None = None,
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._screen = screen
        self._existing_points = list(existing_points)
        self._mode = mode
        self._on_point_picked = on_point_picked
        self._on_region_picked = on_region_picked
        self._on_closed = on_closed

        self._cursor_x: float | None = None
        self._cursor_y: float | None = None
        self._shift_held = False
        self._drag_start: tuple[float, float] | None = None
        self._drag_curr: tuple[float, float] | None = None
        self._captured_once = False
        self._fallback_timer_id: int | None = None

        self.set_decorated(False)
        self.set_resizable(True)
        self.set_title("Chọn vị trí chuột")
        if parent is not None and mode != "quick_capture":
            self.set_transient_for(parent)

        if mode == "quick_capture":
            self.add_css_class("picker-overlay-stealth")
        else:
            self.add_css_class("picker-overlay")

        self._area = Gtk.DrawingArea()
        self._area.set_hexpand(True)
        self._area.set_vexpand(True)
        self._area.set_draw_func(self._on_draw)
        self._area.set_cursor(Gdk.Cursor.new_from_name("crosshair", None))
        self.set_child(self._area)

        motion = Gtk.EventControllerMotion()
        motion.connect("enter", self._on_pointer_enter_or_move)
        motion.connect("motion", self._on_pointer_enter_or_move)
        self._area.add_controller(motion)

        click = Gtk.GestureClick()
        click.set_button(0)  # Listen to all buttons (left confirms, right cancels)
        click.connect("pressed", self._on_mouse_pressed)
        click.connect("released", self._on_mouse_released)
        self._area.add_controller(click)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        key_ctrl.connect("key-released", self._on_key_released)
        self.add_controller(key_ctrl)

        self.connect("close-request", self._on_close_request)

    def launch(self) -> None:
        self.fullscreen()
        self.present()
        if self._mode == "quick_capture":
            # If Wayland doesn't emit pointer enter within 350ms, show visible crosshair HUD
            self._fallback_timer_id = GLib.timeout_add(350, self._promote_quick_capture_to_visible)

    def _promote_quick_capture_to_visible(self) -> bool:
        self._fallback_timer_id = None
        if not self._captured_once and self.get_visible():
            self.remove_css_class("picker-overlay-stealth")
            self.add_css_class("picker-overlay")
            self._area.queue_draw()
        return False

    def _cancel_fallback_timer(self) -> None:
        if self._fallback_timer_id is not None:
            GLib.source_remove(self._fallback_timer_id)
            self._fallback_timer_id = None

    def _finish_close(self) -> None:
        self._cancel_fallback_timer()
        self.close()

    def _on_close_request(self, _win: Gtk.Window) -> bool:
        self._cancel_fallback_timer()
        if self._on_closed is not None:
            cb = self._on_closed
            self._on_closed = None
            GLib.idle_add(cb)
        return False

    def _to_screen_coords(self, lx: float, ly: float) -> tuple[int, int]:
        sx = int(round(self._screen.x + lx))
        sy = int(round(self._screen.y + ly))
        cx, cy = self._screen.clamp(sx, sy)
        return int(round(cx)), int(round(cy))

    def _on_pointer_enter_or_move(
        self, _ctrl: Gtk.EventControllerMotion, x: float, y: float
    ) -> None:
        self._cursor_x = x
        self._cursor_y = y

        if self._mode == "quick_capture" and not self._captured_once:
            self._captured_once = True
            sx, sy = self._to_screen_coords(x, y)
            if self._on_point_picked is not None:
                self._on_point_picked(sx, sy)
            self._finish_close()
            return

        if self._mode == "region" and self._drag_start is not None:
            self._drag_curr = (x, y)

        self._area.queue_draw()

    def _on_mouse_pressed(
        self, gesture: Gtk.GestureClick, _n_press: int, x: float, y: float
    ) -> None:
        btn = gesture.get_current_button()
        if btn == 3:  # Right click cancels
            self._finish_close()
            return
        if btn != 1:
            return

        state = gesture.get_current_event_state()
        self._shift_held = bool(state & Gdk.ModifierType.SHIFT_MASK)

        if self._mode == "region":
            self._drag_start = (x, y)
            self._drag_curr = (x, y)
            self._area.queue_draw()
            return

        # point or promoted quick_capture
        sx, sy = self._to_screen_coords(x, y)
        self._captured_once = True
        self._existing_points.append(SavedPoint(x=sx, y=sy))
        if self._on_point_picked is not None:
            self._on_point_picked(sx, sy)

        if not self._shift_held or self._mode == "quick_capture":
            self._finish_close()
        else:
            self._area.queue_draw()

    def _on_mouse_released(
        self, gesture: Gtk.GestureClick, _n_press: int, x: float, y: float
    ) -> None:
        if self._mode != "region" or gesture.get_current_button() != 1:
            return
        if self._drag_start is None:
            return

        x1, y1 = self._to_screen_coords(*self._drag_start)
        x2, y2 = self._to_screen_coords(x, y)
        self._drag_start = None
        self._drag_curr = None

        if abs(x2 - x1) >= 10 and abs(y2 - y1) >= 10:
            if self._on_region_picked is not None:
                self._on_region_picked(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2))
            self._finish_close()
        else:
            self._area.queue_draw()

    def _on_key_pressed(
        self, _ctrl: Gtk.EventControllerKey, keyval: int, _keycode: int, _state: Gdk.ModifierType
    ) -> bool:
        if keyval in (Gdk.KEY_Shift_L, Gdk.KEY_Shift_R):
            self._shift_held = True
            return False
        if keyval == Gdk.KEY_Escape:
            self._finish_close()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space) and self._mode != "region":
            if self._cursor_x is not None and self._cursor_y is not None:
                sx, sy = self._to_screen_coords(self._cursor_x, self._cursor_y)
                self._captured_once = True
                if self._on_point_picked is not None:
                    self._on_point_picked(sx, sy)
                self._finish_close()
                return True
        return False

    def _on_key_released(
        self, _ctrl: Gtk.EventControllerKey, keyval: int, _keycode: int, _state: Gdk.ModifierType
    ) -> bool:
        if keyval in (Gdk.KEY_Shift_L, Gdk.KEY_Shift_R):
            self._shift_held = False
        return False

    def _on_draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        if self._mode == "quick_capture" and self.has_css_class("picker-overlay-stealth"):
            return

        # Draw existing saved points right on screen for visual alignment
        for idx, pt in enumerate(self._existing_points):
            lx = pt.x - self._screen.x
            ly = pt.y - self._screen.y
            cr.set_source_rgba(0.06, 0.72, 0.51, 0.25)
            cr.arc(lx, ly, 16.0, 0, 2 * math.pi)
            cr.fill()
            cr.set_source_rgba(0.06, 0.72, 0.51, 0.95)
            cr.arc(lx, ly, 8.0, 0, 2 * math.pi)
            cr.fill()
            cr.set_source_rgb(1.0, 1.0, 1.0)
            cr.set_line_width(1.6)
            cr.arc(lx, ly, 8.0, 0, 2 * math.pi)
            cr.stroke()
            cr.select_font_face("Sans", 0, 1)
            cr.set_font_size(10.0)
            label = str(idx + 1)
            ext = cr.text_extents(label)
            cr.move_to(lx - ext.width / 2.0, ly + ext.height / 2.0 - 0.5)
            cr.show_text(label)

        # Draw active drag selection rectangle in region mode
        if self._mode == "region" and self._drag_start is not None and self._drag_curr is not None:
            x1, y1 = self._drag_start
            x2, y2 = self._drag_curr
            rx, ry = min(x1, x2), min(y1, y2)
            rw, rh = abs(x2 - x1), abs(y2 - y1)
            cr.set_source_rgba(0.23, 0.51, 0.96, 0.24)
            cr.rectangle(rx, ry, rw, rh)
            cr.fill()
            cr.set_source_rgba(0.38, 0.65, 0.98, 0.95)
            cr.set_line_width(2.2)
            cr.rectangle(rx, ry, rw, rh)
            cr.stroke()

            dim_text = f"{int(round(rw))} × {int(round(rh))} px"
            self._draw_pill(cr, rx + rw / 2.0, max(36.0, ry - 18.0), dim_text)

        # Draw full crosshair lines & floating coordinate badge
        if self._cursor_x is not None and self._cursor_y is not None:
            cx, cy = self._cursor_x, self._cursor_y
            cr.set_source_rgba(0.38, 0.75, 1.0, 0.60)
            cr.set_line_width(1.0)
            cr.set_dash([5.0, 5.0])
            cr.move_to(cx, 0)
            cr.line_to(cx, height)
            cr.move_to(0, cy)
            cr.line_to(width, cy)
            cr.stroke()
            cr.set_dash([])

            # Reticle ring
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.95)
            cr.set_line_width(1.8)
            cr.arc(cx, cy, 10.0, 0, 2 * math.pi)
            cr.stroke()

            sx, sy = self._to_screen_coords(cx, cy)
            badge = f"X: {sx}   Y: {sy}"
            bx = cx + 82.0 if cx < width - 170 else cx - 82.0
            by = cy + 32.0 if cy < height - 70 else cy - 32.0
            self._draw_pill(cr, bx, by, badge)

        # Top center instruction banner
        if self._mode == "region":
            banner = "Kéo giữ chuột trái để khoanh vùng chọn ngẫu nhiên • Esc hoặc Chuột phải để hủy"
        elif self._mode == "quick_capture":
            banner = "Di chuột nhẹ hoặc Click trái để lưu vị trí hiện tại • Esc để hủy"
        else:
            banner = "Click trái để lưu vị trí • Giữ Shift + Click để thêm nhiều điểm • Esc hoặc Chuột phải để đóng"
        self._draw_pill(cr, width / 2.0, 42.0, banner, accent=True)

    @staticmethod
    def _draw_pill(cr, cx: float, cy: float, text: str, accent: bool = False) -> None:
        cr.select_font_face("Sans", 0, 1 if accent else 0)
        cr.set_font_size(13.0 if accent else 12.0)
        ext = cr.text_extents(text)
        pad_x = 16.0 if accent else 11.0
        pad_y = 9.0 if accent else 6.0
        bw = ext.width + pad_x * 2
        bh = ext.height + pad_y * 2
        x = cx - bw / 2.0
        y = cy - bh / 2.0
        r = bh / 2.0

        # Rounded pill path
        cr.new_sub_path()
        cr.arc(x + bw - r, y + r, r, -math.pi / 2, math.pi / 2)
        cr.arc(x + r, y + r, r, math.pi / 2, 3 * math.pi / 2)
        cr.close_path()

        cr.set_source_rgba(0.06, 0.09, 0.16, 0.90)
        cr.fill_preserve()
        if accent:
            cr.set_source_rgba(0.23, 0.51, 0.96, 0.90)
        else:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.28)
        cr.set_line_width(1.4)
        cr.stroke()

        cr.set_source_rgb(0.96, 0.98, 1.0)
        cr.move_to(x + pad_x - ext.x_bearing, y + pad_y - ext.y_bearing)
        cr.show_text(text)
