"""Main GTK4 / Libadwaita application window for Auto-Clicker."""

from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ..engine import AutoClickerEngine, format_countdown, format_duration_hms
from ..hotkeys import GlobalInputMonitor
from ..input_backend import create_backend, detect_screen_geometry_fallback
from ..models import (
    AppConfig,
    BackendPreference,
    ClickType,
    EnginePhase,
    EngineTelemetry,
    LoopMode,
    SavedPoint,
    ScreenGeometry,
    TargetMode,
    TargetRegion,
)
from ..picker import create_screen_picker
from ..storage import load_config, save_config
from .canvas import ScreenPreviewCanvas
from .styles import APP_CSS

TARGET_MODES: list[tuple[TargetMode, str]] = [
    (TargetMode.AROUND_SAVED, "Quanh vị trí đã lưu (lần lượt)"),
    (TargetMode.RANDOM_SAVED, "Ngẫu nhiên giữa các vị trí đã lưu"),
    (TargetMode.CUSTOM_REGION, "Trong vùng khoanh tùy chỉnh"),
    (TargetMode.FULL_SCREEN, "Toàn màn hình ngẫu nhiên"),
]

CLICK_TYPES: list[tuple[ClickType, str]] = [
    (ClickType.SINGLE, "Click đơn"),
    (ClickType.DOUBLE, "Click đúp"),
    (ClickType.HOLD, "Giữ chuột trái"),
]

LOOP_MODES: list[tuple[LoopMode, str]] = [
    (LoopMode.INFINITE, "Lặp liên tục (∞)"),
    (LoopMode.FIXED_CYCLES, "Lặp theo số vòng"),
    (LoopMode.DURATION, "Lặp theo thời lượng"),
]

BACKEND_CHOICES: list[tuple[BackendPreference, str]] = [
    (BackendPreference.AUTO, "Tự động (khuyên dùng)"),
    (BackendPreference.UINPUT, "uinput tuyệt đối"),
    (BackendPreference.YDOTOOL, "ydotool daemon"),
    (BackendPreference.SIMULATION, "Mô phỏng (an toàn)"),
]


def detect_gdk_screen_geometry() -> ScreenGeometry:
    """Query exact logical display bounding box from GDK4 monitors."""
    display = Gdk.Display.get_default()
    if display is None:
        return detect_screen_geometry_fallback()

    monitors = display.get_monitors()
    count = monitors.get_n_items()
    if count <= 0:
        return detect_screen_geometry_fallback()

    min_x = 10**9
    min_y = 10**9
    max_x = -(10**9)
    max_y = -(10**9)
    max_scale = 1.0

    for i in range(count):
        mon = monitors.get_item(i)
        if mon is None:
            continue
        geom = mon.get_geometry()
        min_x = min(min_x, geom.x)
        min_y = min(min_y, geom.y)
        max_x = max(max_x, geom.x + geom.width)
        max_y = max(max_y, geom.y + geom.height)
        try:
            max_scale = max(max_scale, float(mon.get_scale_factor()))
        except Exception:
            pass

    if max_x <= min_x or max_y <= min_y:
        return detect_screen_geometry_fallback()

    return ScreenGeometry(
        x=min_x,
        y=min_y,
        width=max_x - min_x,
        height=max_y - min_y,
        scale=max_scale,
    )


class AutoClickerWindow(Adw.ApplicationWindow):
    """Primary desktop window integrating all Auto-Clicker controls and live telemetry."""

    def __init__(
        self,
        app: Adw.Application,
        config: AppConfig | None = None,
        enable_global_hotkeys: bool = True,
    ) -> None:
        super().__init__(application=app)
        self.set_title("Auto-Clicker")
        self.set_default_size(1020, 740)
        self.set_size_request(860, 620)

        self._config: AppConfig = config if config is not None else load_config()
        self._screen: ScreenGeometry = detect_gdk_screen_geometry()
        self._updating_ui = False
        self._save_timer_id: int | None = None
        self._delayed_capture_id: int | None = None
        self._delayed_capture_left = 0
        self._picker = create_screen_picker()
        self._last_hotkey_ts: dict[str, float] = {}
        self._telemetry = EngineTelemetry()
        self._last_progress_frac: float = -1.0
        self._editable_widgets: list[Gtk.Widget] = []

        # Create OS mouse backend & engine
        backend, warn = create_backend(
            self._config.backend,
            self._screen,
            simulation_override=self._config.simulation_mode,
        )
        self._backend_warning = warn
        self._engine = AutoClickerEngine(
            backend=backend,
            on_telemetry=self._on_engine_telemetry_bg,
            on_log=self._on_engine_log_bg,
            on_running_changed=self._on_engine_running_bg,
        )

        # Start global evdev hotkey + manual-mouse fail-safe monitor
        self._hotkey_monitor = GlobalInputMonitor(
            on_toggle_start_stop=lambda: GLib.idle_add(self._handle_hotkey_start_stop),
            on_capture_position=lambda: GLib.idle_add(self._handle_hotkey_capture),
            on_toggle_pause=lambda: GLib.idle_add(self._handle_hotkey_pause),
            on_manual_mouse_move=lambda: GLib.idle_add(self._handle_failsafe_triggered),
        )
        if enable_global_hotkeys:
            self._hotkey_monitor.start()
        else:
            self._hotkey_monitor.status_message = "Phím tắt trong cửa sổ: F6 • F7 • F8"

        self._build_ui()
        self._sync_ui_from_config()
        self._refresh_points_list()
        self._refresh_footer()
        self._update_canvas()

        # In-window shortcut fallback if global evdev hotkeys aren't available
        if not self._hotkey_monitor.available:
            key_ctrl = Gtk.EventControllerKey()
            key_ctrl.connect("key-pressed", self._on_window_key_pressed)
            self.add_controller(key_ctrl)

        self.connect("close-request", self._on_close_request)

        if self._backend_warning:
            self._append_log("Hệ thống", self._backend_warning, "warning")
        else:
            self._append_log(
                "Hệ thống",
                f"Sẵn sàng ({self._engine.backend.description}) • Màn hình {self._screen.width}×{self._screen.height}",
                "success",
            )

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        self._toast_overlay = Adw.ToastOverlay()
        toolbar_view = Adw.ToolbarView()

        # === HeaderBar ===
        header = Adw.HeaderBar()
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title_box.set_valign(Gtk.Align.CENTER)
        title_lbl = Gtk.Label(label="Auto-Clicker")
        title_lbl.add_css_class("heading")
        self._subtitle_lbl = Gtk.Label(label="Lặp liên tục • Di chuyển tự nhiên")
        self._subtitle_lbl.add_css_class("dim-caption")
        title_box.append(title_lbl)
        title_box.append(self._subtitle_lbl)
        header.set_title_widget(title_box)

        # Left header status pill
        self._status_pill = Gtk.Label(label="● Sẵn sàng")
        self._status_pill.add_css_class("status-pill")
        header.pack_start(self._status_pill)

        # Right header: Simulation mode toggle + Menu
        sim_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sim_box.set_valign(Gtk.Align.CENTER)
        sim_lbl = Gtk.Label(label="Mô phỏng")
        sim_lbl.add_css_class("dim-caption")
        self._sim_switch = Gtk.Switch()
        self._sim_switch.set_valign(Gtk.Align.CENTER)
        self._sim_switch.set_tooltip_text("Chạy thử trên bản đồ mà không di chuột hay click thật")
        self._sim_switch.connect("notify::active", self._on_simulation_toggled)
        self._editable_widgets.append(self._sim_switch)
        sim_box.append(sim_lbl)
        sim_box.append(self._sim_switch)
        header.pack_end(sim_box)

        menu_model = Gio.Menu()
        menu_model.append("Lưu cấu hình preset (JSON)...", "win.export-preset")
        menu_model.append("Tải cấu hình preset (JSON)...", "win.import-preset")
        menu_model.append("Đặt lại mặc định", "win.reset-defaults")
        menu_model.append("Phím tắt & Hướng dẫn", "win.show-help")

        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu_model)
        menu_btn.set_tooltip_text("Tùy chọn & Preset")
        header.pack_end(menu_btn)

        self._register_window_actions()
        toolbar_view.add_top_bar(header)

        # === Main Two-Column Content ===
        main_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        main_box.set_margin_top(12)
        main_box.set_margin_bottom(12)
        main_box.set_margin_start(14)
        main_box.set_margin_end(14)
        main_box.set_vexpand(True)

        # Left scrollable settings column
        left_scroll = Gtk.ScrolledWindow()
        left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        left_scroll.set_min_content_width(420)
        left_scroll.set_size_request(440, -1)
        left_scroll.set_vexpand(True)

        left_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        left_col.set_margin_end(6)
        left_col.append(self._build_saved_points_card())
        left_col.append(self._build_movement_card())
        left_col.append(self._build_click_card())
        left_col.append(self._build_timer_card())
        left_scroll.set_child(left_col)
        main_box.append(left_scroll)

        # Right sticky dashboard column
        right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        right_col.set_hexpand(True)
        right_col.set_vexpand(True)
        right_col.append(self._build_hero_hud_card())
        right_col.append(self._build_canvas_card())
        right_col.append(self._build_log_card())
        main_box.append(right_col)

        toolbar_view.set_content(main_box)

        # === Footer Status Bar ===
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        footer.add_css_class("footer-bar")
        self._footer_backend_lbl = Gtk.Label(xalign=0)
        self._footer_backend_lbl.add_css_class("dim-caption")
        self._footer_hotkeys_lbl = Gtk.Label(xalign=1)
        self._footer_hotkeys_lbl.add_css_class("dim-caption")
        self._footer_hotkeys_lbl.set_hexpand(True)
        self._footer_hotkeys_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        footer.append(self._footer_backend_lbl)
        footer.append(self._footer_hotkeys_lbl)
        toolbar_view.add_bottom_bar(footer)

        self._toast_overlay.set_child(toolbar_view)
        self.set_content(self._toast_overlay)

    def _register_window_actions(self) -> None:
        actions = [
            ("export-preset", self._on_export_preset),
            ("import-preset", self._on_import_preset),
            ("reset-defaults", self._on_reset_defaults),
            ("show-help", self._on_show_help),
        ]
        for name, cb in actions:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", cb)
            self.add_action(action)

    @staticmethod
    def _make_card(number: str, title: str, subtitle: str | None = None) -> tuple[Gtk.Box, Gtk.Box]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("section-card")

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        badge = Gtk.Label(label=number)
        badge.add_css_class("section-badge")
        badge.set_valign(Gtk.Align.CENTER)
        hdr.append(badge)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        lbl = Gtk.Label(label=title, xalign=0)
        lbl.add_css_class("section-header")
        text_col.append(lbl)
        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0)
            sub.add_css_class("dim-caption")
            text_col.append(sub)
        hdr.append(text_col)
        card.append(hdr)
        return card, hdr

    # --- Card 1: Saved Mouse Positions ---
    def _build_saved_points_card(self) -> Gtk.Widget:
        card, hdr = self._make_card(
            "1",
            "Lưu vị trí chuột",
            "Lưu 1 hoặc nhiều vị trí trên màn hình làm mốc di chuyển & click",
        )

        self._clear_pts_btn = Gtk.Button(label="Xóa hết")
        self._clear_pts_btn.add_css_class("flat")
        self._clear_pts_btn.set_halign(Gtk.Align.END)
        self._clear_pts_btn.set_hexpand(True)
        self._clear_pts_btn.connect("clicked", self._on_clear_points)
        self._editable_widgets.append(self._clear_pts_btn)
        hdr.append(self._clear_pts_btn)

        # Quick capture action buttons
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_row.set_homogeneous(True)

        self._pick_screen_btn = Gtk.Button(label="Chọn màn hình")
        self._pick_screen_btn.add_css_class("suggested-action")
        self._pick_screen_btn.set_tooltip_text("Mở tâm ngắm chọn trực tiếp vị trí trên màn hình")
        self._pick_screen_btn.connect("clicked", lambda _b: self._open_overlay("point"))
        self._editable_widgets.append(self._pick_screen_btn)

        self._capture_now_btn = Gtk.Button(label="Lưu ngay (F7)")
        self._capture_now_btn.set_tooltip_text("Lưu vị trí chuột hiện tại (hoặc nhấn F7 bất kỳ lúc nào)")
        self._capture_now_btn.connect("clicked", lambda _b: self._open_overlay("quick_capture"))
        self._editable_widgets.append(self._capture_now_btn)

        self._capture_3s_btn = Gtk.Button(label="Hẹn 3s lưu")
        self._capture_3s_btn.set_tooltip_text("Đếm ngược 3 giây để bạn rê chuột rồi tự động lưu tọa độ")
        self._capture_3s_btn.connect("clicked", self._on_delayed_capture_clicked)
        self._editable_widgets.append(self._capture_3s_btn)

        btn_row.append(self._pick_screen_btn)
        btn_row.append(self._capture_now_btn)
        btn_row.append(self._capture_3s_btn)
        card.append(btn_row)

        # Manual coordinate entry row
        manual_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        lbl_x = Gtk.Label(label="X:")
        lbl_x.add_css_class("field-label")
        self._manual_x = Gtk.SpinButton.new_with_range(
            self._screen.x, self._screen.x + max(1, self._screen.width - 1), 1
        )
        self._manual_x.set_value(self._screen.x + self._screen.width // 2)
        self._manual_x.set_hexpand(True)

        lbl_y = Gtk.Label(label="Y:")
        lbl_y.add_css_class("field-label")
        self._manual_y = Gtk.SpinButton.new_with_range(
            self._screen.y, self._screen.y + max(1, self._screen.height - 1), 1
        )
        self._manual_y.set_value(self._screen.y + self._screen.height // 2)
        self._manual_y.set_hexpand(True)

        add_btn = Gtk.Button(label="+ Thêm")
        add_btn.connect("clicked", self._on_add_manual_point)
        self._editable_widgets.extend([self._manual_x, self._manual_y, add_btn])

        manual_row.append(lbl_x)
        manual_row.append(self._manual_x)
        manual_row.append(lbl_y)
        manual_row.append(self._manual_y)
        manual_row.append(add_btn)
        card.append(manual_row)

        # Saved points list
        self._points_empty_lbl = Gtk.Label(
            label="Chưa có vị trí nào. Nhấn 'Chọn màn hình', nhấn F7, hoặc click trực tiếp lên bản đồ bên phải.",
            xalign=0,
            wrap=True,
        )
        self._points_empty_lbl.add_css_class("dim-caption")
        card.append(self._points_empty_lbl)

        self._points_listbox = Gtk.ListBox()
        self._points_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self._points_listbox.add_css_class("points-list")
        card.append(self._points_listbox)

        return card

    # --- Card 2: Natural Movement to Random Point ---
    def _build_movement_card(self) -> Gtk.Widget:
        card, _ = self._make_card(
            "2",
            "Di chuyển tự nhiên đến điểm ngẫu nhiên",
            "Quỹ đạo cong Bezier kết hợp gia tốc mượt giống tay người",
        )

        # Target mode dropdown
        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mode_lbl = Gtk.Label(label="Chế độ mục tiêu", xalign=0)
        mode_lbl.add_css_class("field-label")
        mode_lbl.set_hexpand(True)
        self._target_mode_dd = Gtk.DropDown.new_from_strings([label for _, label in TARGET_MODES])
        self._target_mode_dd.connect("notify::selected", self._on_config_widget_changed)
        self._editable_widgets.append(self._target_mode_dd)
        mode_row.append(mode_lbl)
        mode_row.append(self._target_mode_dd)
        card.append(mode_row)

        # Contextual: Random radius around saved point
        self._radius_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        rad_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        rad_lbl = Gtk.Label(label="Bán kính ngẫu nhiên quanh điểm đã lưu", xalign=0)
        rad_lbl.add_css_class("field-label")
        rad_lbl.set_hexpand(True)
        self._radius_val_lbl = Gtk.Label(label="30 px")
        self._radius_val_lbl.add_css_class("coord-chip")
        rad_top.append(rad_lbl)
        rad_top.append(self._radius_val_lbl)

        self._radius_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 300, 5)
        self._radius_scale.set_draw_value(False)
        self._radius_scale.connect("value-changed", self._on_radius_changed)
        self._editable_widgets.append(self._radius_scale)
        self._radius_box.append(rad_top)
        self._radius_box.append(self._radius_scale)
        card.append(self._radius_box)

        # Contextual: Custom region picker
        self._region_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._region_lbl = Gtk.Label(label="(200, 150) → (1200, 750)", xalign=0)
        self._region_lbl.add_css_class("coord-chip")
        self._region_lbl.set_hexpand(True)
        self._pick_region_btn = Gtk.Button(label="Khoanh vùng trên màn hình")
        self._pick_region_btn.connect("clicked", lambda _b: self._open_overlay("region"))
        self._editable_widgets.append(self._pick_region_btn)
        self._region_box.append(self._region_lbl)
        self._region_box.append(self._pick_region_btn)
        card.append(self._region_box)

        # Contextual: Full-screen safe border margin
        self._margin_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        margin_lbl = Gtk.Label(label="Lề an toàn viền màn hình (px)", xalign=0)
        margin_lbl.add_css_class("field-label")
        margin_lbl.set_hexpand(True)
        self._margin_spin = Gtk.SpinButton.new_with_range(0, 300, 5)
        self._margin_spin.connect("value-changed", self._on_config_widget_changed)
        self._editable_widgets.append(self._margin_spin)
        self._margin_box.append(margin_lbl)
        self._margin_box.append(self._margin_spin)
        card.append(self._margin_box)

        # Speed quick presets + min/max duration
        speed_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        spd_lbl = Gtk.Label(label="Thời gian di chuyển (giây)", xalign=0)
        spd_lbl.add_css_class("field-label")
        spd_lbl.set_hexpand(True)
        speed_hdr.append(spd_lbl)

        for label, dmin, dmax in (("Nhanh", 0.15, 0.30), ("Tự nhiên", 0.30, 0.65), ("Chậm", 0.65, 1.25)):
            pill = Gtk.Button(label=label)
            pill.add_css_class("preset-pill")
            pill.connect("clicked", self._on_speed_preset, dmin, dmax)
            self._editable_widgets.append(pill)
            speed_hdr.append(pill)
        card.append(speed_hdr)

        dur_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dur_row.append(Gtk.Label(label="Từ:"))
        self._dur_min_spin = Gtk.SpinButton.new_with_range(0.05, 5.0, 0.05)
        self._dur_min_spin.set_digits(2)
        self._dur_min_spin.set_hexpand(True)
        self._dur_min_spin.connect("value-changed", self._on_config_widget_changed)
        dur_row.append(self._dur_min_spin)

        dur_row.append(Gtk.Label(label="Đến:"))
        self._dur_max_spin = Gtk.SpinButton.new_with_range(0.05, 5.0, 0.05)
        self._dur_max_spin.set_digits(2)
        self._dur_max_spin.set_hexpand(True)
        self._dur_max_spin.connect("value-changed", self._on_config_widget_changed)
        dur_row.append(self._dur_max_spin)
        self._editable_widgets.extend([self._dur_min_spin, self._dur_max_spin])
        card.append(dur_row)

        # Natural toggles
        self._curve_switch = self._add_switch_row(
            card, "Quỹ đạo cong tự nhiên (Bezier)", self._on_config_widget_changed
        )
        self._jitter_switch = self._add_switch_row(
            card, "Rung tay nhẹ & hiệu chỉnh điểm dừng", self._on_config_widget_changed
        )
        self._return_switch = self._add_switch_row(
            card, "Quay về vị trí đã lưu sau khi click", self._on_config_widget_changed
        )

        return card

    # --- Card 3: Left Click ---
    def _build_click_card(self) -> Gtk.Widget:
        card, _ = self._make_card(
            "3",
            "Click chuột trái",
            "Tự động nhấn chuột trái với độ giữ phím giống người thật",
        )

        self._click_enabled_switch = self._add_switch_row(
            card, "Bật click chuột trái sau khi di chuyển", self._on_config_widget_changed
        )

        self._click_options_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        type_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        t_lbl = Gtk.Label(label="Kiểu click", xalign=0)
        t_lbl.add_css_class("field-label")
        t_lbl.set_hexpand(True)
        self._click_type_dd = Gtk.DropDown.new_from_strings([label for _, label in CLICK_TYPES])
        self._click_type_dd.connect("notify::selected", self._on_config_widget_changed)
        self._editable_widgets.append(self._click_type_dd)
        type_row.append(t_lbl)
        type_row.append(self._click_type_dd)
        self._click_options_box.append(type_row)

        count_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        c_lbl = Gtk.Label(label="Số lần click mỗi vòng", xalign=0)
        c_lbl.add_css_class("field-label")
        c_lbl.set_hexpand(True)
        self._clicks_count_spin = Gtk.SpinButton.new_with_range(1, 20, 1)
        self._clicks_count_spin.connect("value-changed", self._on_config_widget_changed)
        self._editable_widgets.append(self._clicks_count_spin)
        count_row.append(c_lbl)
        count_row.append(self._clicks_count_spin)
        self._click_options_box.append(count_row)

        hold_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        h_lbl = Gtk.Label(label="Giữ phím (ms):", xalign=0)
        h_lbl.add_css_class("field-label")
        self._hold_min_spin = Gtk.SpinButton.new_with_range(15, 2000, 5)
        self._hold_min_spin.set_hexpand(True)
        self._hold_min_spin.connect("value-changed", self._on_config_widget_changed)
        self._hold_max_spin = Gtk.SpinButton.new_with_range(15, 2000, 5)
        self._hold_max_spin.set_hexpand(True)
        self._hold_max_spin.connect("value-changed", self._on_config_widget_changed)
        self._editable_widgets.extend([self._hold_min_spin, self._hold_max_spin])
        hold_row.append(h_lbl)
        hold_row.append(self._hold_min_spin)
        hold_row.append(Gtk.Label(label="–"))
        hold_row.append(self._hold_max_spin)
        self._click_options_box.append(hold_row)

        card.append(self._click_options_box)
        return card

    # --- Card 4: Timer & Continuous Loop ---
    def _build_timer_card(self) -> Gtk.Widget:
        card, _ = self._make_card(
            "4",
            "Đếm giờ & Lặp lại liên tục",
            "Thiết lập chu kỳ nghỉ, đếm ngược khởi động và chế độ lặp vô hạn",
        )

        # Loop mode
        loop_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        l_lbl = Gtk.Label(label="Chế độ lặp", xalign=0)
        l_lbl.add_css_class("field-label")
        l_lbl.set_hexpand(True)
        self._loop_mode_dd = Gtk.DropDown.new_from_strings([label for _, label in LOOP_MODES])
        self._loop_mode_dd.connect("notify::selected", self._on_config_widget_changed)
        self._editable_widgets.append(self._loop_mode_dd)
        loop_row.append(l_lbl)
        loop_row.append(self._loop_mode_dd)
        card.append(loop_row)

        # Conditional: Fixed cycles
        self._max_cycles_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mc_lbl = Gtk.Label(label="Số vòng tối đa", xalign=0)
        mc_lbl.add_css_class("field-label")
        mc_lbl.set_hexpand(True)
        self._max_cycles_spin = Gtk.SpinButton.new_with_range(1, 100000, 5)
        self._max_cycles_spin.connect("value-changed", self._on_config_widget_changed)
        self._editable_widgets.append(self._max_cycles_spin)
        self._max_cycles_row.append(mc_lbl)
        self._max_cycles_row.append(self._max_cycles_spin)
        card.append(self._max_cycles_row)

        # Conditional: Duration limit
        self._duration_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        dl_lbl = Gtk.Label(label="Tự dừng sau:", xalign=0)
        dl_lbl.add_css_class("field-label")
        dl_lbl.set_hexpand(True)
        self._dur_limit_min = Gtk.SpinButton.new_with_range(0, 1440, 1)
        self._dur_limit_sec = Gtk.SpinButton.new_with_range(0, 59, 5)
        self._dur_limit_min.connect("value-changed", self._on_config_widget_changed)
        self._dur_limit_sec.connect("value-changed", self._on_config_widget_changed)
        self._editable_widgets.extend([self._dur_limit_min, self._dur_limit_sec])
        self._duration_row.append(dl_lbl)
        self._duration_row.append(self._dur_limit_min)
        self._duration_row.append(Gtk.Label(label="phút"))
        self._duration_row.append(self._dur_limit_sec)
        self._duration_row.append(Gtk.Label(label="giây"))
        card.append(self._duration_row)

        # Interval & random jitter
        int_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        i_lbl = Gtk.Label(label="Khoảng nghỉ giữa các vòng (s)", xalign=0)
        i_lbl.add_css_class("field-label")
        i_lbl.set_hexpand(True)
        self._interval_spin = Gtk.SpinButton.new_with_range(0.05, 3600.0, 0.5)
        self._interval_spin.set_digits(2)
        self._interval_spin.connect("value-changed", self._on_config_widget_changed)
        self._editable_widgets.append(self._interval_spin)
        int_row.append(i_lbl)
        int_row.append(self._interval_spin)
        card.append(int_row)

        jit_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        j_lbl = Gtk.Label(label="Ngẫu nhiên khoảng nghỉ ± (s)", xalign=0)
        j_lbl.add_css_class("field-label")
        j_lbl.set_hexpand(True)
        self._jitter_spin = Gtk.SpinButton.new_with_range(0.0, 300.0, 0.1)
        self._jitter_spin.set_digits(2)
        self._jitter_spin.connect("value-changed", self._on_config_widget_changed)
        self._editable_widgets.append(self._jitter_spin)
        jit_row.append(j_lbl)
        jit_row.append(self._jitter_spin)
        card.append(jit_row)

        delay_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        d_lbl = Gtk.Label(label="Đếm ngược trước khi bắt đầu (s)", xalign=0)
        d_lbl.add_css_class("field-label")
        d_lbl.set_hexpand(True)
        self._start_delay_spin = Gtk.SpinButton.new_with_range(0, 60, 1)
        self._start_delay_spin.connect("value-changed", self._on_config_widget_changed)
        self._editable_widgets.append(self._start_delay_spin)
        delay_row.append(d_lbl)
        delay_row.append(self._start_delay_spin)
        card.append(delay_row)

        # Collapsible safety & backend section (Gtk.Revealer avoids Gtk.Expander Gizmo warnings)
        adv_toggle = Gtk.ToggleButton()
        adv_toggle.add_css_class("flat")
        adv_toggle_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._adv_arrow = Gtk.Image.new_from_icon_name("pan-end-symbolic")
        adv_lbl = Gtk.Label(label="Nâng cao & An toàn", xalign=0)
        adv_lbl.add_css_class("field-label")
        adv_toggle_box.append(self._adv_arrow)
        adv_toggle_box.append(adv_lbl)
        adv_toggle.set_child(adv_toggle_box)

        adv_revealer = Gtk.Revealer()
        adv_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        adv_revealer.set_transition_duration(160)
        adv_revealer.set_reveal_child(False)

        adv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        adv_box.set_margin_top(6)

        self._failsafe_switch = self._add_switch_row(
            adv_box,
            "Tự dừng khi tôi di chuột/touchpad thật",
            self._on_config_widget_changed,
            tooltip="Phát hiện di chuyển từ chuột hoặc touchpad vật lý để dừng vòng lặp ngay lập tức",
        )

        be_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        be_lbl = Gtk.Label(label="Backend chuột", xalign=0)
        be_lbl.add_css_class("field-label")
        be_lbl.set_hexpand(True)
        self._backend_dd = Gtk.DropDown.new_from_strings([label for _, label in BACKEND_CHOICES])
        self._backend_dd.connect("notify::selected", self._on_backend_changed)
        self._editable_widgets.append(self._backend_dd)
        be_row.append(be_lbl)
        be_row.append(self._backend_dd)
        adv_box.append(be_row)

        adv_revealer.set_child(adv_box)

        def _on_adv_toggled(btn: Gtk.ToggleButton) -> None:
            opened = btn.get_active()
            adv_revealer.set_reveal_child(opened)
            self._adv_arrow.set_from_icon_name("pan-down-symbolic" if opened else "pan-end-symbolic")

        adv_toggle.connect("toggled", _on_adv_toggled)
        card.append(adv_toggle)
        card.append(adv_revealer)

        return card

    # --- Right Column Top: Hero Timer HUD & Controls ---
    def _build_hero_hud_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.add_css_class("hero-card")

        # KPI Telemetry row
        kpi_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        kpi_row.set_homogeneous(True)

        self._kpi_countdown_lbl = self._make_kpi_box(kpi_row, "ĐẾM NGƯỢC", "00:00.0", "kpi-value-accent")
        self._kpi_elapsed_lbl = self._make_kpi_box(kpi_row, "ĐÃ CHẠY", "00:00:00", "kpi-value-green")
        self._kpi_cycles_lbl = self._make_kpi_box(kpi_row, "VÒNG / CLICK", "0 / 0", "kpi-value-amber")
        card.append(kpi_row)

        # Progress bar + status line
        prog_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self._phase_status_lbl = Gtk.Label(label="Sẵn sàng — Nhấn Bắt đầu hoặc phím F6", xalign=0)
        self._phase_status_lbl.add_css_class("dim-caption")
        self._phase_status_lbl.set_ellipsize(Pango.EllipsizeMode.END)

        self._progress_bar = Gtk.ProgressBar()
        self._progress_bar.add_css_class("hero-progress")
        prog_box.append(self._phase_status_lbl)
        prog_box.append(self._progress_bar)
        card.append(prog_box)

        # Start/Stop + Pause/Resume primary action row
        ctrl_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

        self._start_stop_btn = Gtk.Button(label="▶  Bắt đầu lặp (F6)")
        self._start_stop_btn.add_css_class("start-btn")
        self._start_stop_btn.set_hexpand(True)
        self._start_stop_btn.connect("clicked", self._on_start_stop_clicked)

        self._pause_btn = Gtk.Button(label="⏸  Tạm dừng (F8)")
        self._pause_btn.add_css_class("pause-btn")
        self._pause_btn.set_sensitive(False)
        self._pause_btn.connect("clicked", self._on_pause_clicked)

        ctrl_row.append(self._start_stop_btn)
        ctrl_row.append(self._pause_btn)
        card.append(ctrl_row)

        return card

    @staticmethod
    def _make_kpi_box(parent: Gtk.Box, title: str, initial: str, value_css: str) -> Gtk.Label:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("kpi-box")
        t = Gtk.Label(label=title, xalign=0)
        t.add_css_class("kpi-title")
        v = Gtk.Label(label=initial, xalign=0)
        v.add_css_class("kpi-value")
        v.add_css_class(value_css)
        box.append(t)
        box.append(v)
        parent.append(box)
        return v

    # --- Right Column Middle: Screen Map & Test Actions ---
    def _build_canvas_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("section-card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="Bản đồ màn hình & Quỹ đạo trực tiếp", xalign=0)
        title.add_css_class("section-header")
        title.set_hexpand(True)
        top.append(title)

        self._test_move_btn = Gtk.Button(label="Thử di chuyển")
        self._test_move_btn.add_css_class("preset-pill")
        self._test_move_btn.set_tooltip_text("Chạy thử 1 lần di chuyển tự nhiên tới điểm ngẫu nhiên")
        self._test_move_btn.connect("clicked", self._on_test_move_clicked)
        self._editable_widgets.append(self._test_move_btn)

        self._test_click_btn = Gtk.Button(label="Thử click")
        self._test_click_btn.add_css_class("preset-pill")
        self._test_click_btn.set_tooltip_text("Chạy thử 1 lần click chuột trái")
        self._test_click_btn.connect("clicked", self._on_test_click_clicked)
        self._editable_widgets.append(self._test_click_btn)

        top.append(self._test_move_btn)
        top.append(self._test_click_btn)
        card.append(top)

        canvas_frame = Gtk.Box()
        canvas_frame.set_hexpand(True)
        canvas_frame.set_overflow(Gtk.Overflow.HIDDEN)
        canvas_frame.add_css_class("canvas-frame")
        self._canvas = ScreenPreviewCanvas(
            screen=self._screen,
            on_quick_add_point=self._on_canvas_quick_add,
        )
        canvas_frame.append(self._canvas)
        card.append(canvas_frame)

        legend = Gtk.Label(
            label="● Điểm đã lưu   ◌ Vùng ngẫu nhiên   〰 Quỹ đạo Bezier   ◎ Click trái",
            xalign=0,
        )
        legend.add_css_class("dim-caption")
        card.append(legend)

        return card

    # --- Right Column Bottom: Activity Log ---
    def _build_log_card(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("section-card")
        card.set_vexpand(True)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="Nhật ký hoạt động", xalign=0)
        title.add_css_class("section-header")
        title.set_hexpand(True)
        clear_btn = Gtk.Button(label="Xóa")
        clear_btn.add_css_class("flat")
        clear_btn.connect("clicked", self._on_clear_log)
        top.append(title)
        top.append(clear_btn)
        card.append(top)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_min_content_height(110)

        self._log_view = Gtk.TextView()
        self._log_view.set_editable(False)
        self._log_view.set_cursor_visible(False)
        self._log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._log_view.add_css_class("activity-log")
        self._log_buffer = self._log_view.get_buffer()
        self._log_buffer.create_tag("time", foreground="#64748b")
        self._log_buffer.create_tag("info", foreground="#94a3b8")
        self._log_buffer.create_tag("success", foreground="#10b981")
        self._log_buffer.create_tag("warning", foreground="#f59e0b")
        self._log_buffer.create_tag("error", foreground="#ef4444")

        scroll.set_child(self._log_view)
        card.append(scroll)
        return card

    def _add_switch_row(
        self,
        parent: Gtk.Box,
        label_text: str,
        callback,
        tooltip: str | None = None,
    ) -> Gtk.Switch:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label=label_text, xalign=0)
        lbl.add_css_class("field-label")
        lbl.set_hexpand(True)
        sw = Gtk.Switch()
        sw.set_valign(Gtk.Align.CENTER)
        if tooltip:
            lbl.set_tooltip_text(tooltip)
            sw.set_tooltip_text(tooltip)
        sw.connect("notify::active", callback)
        self._editable_widgets.append(sw)
        row.append(lbl)
        row.append(sw)
        parent.append(row)
        return sw

    # ------------------------------------------------------------------
    # Config <-> UI Synchronization
    # ------------------------------------------------------------------
    def _sync_ui_from_config(self) -> None:
        self._updating_ui = True
        try:
            cfg = self._config
            self._sim_switch.set_active(cfg.simulation_mode)

            # Movement
            mode_idx = next(
                (i for i, (m, _) in enumerate(TARGET_MODES) if m == cfg.movement.target_mode),
                0,
            )
            self._target_mode_dd.set_selected(mode_idx)
            self._radius_scale.set_value(cfg.movement.random_radius)
            self._radius_val_lbl.set_text(f"{cfg.movement.random_radius} px")
            l, t, r, b = cfg.movement.region.normalized()
            self._region_lbl.set_text(f"({l}, {t}) → ({r}, {b})")
            self._margin_spin.set_value(cfg.movement.screen_margin)
            self._dur_min_spin.set_value(cfg.movement.duration_min)
            self._dur_max_spin.set_value(cfg.movement.duration_max)
            self._curve_switch.set_active(cfg.movement.natural_curve)
            self._jitter_switch.set_active(cfg.movement.human_jitter)
            self._return_switch.set_active(cfg.movement.return_to_saved)

            # Click
            self._click_enabled_switch.set_active(cfg.click.enabled)
            ct_idx = next(
                (i for i, (ct, _) in enumerate(CLICK_TYPES) if ct == cfg.click.click_type),
                0,
            )
            self._click_type_dd.set_selected(ct_idx)
            self._clicks_count_spin.set_value(cfg.click.clicks_per_cycle)
            self._hold_min_spin.set_value(cfg.click.hold_min_ms)
            self._hold_max_spin.set_value(cfg.click.hold_max_ms)

            # Timer
            lm_idx = next(
                (i for i, (lm, _) in enumerate(LOOP_MODES) if lm == cfg.timer.loop_mode),
                0,
            )
            self._loop_mode_dd.set_selected(lm_idx)
            self._max_cycles_spin.set_value(cfg.timer.max_cycles)
            mins, secs = divmod(cfg.timer.max_duration_sec, 60)
            self._dur_limit_min.set_value(mins)
            self._dur_limit_sec.set_value(secs)
            self._interval_spin.set_value(cfg.timer.interval_sec)
            self._jitter_spin.set_value(cfg.timer.interval_jitter_sec)
            self._start_delay_spin.set_value(cfg.timer.start_delay_sec)

            # Advanced
            self._failsafe_switch.set_active(cfg.failsafe_on_manual_move)
            be_idx = next(
                (i for i, (be, _) in enumerate(BACKEND_CHOICES) if be == cfg.backend),
                0,
            )
            self._backend_dd.set_selected(be_idx)

            self._update_contextual_visibility()
        finally:
            self._updating_ui = False

    def _read_config_from_ui(self) -> None:
        cfg = self._config
        cfg.simulation_mode = self._sim_switch.get_active()

        # Movement
        sel_mode = self._target_mode_dd.get_selected()
        if 0 <= sel_mode < len(TARGET_MODES):
            cfg.movement.target_mode = TARGET_MODES[sel_mode][0]
        cfg.movement.random_radius = int(round(self._radius_scale.get_value()))
        cfg.movement.screen_margin = int(self._margin_spin.get_value())
        dmin = float(self._dur_min_spin.get_value())
        dmax = float(self._dur_max_spin.get_value())
        cfg.movement.duration_min = min(dmin, dmax)
        cfg.movement.duration_max = max(dmin, dmax)
        cfg.movement.natural_curve = self._curve_switch.get_active()
        cfg.movement.human_jitter = self._jitter_switch.get_active()
        cfg.movement.return_to_saved = self._return_switch.get_active()

        # Click
        cfg.click.enabled = self._click_enabled_switch.get_active()
        sel_ct = self._click_type_dd.get_selected()
        if 0 <= sel_ct < len(CLICK_TYPES):
            cfg.click.click_type = CLICK_TYPES[sel_ct][0]
        cfg.click.clicks_per_cycle = int(self._clicks_count_spin.get_value())
        hmin = int(self._hold_min_spin.get_value())
        hmax = int(self._hold_max_spin.get_value())
        cfg.click.hold_min_ms = min(hmin, hmax)
        cfg.click.hold_max_ms = max(hmin, hmax)

        # Timer
        sel_lm = self._loop_mode_dd.get_selected()
        if 0 <= sel_lm < len(LOOP_MODES):
            cfg.timer.loop_mode = LOOP_MODES[sel_lm][0]
        cfg.timer.max_cycles = int(self._max_cycles_spin.get_value())
        total_sec = int(self._dur_limit_min.get_value()) * 60 + int(self._dur_limit_sec.get_value())
        cfg.timer.max_duration_sec = max(1, total_sec)
        cfg.timer.interval_sec = float(self._interval_spin.get_value())
        cfg.timer.interval_jitter_sec = float(self._jitter_spin.get_value())
        cfg.timer.start_delay_sec = int(self._start_delay_spin.get_value())

        # Advanced
        cfg.failsafe_on_manual_move = self._failsafe_switch.get_active()
        sel_be = self._backend_dd.get_selected()
        if 0 <= sel_be < len(BACKEND_CHOICES):
            cfg.backend = BACKEND_CHOICES[sel_be][0]

    @staticmethod
    def _set_visible_if_changed(widget: Gtk.Widget, visible: bool) -> None:
        if widget.get_visible() != visible:
            widget.set_visible(visible)

    def _update_contextual_visibility(self) -> None:
        mode = self._config.movement.target_mode
        self._set_visible_if_changed(
            self._radius_box, mode in (TargetMode.AROUND_SAVED, TargetMode.RANDOM_SAVED)
        )
        self._set_visible_if_changed(self._region_box, mode == TargetMode.CUSTOM_REGION)
        self._set_visible_if_changed(self._margin_box, mode == TargetMode.FULL_SCREEN)
        self._click_options_box.set_sensitive(self._config.click.enabled)

        lm = self._config.timer.loop_mode
        self._set_visible_if_changed(self._max_cycles_row, lm == LoopMode.FIXED_CYCLES)
        self._set_visible_if_changed(self._duration_row, lm == LoopMode.DURATION)

        subtitle_parts = [
            {
                LoopMode.INFINITE: "Lặp liên tục (∞)",
                LoopMode.FIXED_CYCLES: f"Lặp {self._config.timer.max_cycles} vòng",
                LoopMode.DURATION: f"Đếm giờ {format_duration_hms(self._config.timer.max_duration_sec)}",
            }[lm]
        ]
        if self._engine.backend.is_simulation:
            subtitle_parts.append("Chế độ Mô phỏng")
        else:
            subtitle_parts.append("Di chuyển tự nhiên")
        self._subtitle_lbl.set_text(" • ".join(subtitle_parts))

    def _schedule_save(self) -> None:
        if self._save_timer_id is not None:
            GLib.source_remove(self._save_timer_id)
        self._save_timer_id = GLib.timeout_add(400, self._flush_save)

    def _flush_save(self) -> bool:
        self._save_timer_id = None
        try:
            save_config(self._config)
        except Exception:
            pass
        return False

    # ------------------------------------------------------------------
    # Config Event Handlers
    # ------------------------------------------------------------------
    def _on_config_widget_changed(self, *_args) -> bool:
        if self._updating_ui:
            return False
        # Schedule read after Gtk.Switch commits new active state
        GLib.idle_add(self._apply_ui_config_change)
        return False

    def _apply_ui_config_change(self) -> bool:
        if self._updating_ui:
            return False
        self._read_config_from_ui()
        self._update_contextual_visibility()
        self._update_canvas()
        self._schedule_save()
        return False

    def _on_radius_changed(self, scale: Gtk.Scale) -> None:
        val = int(round(scale.get_value()))
        self._radius_val_lbl.set_text(f"{val} px")
        if not self._updating_ui:
            self._config.movement.random_radius = val
            self._update_canvas()
            self._schedule_save()

    def _on_speed_preset(self, _btn: Gtk.Button, dmin: float, dmax: float) -> None:
        self._updating_ui = True
        try:
            self._dur_min_spin.set_value(dmin)
            self._dur_max_spin.set_value(dmax)
            self._config.movement.duration_min = dmin
            self._config.movement.duration_max = dmax
        finally:
            self._updating_ui = False
        self._schedule_save()

    def _on_simulation_toggled(self, sw: Gtk.Switch, _pspec) -> None:
        if self._updating_ui:
            return
        self._config.simulation_mode = bool(sw.get_active())
        self._rebuild_backend()

    def _on_backend_changed(self, *_args) -> None:
        if self._updating_ui:
            return
        sel = self._backend_dd.get_selected()
        if 0 <= sel < len(BACKEND_CHOICES):
            self._config.backend = BACKEND_CHOICES[sel][0]
            self._rebuild_backend()

    def _rebuild_backend(self) -> bool:
        if self._engine.is_running():
            return False
        old_backend = self._engine.backend
        last_pos = old_backend.last_position()
        old_backend.close()

        new_backend, warn = create_backend(
            self._config.backend,
            self._screen,
            simulation_override=self._config.simulation_mode,
        )
        new_backend.set_known_position(*last_pos)
        self._engine.set_backend(new_backend)
        self._backend_warning = warn
        self._update_contextual_visibility()
        self._refresh_footer()
        self._refresh_status_pill()
        self._schedule_save()
        if warn:
            self._show_toast(warn)
            self._append_log("Hệ thống", warn, "warning")
        else:
            self._append_log("Hệ thống", f"Đã chuyển backend: {new_backend.description}", "info")
        return False

    # ------------------------------------------------------------------
    # Saved Points Management
    # ------------------------------------------------------------------
    def _add_saved_point(self, x: int, y: int, source: str = "") -> None:
        cx, cy = self._screen.clamp(x, y)
        ix, iy = int(round(cx)), int(round(cy))
        idx = len(self._config.saved_points) + 1
        pt = SavedPoint(x=ix, y=iy, label=f"Điểm #{idx}")
        self._config.saved_points.append(pt)
        self._engine.backend.set_known_position(ix, iy)
        self._telemetry.current_pos = (float(ix), float(iy))
        self._refresh_points_list()
        self._update_canvas()
        self._schedule_save()
        suffix = f" ({source})" if source else ""
        self._show_toast(f"Đã lưu vị trí ({ix}, {iy}){suffix}")
        self._append_log("Vị trí", f"Lưu {pt.label}: ({ix}, {iy}){suffix}", "success")

    def _on_add_manual_point(self, _btn: Gtk.Button) -> None:
        self._add_saved_point(
            int(self._manual_x.get_value()),
            int(self._manual_y.get_value()),
            "nhập tay",
        )

    def _on_canvas_quick_add(self, x: int, y: int) -> None:
        if self._engine.is_running():
            return
        self._add_saved_point(x, y, "bản đồ")

    def _on_clear_points(self, _btn: Gtk.Button) -> None:
        if not self._config.saved_points:
            return
        self._config.saved_points.clear()
        self._refresh_points_list()
        self._update_canvas()
        self._schedule_save()
        self._show_toast("Đã xóa toàn bộ vị trí đã lưu")

    def _on_delete_point(self, idx: int) -> None:
        if 0 <= idx < len(self._config.saved_points):
            removed = self._config.saved_points.pop(idx)
            self._refresh_points_list()
            self._update_canvas()
            self._schedule_save()
            self._append_log("Vị trí", f"Đã xóa ({removed.x}, {removed.y})", "info")

    def _on_move_point_order(self, idx: int, delta: int) -> None:
        new_idx = idx + delta
        pts = self._config.saved_points
        if 0 <= idx < len(pts) and 0 <= new_idx < len(pts):
            pts[idx], pts[new_idx] = pts[new_idx], pts[idx]
            self._refresh_points_list()
            self._update_canvas()
            self._schedule_save()

    def _on_jump_to_point(self, idx: int) -> None:
        if 0 <= idx < len(self._config.saved_points) and not self._engine.is_running():
            pt = self._config.saved_points[idx]
            self._engine.run_jump_to_point(pt.x, pt.y, natural=self._config.movement.natural_curve)

    def _refresh_points_list(self) -> None:
        while (child := self._points_listbox.get_first_child()) is not None:
            self._points_listbox.remove(child)

        pts = self._config.saved_points
        self._points_empty_lbl.set_visible(len(pts) == 0)
        self._clear_pts_btn.set_visible(len(pts) > 0)

        for idx, pt in enumerate(pts):
            row = Gtk.ListBoxRow()
            if idx == self._telemetry.active_point_index and self._telemetry.running:
                row.add_css_class("active-point-row")

            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_valign(Gtk.Align.CENTER)

            num = Gtk.Label(label=f"#{idx + 1}")
            num.add_css_class("section-badge")
            box.append(num)

            coord = Gtk.Label(label=f"({pt.x}, {pt.y})", xalign=0)
            coord.add_css_class("coord-chip")
            coord.set_hexpand(True)
            box.append(coord)

            jump_btn = Gtk.Button(icon_name="go-jump-symbolic")
            jump_btn.add_css_class("flat")
            jump_btn.set_tooltip_text("Di chuyển thử chuột tới vị trí này")
            jump_btn.set_sensitive(not self._engine.is_running())
            jump_btn.connect("clicked", lambda _b, i=idx: self._on_jump_to_point(i))
            box.append(jump_btn)

            if len(pts) > 1:
                up_btn = Gtk.Button(icon_name="go-up-symbolic")
                up_btn.add_css_class("flat")
                up_btn.set_sensitive(idx > 0 and not self._engine.is_running())
                up_btn.connect("clicked", lambda _b, i=idx: self._on_move_point_order(i, -1))
                box.append(up_btn)

                dn_btn = Gtk.Button(icon_name="go-down-symbolic")
                dn_btn.add_css_class("flat")
                dn_btn.set_sensitive(idx < len(pts) - 1 and not self._engine.is_running())
                dn_btn.connect("clicked", lambda _b, i=idx: self._on_move_point_order(i, 1))
                box.append(dn_btn)

            del_btn = Gtk.Button(icon_name="user-trash-symbolic")
            del_btn.add_css_class("flat")
            del_btn.set_tooltip_text("Xóa vị trí này")
            del_btn.set_sensitive(not self._engine.is_running())
            del_btn.connect("clicked", lambda _b, i=idx: self._on_delete_point(i))
            box.append(del_btn)

            row.set_child(box)
            self._points_listbox.append(row)

    # ------------------------------------------------------------------
    # Screen Picker Overlay & Delayed Capture
    # ------------------------------------------------------------------
    def _open_overlay(self, mode: str) -> None:
        if self._picker.is_active:
            return
        if self._engine.is_running():
            self._show_toast("Hãy dừng vòng lặp trước khi chọn vị trí mới")
            return

        # Runs in its own process: this one is a Wayland client, and GNOME paints black
        # behind fullscreen Wayland windows (see overlay_cli).
        source = "F7" if mode == "quick_capture" else "màn hình"

        def in_main_loop(callback, *args) -> None:  # picker callbacks come from a thread
            def run() -> bool:
                callback(*args)
                return False

            GLib.idle_add(run)

        opened = self._picker.open(
            mode,
            self._screen,
            list(self._config.saved_points),
            on_point=lambda x, y: in_main_loop(self._add_saved_point, x, y, source),
            on_region=lambda *region: in_main_loop(self._on_region_picked, *region),
            on_closed=lambda error: in_main_loop(self._on_picker_closed, error),
        )
        if not opened:
            self._show_toast("Không mở được lớp chọn vị trí trên màn hình.")

    def _on_picker_closed(self, error: str | None) -> None:
        if error:
            self._show_toast(error)

    def _on_region_picked(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self._config.movement.region = TargetRegion(x1=x1, y1=y1, x2=x2, y2=y2)
        self._config.movement.target_mode = TargetMode.CUSTOM_REGION
        self._sync_ui_from_config()
        self._update_canvas()
        self._schedule_save()
        self._show_toast(f"Đã chọn vùng ({x1}, {y1}) → ({x2}, {y2})")
        self._append_log("Vùng chọn", f"Đã cập nhật vùng ngẫu nhiên ({x1}, {y1}) → ({x2}, {y2})", "success")

    def _on_delayed_capture_clicked(self, _btn: Gtk.Button) -> None:
        if self._delayed_capture_id is not None:
            GLib.source_remove(self._delayed_capture_id)
            self._delayed_capture_id = None
            self._capture_3s_btn.set_label("Hẹn 3s lưu")
            return
        self._delayed_capture_left = 3
        self._capture_3s_btn.set_label("3s...")
        self._show_toast("Đưa chuột tới vị trí muốn lưu trong 3 giây...")
        self._delayed_capture_id = GLib.timeout_add(1000, self._tick_delayed_capture)

    def _tick_delayed_capture(self) -> bool:
        self._delayed_capture_left -= 1
        if self._delayed_capture_left > 0:
            self._capture_3s_btn.set_label(f"{self._delayed_capture_left}s...")
            return True
        self._delayed_capture_id = None
        self._capture_3s_btn.set_label("Hẹn 3s lưu")
        self._open_overlay("quick_capture")
        return False

    # ------------------------------------------------------------------
    # Engine Control & Hotkeys
    # ------------------------------------------------------------------
    def _debounce_hotkey(self, key: str, window_sec: float = 0.22) -> bool:
        now = time.monotonic()
        if now - self._last_hotkey_ts.get(key, 0.0) < window_sec:
            return False
        self._last_hotkey_ts[key] = now
        return True

    def _handle_hotkey_start_stop(self) -> bool:
        if self._debounce_hotkey("f6"):
            self._toggle_start_stop()
        return False

    def _handle_hotkey_capture(self) -> bool:
        if self._debounce_hotkey("f7"):
            self._open_overlay("quick_capture")
        return False

    def _handle_hotkey_pause(self) -> bool:
        if self._debounce_hotkey("f8") and self._engine.is_running():
            self._engine.toggle_pause()
            self._refresh_control_buttons()
        return False

    def _handle_failsafe_triggered(self) -> bool:
        if self._engine.is_running():
            self._engine.stop("Tự dừng (Fail-safe): phát hiện di chuyển chuột thật!")
            self._show_toast("Đã tự dừng vì phát hiện di chuột thật")
        return False

    def _on_window_key_pressed(
        self, _ctrl: Gtk.EventControllerKey, keyval: int, _keycode: int, _state: Gdk.ModifierType
    ) -> bool:
        if keyval == Gdk.KEY_F6:
            self._handle_hotkey_start_stop()
            return True
        if keyval == Gdk.KEY_F7:
            self._handle_hotkey_capture()
            return True
        if keyval == Gdk.KEY_F8:
            self._handle_hotkey_pause()
            return True
        return False

    def _on_start_stop_clicked(self, _btn: Gtk.Button) -> None:
        self._toggle_start_stop()

    def _toggle_start_stop(self) -> None:
        if self._engine.is_running():
            self._engine.stop("Người dùng dừng thủ công.")
            return

        self._read_config_from_ui()
        self._flush_save()

        if (
            self._config.movement.target_mode in (TargetMode.AROUND_SAVED, TargetMode.RANDOM_SAVED)
            and not self._config.saved_points
        ):
            self._show_toast("Chưa có vị trí đã lưu — sẽ di chuyển ngẫu nhiên toàn màn hình")
            self._append_log(
                "Lưu ý",
                "Danh sách vị trí đang trống; tạm dùng chế độ toàn màn hình ngẫu nhiên.",
                "warning",
            )

        self._engine.start(self._config)

    def _on_pause_clicked(self, _btn: Gtk.Button) -> None:
        if self._engine.is_running():
            self._engine.toggle_pause()
            self._refresh_control_buttons()

    def _on_test_move_clicked(self, _btn: Gtk.Button) -> None:
        self._read_config_from_ui()
        self._engine.run_single_move_test(self._config)

    def _on_test_click_clicked(self, _btn: Gtk.Button) -> None:
        self._read_config_from_ui()
        self._engine.run_single_click_test(self._config)

    # ------------------------------------------------------------------
    # Engine Thread -> GTK Main Thread Callbacks
    # ------------------------------------------------------------------
    def _on_engine_telemetry_bg(self, telemetry: EngineTelemetry) -> None:
        GLib.idle_add(self._apply_telemetry_ui, telemetry)

    def _on_engine_log_bg(self, ts: str, msg: str, level: str) -> None:
        GLib.idle_add(self._append_log, ts, msg, level)

    def _on_engine_running_bg(self, running: bool) -> None:
        GLib.idle_add(self._apply_running_state_ui, running)

    def _apply_running_state_ui(self, running: bool) -> bool:
        self._hotkey_monitor.set_failsafe_armed(
            running and self._config.failsafe_on_manual_move and not self._engine.backend.is_simulation
        )
        for widget in self._editable_widgets:
            widget.set_sensitive(not running)
        self._update_contextual_visibility()
        self._refresh_control_buttons()
        self._refresh_status_pill()
        self._refresh_points_list()
        return False

    def _update_active_point_highlight(self) -> None:
        idx = 0
        row = self._points_listbox.get_first_child()
        while row is not None:
            is_active = idx == self._telemetry.active_point_index and self._telemetry.running
            if is_active:
                row.add_css_class("active-point-row")
            else:
                row.remove_css_class("active-point-row")
            idx += 1
            row = row.get_next_sibling()

    def _apply_telemetry_ui(self, telemetry: EngineTelemetry) -> bool:
        prev_active = self._telemetry.active_point_index
        self._telemetry = telemetry

        self._kpi_countdown_lbl.set_text(format_countdown(telemetry.countdown_sec))
        self._kpi_elapsed_lbl.set_text(format_duration_hms(telemetry.elapsed_sec))
        self._kpi_cycles_lbl.set_text(f"{telemetry.cycles_completed} / {telemetry.clicks_performed}")
        self._phase_status_lbl.set_text(telemetry.status_text)

        if telemetry.countdown_total_sec > 0:
            frac = telemetry.progress_fraction()
        elif telemetry.phase in (EnginePhase.MOVING, EnginePhase.CLICKING, EnginePhase.RETURNING):
            frac = 1.0
        else:
            frac = 0.0

        if abs(frac - self._last_progress_frac) > 1e-4:
            self._last_progress_frac = frac
            self._progress_bar.set_fraction(frac)

        self._refresh_status_pill()
        self._update_canvas()
        if prev_active != telemetry.active_point_index:
            self._update_active_point_highlight()
        return False

    def _refresh_control_buttons(self) -> None:
        running = self._engine.is_running()
        paused = self._engine.is_paused()

        if running:
            self._start_stop_btn.set_label("■  Dừng ngay (F6)")
            self._start_stop_btn.remove_css_class("start-btn")
            self._start_stop_btn.add_css_class("stop-btn")
            self._pause_btn.set_sensitive(True)
            self._pause_btn.set_label("▶  Tiếp tục (F8)" if paused else "⏸  Tạm dừng (F8)")
        else:
            self._start_stop_btn.set_label("▶  Bắt đầu lặp (F6)")
            self._start_stop_btn.remove_css_class("stop-btn")
            self._start_stop_btn.add_css_class("start-btn")
            self._pause_btn.set_sensitive(False)
            self._pause_btn.set_label("⏸  Tạm dừng (F8)")

    def _refresh_status_pill(self) -> None:
        pill = self._status_pill
        for cls in ("running", "paused", "sim"):
            pill.remove_css_class(cls)

        if self._engine.is_running():
            if self._engine.is_paused():
                pill.set_text("● Tạm dừng")
                pill.add_css_class("paused")
            elif self._engine.backend.is_simulation:
                pill.set_text("● Đang mô phỏng")
                pill.add_css_class("sim")
            else:
                pill.set_text("● Đang chạy")
                pill.add_css_class("running")
        else:
            if self._engine.backend.is_simulation:
                pill.set_text("● Sẵn sàng (Mô phỏng)")
                pill.add_css_class("sim")
            else:
                pill.set_text("● Sẵn sàng")

    def _refresh_footer(self) -> None:
        self._footer_backend_lbl.set_text(
            f"Backend: {self._engine.backend.description} • {self._screen.width}×{self._screen.height}"
        )
        self._footer_hotkeys_lbl.set_text(self._hotkey_monitor.status_message)

    def _update_canvas(self) -> None:
        self._canvas.update_state(self._screen, self._config, self._telemetry)

    # ------------------------------------------------------------------
    # Activity Log & Toasts
    # ------------------------------------------------------------------
    def _append_log(self, ts: str, message: str, level: str = "info") -> bool:
        end_iter = self._log_buffer.get_end_iter()
        self._log_buffer.insert_with_tags_by_name(end_iter, f"[{ts}] ", "time")
        tag = level if level in ("info", "success", "warning", "error") else "info"
        end_iter = self._log_buffer.get_end_iter()
        self._log_buffer.insert_with_tags_by_name(end_iter, f"{message}\n", tag)

        # Keep log buffer bounded to last 200 lines
        line_count = self._log_buffer.get_line_count()
        if line_count > 200:
            start = self._log_buffer.get_start_iter()
            cutoff = self._log_buffer.get_iter_at_line(line_count - 200)
            if isinstance(cutoff, tuple):
                cutoff = cutoff[1]
            self._log_buffer.delete(start, cutoff)

        mark = self._log_buffer.create_mark(None, self._log_buffer.get_end_iter(), False)
        self._log_view.scroll_to_mark(mark, 0.0, False, 0.0, 1.0)
        return False

    def _on_clear_log(self, _btn: Gtk.Button) -> None:
        self._log_buffer.set_text("")

    def _show_toast(self, message: str) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(3)
        self._toast_overlay.add_toast(toast)

    # ------------------------------------------------------------------
    # Menu Actions (Preset Export/Import, Reset, Help)
    # ------------------------------------------------------------------
    def _on_export_preset(self, *_args) -> None:
        self._read_config_from_ui()
        dialog = Gtk.FileDialog()
        dialog.set_title("Lưu cấu hình Preset (JSON)")
        dialog.set_initial_name("auto-clicker-preset.json")
        dialog.save(self, None, self._on_export_preset_done)

    def _on_export_preset_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.save_finish(result)
            if gfile is not None and gfile.get_path():
                save_config(self._config, gfile.get_path())
                self._show_toast(f"Đã lưu preset: {gfile.get_basename()}")
        except Exception:
            pass

    def _on_import_preset(self, *_args) -> None:
        if self._engine.is_running():
            self._show_toast("Hãy dừng vòng lặp trước khi tải preset")
            return
        dialog = Gtk.FileDialog()
        dialog.set_title("Tải cấu hình Preset (JSON)")
        dialog.open(self, None, self._on_import_preset_done)

    def _on_import_preset_done(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
            if gfile is not None and gfile.get_path():
                self._config = load_config(gfile.get_path())
                self._sync_ui_from_config()
                self._refresh_points_list()
                self._rebuild_backend()
                self._update_canvas()
                self._flush_save()
                self._show_toast(f"Đã tải preset: {gfile.get_basename()}")
        except Exception:
            pass

    def _on_reset_defaults(self, *_args) -> None:
        if self._engine.is_running():
            self._show_toast("Hãy dừng vòng lặp trước khi đặt lại mặc định")
            return
        self._config = AppConfig()
        self._sync_ui_from_config()
        self._refresh_points_list()
        self._rebuild_backend()
        self._update_canvas()
        self._flush_save()
        self._show_toast("Đã đặt lại toàn bộ cấu hình về mặc định")

    def _on_show_help(self, *_args) -> None:
        dialog = Adw.AlertDialog(
            heading="Phím tắt & Hướng dẫn nhanh",
            body=(
                "• F6: Bắt đầu hoặc Dừng vòng lặp liên tục (hoạt động cả khi chuyển sang cửa sổ khác)\n"
                "• F7: Lưu nhanh vị trí chuột hiện tại\n"
                "• F8: Tạm dừng hoặc Tiếp tục vòng lặp\n\n"
                "Mẹo sử dụng:\n"
                "1. Nhấn 'Chọn màn hình' (giữ Shift+Click để lưu nhiều điểm) hoặc nhấn F7.\n"
                "2. Bật công tắc 'Mô phỏng' ở góc trên phải để xem trước quỹ đạo Bezier và vòng lặp "
                "mà không gây click thật.\n"
                "3. Tắt 'Mô phỏng' và nhấn 'Bắt đầu lặp (F6)' để chạy liên tục."
            ),
        )
        dialog.add_response("ok", "Đã hiểu")
        dialog.set_default_response("ok")
        dialog.present(self)

    # ------------------------------------------------------------------
    # Clean Shutdown
    # ------------------------------------------------------------------
    def _on_close_request(self, _win: Gtk.Window) -> bool:
        if self._delayed_capture_id is not None:
            GLib.source_remove(self._delayed_capture_id)
            self._delayed_capture_id = None
        if self._save_timer_id is not None:
            GLib.source_remove(self._save_timer_id)
            self._save_timer_id = None
        self._picker.close()

        self._read_config_from_ui()
        self._flush_save()
        self._engine.stop()
        self._hotkey_monitor.stop()
        self._engine.backend.close()
        return False


class AutoClickerApp(Adw.Application):
    """Libadwaita application entry point."""

    def __init__(self) -> None:
        super().__init__(
            application_id="io.github.autoclicker.App",
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._window: AutoClickerWindow | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        style_mgr = Adw.StyleManager.get_default()
        style_mgr.set_color_scheme(Adw.ColorScheme.PREFER_DARK)

        provider = Gtk.CssProvider()
        provider.load_from_string(APP_CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display,
                provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

    def do_activate(self) -> None:
        if self._window is None:
            self._window = AutoClickerWindow(self)
        self._window.present()
