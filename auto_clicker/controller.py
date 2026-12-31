"""Thread-safe, UI-agnostic application controller for Auto-Clicker.

Locking: ``_lock`` guards all controller state and event publishing. It may be
held while calling into the engine for short operations, but never while waiting
for another thread (``engine.stop``, ``picker.close``, ``hotkeys.stop``), because
those threads call back into the controller.
"""

from __future__ import annotations

import json
import math
import queue
import random
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from .engine import AutoClickerEngine
from .hotkeys import GlobalInputMonitor
from .input_backend import (
    available_backends_for_platform,
    create_backend,
    detect_screen_geometry_fallback,
)
from .models import (
    AppConfig,
    BackendPreference,
    ClickType,
    EngineTelemetry,
    LoopMode,
    SavedPoint,
    ScreenGeometry,
    TargetMode,
    TargetRegion,
)
from .picker import PICKER_MODES, ScreenPicker, create_screen_picker
from .storage import default_config_path, load_config, save_config

SAVE_DEBOUNCE_SEC = 0.4
HOTKEY_DEBOUNCE_SEC = 0.22
TEST_CLICK_COOLDOWN_SEC = 0.6
LOG_CAPACITY = 200
QUEUE_CAPACITY = 256
MAX_LABEL_LENGTH = 60

BUSY_MESSAGE = "Hãy dừng vòng lặp trước khi thay đổi."

PRESETS: dict[str, dict[str, Any]] = {
    "natural": {
        "name": "Tự nhiên",
        "description": "Di chuột cong, nhịp nghỉ ngẫu nhiên như người thật",
        "config": {
            "movement": {
                "target_mode": "around_saved",
                "random_radius": 30,
                "natural_curve": True,
                "human_jitter": True,
                "duration_min": 0.30,
                "duration_max": 0.65,
            },
            "click": {
                "enabled": True,
                "click_type": "single",
                "clicks_per_cycle": 1,
                # Restores the default hold time after the "fast" preset shortened it.
                "hold_min_ms": 45,
                "hold_max_ms": 95,
            },
            "timer": {"interval_sec": 2.0, "interval_jitter_sec": 0.5, "start_delay_sec": 3},
        },
    },
    "fast": {
        "name": "Click nhanh",
        "description": "Khoảng 2 click mỗi giây tại điểm đã lưu",
        "config": {
            "movement": {
                "target_mode": "around_saved",
                "random_radius": 8,
                "natural_curve": True,
                "human_jitter": False,
                "duration_min": 0.08,
                "duration_max": 0.16,
            },
            "click": {
                "enabled": True,
                "click_type": "single",
                "clicks_per_cycle": 1,
                "hold_min_ms": 30,
                "hold_max_ms": 55,
            },
            "timer": {"interval_sec": 0.25, "interval_jitter_sec": 0.05, "start_delay_sec": 3},
        },
    },
    "keep_awake": {
        "name": "Giữ máy hoạt động",
        "description": "Thỉnh thoảng di chuột để máy không ngủ, không click",
        "config": {
            "movement": {
                "target_mode": "full_screen",
                "screen_margin": 80,
                "natural_curve": True,
                "human_jitter": True,
                "duration_min": 0.65,
                "duration_max": 1.20,
            },
            "click": {"enabled": False},
            "timer": {
                "loop_mode": "infinite",
                "interval_sec": 25.0,
                "interval_jitter_sec": 5.0,
                "start_delay_sec": 2,
            },
        },
    },
}

_ENUM_FIELDS: dict[str, type] = {
    "target_mode": TargetMode,
    "click_type": ClickType,
    "loop_mode": LoopMode,
    "backend": BackendPreference,
}

# Sane upper bounds so a typo cannot create an effectively endless wait.
_UPPER_BOUNDS: dict[str, float] = {
    "random_radius": 2000,
    "screen_margin": 1000,
    "duration_min": 30,
    "duration_max": 30,
    "clicks_per_cycle": 100,
    "hold_min_ms": 10_000,
    "hold_max_ms": 10_000,
    "inter_click_delay_ms": 10_000,
    "max_cycles": 1_000_000,
    "max_duration_sec": 7 * 24 * 3600,
    "interval_sec": 24 * 3600,
    "interval_jitter_sec": 3600,
    "start_delay_sec": 3600,
}

_RANGE_PAIRS = (
    ("movement", "duration_min", "duration_max"),
    ("click", "hold_min_ms", "hold_max_ms"),
)


class EventQueue(queue.Queue):
    """Bounded subscriber queue. ``lossy`` is set when a non-telemetry event was dropped."""

    def __init__(self, maxsize: int = QUEUE_CAPACITY) -> None:
        super().__init__(maxsize)
        self.lossy = False

    def push(self, event: dict[str, Any] | None) -> None:
        while True:
            try:
                self.put_nowait(event)
                return
            except queue.Full:
                try:
                    dropped = self.get_nowait()
                    if dropped is not None and dropped["type"] != "telemetry":
                        self.lossy = True
                except queue.Empty:
                    pass


def _merge_config(base: dict[str, Any], patch: Any, path: str = "") -> dict[str, Any]:
    """Merge ``patch`` onto a serialized config, validating types. Raises ValueError.

    Unknown keys and ``saved_points`` are ignored; points have their own API.
    """
    if not isinstance(patch, dict):
        raise ValueError(f"Cấu hình không hợp lệ: {path or 'dữ liệu gốc'}")
    merged = dict(base)
    for key, value in patch.items():
        if key not in base or key == "saved_points":
            continue
        current = base[key]
        where = f"{path}{key}"
        if isinstance(current, dict):
            merged[key] = _merge_config(current, value, f"{where}.")
        elif isinstance(current, bool):
            if not isinstance(value, bool):
                raise ValueError(f"Giá trị không hợp lệ: {where}")
            merged[key] = value
        elif key in _ENUM_FIELDS:
            try:
                merged[key] = _ENUM_FIELDS[key](value).value
            except ValueError:
                raise ValueError(f"Giá trị không hợp lệ: {where}") from None
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"Giá trị không hợp lệ: {where}")
            if not math.isfinite(value):
                raise ValueError(f"Giá trị không hợp lệ: {where}")
            merged[key] = min(value, _UPPER_BOUNDS.get(key, 1_000_000))

    # Editing one end of a min/max pair past the other drags the other along.
    for section, low, high in _RANGE_PAIRS:
        if path == f"{section}." and merged[low] > merged[high]:
            if low in patch and high not in patch:
                merged[high] = merged[low]
            elif high in patch and low not in patch:
                merged[low] = merged[high]
            else:
                merged[low], merged[high] = merged[high], merged[low]
    return merged


def _matches(config: dict[str, Any], expected: dict[str, Any]) -> bool:
    return all(
        _matches(config[key], value) if isinstance(value, dict) else config[key] == value
        for key, value in expected.items()
    )


def _round_pos(pos: tuple[float, float] | None) -> list[float] | None:
    return None if pos is None else [round(pos[0], 1), round(pos[1], 1)]


def telemetry_to_dict(tel: EngineTelemetry) -> dict[str, Any]:
    return {
        "phase": tel.phase.value,
        "running": tel.running,
        "paused": tel.paused,
        "cycles_completed": tel.cycles_completed,
        "clicks_performed": tel.clicks_performed,
        "elapsed_sec": round(tel.elapsed_sec, 2),
        "countdown_sec": round(tel.countdown_sec, 2),
        "countdown_total_sec": round(tel.countdown_total_sec, 2),
        "progress": round(tel.progress_fraction(), 4),
        "active_point_index": tel.active_point_index,
        "current_pos": _round_pos(tel.current_pos),
        "last_target": _round_pos(tel.last_target),
        "active_path": [_round_pos(pos) for pos in tel.active_path],
        "last_click_pos": _round_pos(tel.last_click_pos),
        "last_click_seq": tel.last_click_seq,
        "status_text": tel.status_text,
    }


class AutoClickerController:
    """Owns configuration, engine, backend, hotkeys and picker for any front end.

    Mutating methods return the full state plus ``ok``; on failure they also carry
    ``error`` (message) and ``error_kind`` (``busy``, ``not_found`` or ``invalid``).
    """

    def __init__(
        self,
        screen: ScreenGeometry | None = None,
        config_path: Path | str | None = None,
        enable_global_hotkeys: bool = True,
        picker: ScreenPicker | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._closed = False
        self._seq = 0
        self._subscribers: list[EventQueue] = []
        self._logs: deque[dict[str, Any]] = deque(maxlen=LOG_CAPACITY)
        self._log_id = 0
        self._save_timer: threading.Timer | None = None
        self._last_hotkey_ts: dict[str, float] = {}
        self._capture_left = 0
        self._capture_cancel: threading.Event | None = None
        self._test_click_active = False
        self._test_click_blocked_until = 0.0

        self._config_path = Path(config_path) if config_path else default_config_path()
        self._ui_prefs_path = self._config_path.with_name("ui.json")
        self._theme = self._load_theme()
        try:
            self._config = load_config(self._config_path)
        except (TypeError, AttributeError, OverflowError):
            self._config = AppConfig()  # valid JSON, but with the wrong shapes inside

        self._screen = screen or detect_screen_geometry_fallback()
        backend, self._backend_warning = create_backend(
            self._config.backend,
            self._screen,
            simulation_override=self._config.simulation_mode,
        )
        self._engine = AutoClickerEngine(
            backend,
            on_telemetry=self._on_engine_telemetry,
            on_log=self._on_engine_log,
            on_running_changed=self._on_engine_running,
            rng=rng,
        )
        self._picker = picker or create_screen_picker()

        self._log("Sẵn sàng. Chọn vị trí rồi nhấn Bắt đầu hoặc F6.")
        if self._backend_warning:
            self._log(self._backend_warning, "warning")

        self._hotkeys: GlobalInputMonitor | None = None
        if enable_global_hotkeys:
            self._hotkeys = GlobalInputMonitor(
                on_toggle_start_stop=self._hotkey_start_stop,
                on_capture_position=self._hotkey_capture,
                on_toggle_pause=self._hotkey_pause,
                on_manual_mouse_move=self._on_failsafe,
                expected_pos_provider=lambda: self._engine.backend.last_position(),
            )
            self._hotkeys.start()

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    def subscribe(self) -> EventQueue:
        q = EventQueue()
        with self._lock:
            self._subscribers.append(q)
        return q

    def has_subscribers(self) -> bool:
        """Whether any UI is currently connected."""
        with self._lock:
            return bool(self._subscribers)

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subscribers = [sub for sub in self._subscribers if sub is not q]

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _publish(self, kind: str, data: dict[str, Any]) -> None:
        with self._lock:
            event = {"type": kind, "data": data}
            for q in self._subscribers:
                q.push(event)

    def _publish_state(self) -> None:
        with self._lock:
            if self._subscribers:
                self._publish("state", self.get_state())

    def _toast(self, message: str, level: str = "info") -> None:
        self._publish("toast", {"message": message, "level": level})

    def _log(self, message: str, level: str = "info", ts: str | None = None) -> None:
        with self._lock:
            self._log_id += 1
            entry = {
                "id": self._log_id,
                "time": ts or datetime.now().strftime("%H:%M:%S"),
                "message": message,
                "level": level,
            }
            self._logs.append(entry)
            self._publish("log", {**entry, "seq": self._next_seq()})

    # ------------------------------------------------------------------
    # State & results
    # ------------------------------------------------------------------
    @property
    def theme(self) -> str | None:
        return self._theme

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            config = self._config.to_dict()
            telemetry = telemetry_to_dict(self._engine.telemetry_snapshot())
            backend = self._engine.backend
            hotkeys = self._hotkeys
            return {
                "seq": self._next_seq(),
                "config": config,
                "telemetry": telemetry,
                "screen": {
                    "x": self._screen.x,
                    "y": self._screen.y,
                    "width": self._screen.width,
                    "height": self._screen.height,
                    "scale": self._screen.scale,
                },
                "backend": {
                    "name": backend.name,
                    "description": backend.description,
                    "is_simulation": backend.is_simulation,
                    "warning": self._backend_warning,
                },
                "available_backends": available_backends_for_platform(),
                "hotkeys": {
                    "available": hotkeys is not None and hotkeys.available,
                    "status_message": (
                        hotkeys.status_message
                        if hotkeys is not None
                        else "Phím tắt trong cửa sổ: F6 • F7 • F8"
                    ),
                },
                "running": telemetry["running"],
                "paused": telemetry["paused"],
                "picker_active": self._picker.is_active,
                "delayed_capture_left": self._capture_left,
                "logs": list(self._logs),
                "presets": [
                    {
                        "id": preset_id,
                        "name": preset["name"],
                        "description": preset["description"],
                        "active": _matches(config, preset["config"]),
                    }
                    for preset_id, preset in PRESETS.items()
                ],
            }

    def _ok(self) -> dict[str, Any]:
        return {"ok": True, **self.get_state()}

    def _fail(self, message: str, kind: str = "invalid", toast: bool = True) -> dict[str, Any]:
        if toast:
            self._toast(message, "warning" if kind == "busy" else "error")
        return {"ok": False, "error": message, "error_kind": kind, **self.get_state()}

    def _settle(self) -> None:
        """Let a worker that already reported "stopped" finish exiting.

        Must be called without ``_lock``: the worker's last callbacks need it.
        """
        deadline = time.monotonic() + 0.5
        while (
            self._engine.is_running()
            and not self._engine.telemetry_snapshot().running
            and time.monotonic() < deadline
        ):
            time.sleep(0.005)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _cancel_save_timer(self) -> None:
        if self._save_timer is not None:
            self._save_timer.cancel()
            self._save_timer = None

    def _schedule_save(self) -> None:
        with self._lock:
            self._cancel_save_timer()
            if self._closed:
                return
            self._save_timer = threading.Timer(SAVE_DEBOUNCE_SEC, self._flush_save)
            self._save_timer.daemon = True
            self._save_timer.start()

    def _flush_save(self) -> None:
        with self._lock:
            self._cancel_save_timer()
            try:
                save_config(self._config, self._config_path)
            except OSError as exc:
                self._log(f"Không lưu được cấu hình: {exc}", "error")

    def _load_theme(self) -> str | None:
        try:
            theme = json.loads(self._ui_prefs_path.read_text(encoding="utf-8")).get("theme")
        except (OSError, ValueError, AttributeError):
            return None
        return theme if theme in ("dark", "light") else None

    def set_theme(self, theme: str) -> bool:
        """Remember the UI theme.

        Browser localStorage is per-origin and the port changes on every launch, so
        it cannot carry the choice across restarts on its own.
        """
        if theme not in ("dark", "light"):
            return False
        with self._lock:
            self._theme = theme
            try:
                self._ui_prefs_path.parent.mkdir(parents=True, exist_ok=True)
                self._ui_prefs_path.write_text(json.dumps({"theme": theme}), encoding="utf-8")
            except OSError:
                pass  # cosmetic preference; the running UI already switched
        return True

    # ------------------------------------------------------------------
    # Configuration
    # ------------------------------------------------------------------
    def _replace_config(self, new: AppConfig) -> None:
        """Swap in a validated config (engine idle, lock held)."""
        old = self._config
        self._config = new
        if (old.backend, old.simulation_mode) != (new.backend, new.simulation_mode):
            self._rebuild_backend()

    def _rebuild_backend(self) -> None:
        old = self._engine.backend
        position = old.last_position()
        old.close()
        backend, warning = create_backend(
            self._config.backend,
            self._screen,
            simulation_override=self._config.simulation_mode,
        )
        backend.set_known_position(*position)
        self._backend_warning = warning
        self._engine.set_backend(backend)
        if warning:
            self._toast(warning, "warning")
            self._log(warning, "warning")
        else:
            self._log(f"Điều khiển chuột: {backend.description}")

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if self._engine.is_running():
                return self._fail(BUSY_MESSAGE, "busy")
            try:
                merged = _merge_config(self._config.to_dict(), patch)
            except ValueError as exc:
                return self._fail(str(exc))
            self._replace_config(AppConfig.from_dict(merged))
            self._schedule_save()
            self._publish_state()
            return self._ok()

    def apply_preset(self, preset_id: str) -> dict[str, Any]:
        preset = PRESETS.get(preset_id) if isinstance(preset_id, str) else None
        if preset is None:
            return self._fail("Không tìm thấy mẫu cài đặt này.", "not_found")
        self._settle()
        with self._lock:
            result = self.update_config(preset["config"])
            if result["ok"]:
                self._flush_save()
                self._toast(f"Đã áp dụng mẫu “{preset['name']}”", "success")
                self._log(f"Áp dụng mẫu: {preset['name']}", "success")
                result = self._ok()
            return result

    def _load_whole_config(self, new: AppConfig, message: str) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if self._engine.is_running():
                return self._fail(BUSY_MESSAGE, "busy")
            self._replace_config(new)
            self._flush_save()
            self._toast(message, "success")
            self._log(message, "success")
            self._publish_state()
            return self._ok()

    def reset_defaults(self) -> dict[str, Any]:
        return self._load_whole_config(AppConfig(), "Đã đặt lại cấu hình mặc định")

    def export_config_json(self) -> str:
        with self._lock:
            return json.dumps(self._config.to_dict(), indent=2, ensure_ascii=False)

    def import_config_json(self, raw_json: str) -> dict[str, Any]:
        defaults = AppConfig().to_dict()
        try:
            data = json.loads(raw_json)
            if not isinstance(data, dict) or not defaults.keys() & data.keys():
                raise ValueError("not an Auto-Clicker preset")
            merged = _merge_config(defaults, data)
            points = data.get("saved_points", [])
            if not isinstance(points, list) or not all(isinstance(pt, dict) for pt in points):
                raise ValueError("saved_points")
            merged["saved_points"] = points
            config = AppConfig.from_dict(merged)
        except (ValueError, TypeError, OverflowError, RecursionError):
            return self._fail("File này không phải cấu hình Auto-Clicker hợp lệ.")
        return self._load_whole_config(config, "Đã nhập cấu hình")

    # ------------------------------------------------------------------
    # Saved points
    # ------------------------------------------------------------------
    def _clamp(self, x: float, y: float) -> tuple[int, int]:
        cx, cy = self._screen.clamp(x, y)
        return int(round(cx)), int(round(cy))

    def _points_changed(self) -> dict[str, Any]:
        self._schedule_save()
        self._publish_state()
        return self._ok()

    def _check_point_edit(self, index: int | None = None) -> dict[str, Any] | None:
        if self._engine.is_running():
            return self._fail(BUSY_MESSAGE, "busy")
        if index is not None and not 0 <= index < len(self._config.saved_points):
            return self._fail("Vị trí này không còn tồn tại.", "not_found")
        return None

    def add_point(
        self, x: float, y: float, label: str | None = None, source: str = ""
    ) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if (failure := self._check_point_edit()) is not None:
                return failure
            ix, iy = self._clamp(x, y)
            points = self._config.saved_points
            name = (label or "").strip()[:MAX_LABEL_LENGTH] or f"Điểm #{len(points) + 1}"
            points.append(SavedPoint(x=ix, y=iy, label=name))
            suffix = f" ({source})" if source else ""
            self._toast(f"Đã lưu vị trí ({ix}, {iy})", "success")
            self._log(f"Lưu {name}: ({ix}, {iy}){suffix}", "success")
            return self._points_changed()

    def update_point(
        self,
        index: int,
        x: float | None = None,
        y: float | None = None,
        label: str | None = None,
    ) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if (failure := self._check_point_edit(index)) is not None:
                return failure
            point = self._config.saved_points[index]
            point.x, point.y = self._clamp(
                point.x if x is None else x, point.y if y is None else y
            )
            if label is not None:
                point.label = label.strip()[:MAX_LABEL_LENGTH] or f"Điểm #{index + 1}"
            return self._points_changed()

    def delete_point(self, index: int) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if (failure := self._check_point_edit(index)) is not None:
                return failure
            removed = self._config.saved_points.pop(index)
            self._log(f"Đã xóa {removed.label or 'vị trí'} ({removed.x}, {removed.y})")
            return self._points_changed()

    def reorder_point(self, index: int, delta: int) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if (failure := self._check_point_edit(index)) is not None:
                return failure
            points = self._config.saved_points
            target = max(0, min(len(points) - 1, index + delta))
            points.insert(target, points.pop(index))
            return self._points_changed()

    def clear_points(self) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if (failure := self._check_point_edit()) is not None:
                return failure
            if self._config.saved_points:
                self._config.saved_points.clear()
                self._toast("Đã xóa hết vị trí đã lưu")
                self._log("Đã xóa hết vị trí đã lưu")
            return self._points_changed()

    def jump_to_point(self, index: int) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if (failure := self._check_point_edit(index)) is not None:
                return failure
            point = self._config.saved_points[index]
            self._engine.backend.sync_position()
            self._engine.run_jump_to_point(
                point.x, point.y, natural=self._config.movement.natural_curve
            )
            return self._ok()

    # ------------------------------------------------------------------
    # Screen picker & delayed capture
    # ------------------------------------------------------------------
    def open_picker(self, mode: str) -> dict[str, Any]:
        if mode not in PICKER_MODES:
            return self._fail("Chế độ chọn vị trí không hợp lệ.")
        self._settle()
        with self._lock:
            if self._closed:
                return self._fail("Ứng dụng đang đóng.", "busy", toast=False)
            if self._engine.is_running():
                return self._fail("Hãy dừng vòng lặp trước khi chọn vị trí mới.", "busy")
            if self._picker.is_active:
                return self._fail("Đang mở lớp chọn vị trí.", "busy", toast=False)
            self._cancel_delayed_capture()
            # A monitor may have been plugged in or rescaled since the app started. Old
            # bounds would clamp a point on it to somewhere else.
            screen = self._picker.current_screen()
            if screen is not None and screen != self._screen:
                self._screen = screen
                self._engine.backend.update_screen(screen)
            source = "F7" if mode == "quick_capture" else "màn hình"
            opened = self._picker.open(
                mode,
                self._screen,
                list(self._config.saved_points),
                on_point=lambda x, y: self._on_point_picked(x, y, source),
                on_region=self._on_region_picked,
                on_closed=self._on_picker_closed,
            )
            if not opened:
                return self._fail("Không mở được lớp chọn vị trí trên màn hình.")
            self._publish_state()
            return self._ok()

    def _on_point_picked(self, x: int, y: int, source: str) -> None:
        self._settle()
        with self._lock:
            if self._closed or not self.add_point(x, y, source=source)["ok"]:
                return
            # The real cursor is here now, so the next trajectory should start here too.
            self._engine.backend.set_known_position(x, y)
            self._engine.set_backend(self._engine.backend)

    def _on_region_picked(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self._settle()
        with self._lock:
            if self._closed or self._engine.is_running():
                return
            self._config.movement.region = TargetRegion(x1=x1, y1=y1, x2=x2, y2=y2)
            self._config.movement.target_mode = TargetMode.CUSTOM_REGION
            self._schedule_save()
            self._toast(f"Đã chọn vùng {abs(x2 - x1)} × {abs(y2 - y1)} px", "success")
            self._log(f"Vùng ngẫu nhiên mới: ({x1}, {y1}) đến ({x2}, {y2})", "success")
            self._publish_state()

    def _on_picker_closed(self, error: str | None) -> None:
        if error:
            self._toast(error, "error")
            self._log(error, "error")
        self._publish_state()

    def _set_capture_left(self, left: int) -> None:
        self._capture_left = left
        self._publish("capture_countdown", {"left": left, "active": left > 0})

    def _cancel_delayed_capture(self) -> bool:
        with self._lock:
            if self._capture_cancel is None:
                return False
            self._capture_cancel.set()
            self._capture_cancel = None
            self._set_capture_left(0)
            return True

    def toggle_delayed_capture(self, seconds: int = 3) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if self._cancel_delayed_capture():
                self._toast("Đã hủy hẹn giờ lưu vị trí")
                return self._ok()
            if self._closed or self._engine.is_running() or self._picker.is_active:
                return self._fail("Hãy dừng vòng lặp trước khi chọn vị trí mới.", "busy")
            seconds = max(1, min(60, int(seconds)))
            cancel = threading.Event()
            self._capture_cancel = cancel
            self._set_capture_left(seconds)
            self._toast(f"Đưa chuột tới vị trí muốn lưu trong {seconds} giây")
            threading.Thread(
                target=self._run_delayed_capture,
                args=(cancel, seconds),
                name="DelayedCapture",
                daemon=True,
            ).start()
            return self._ok()

    def _run_delayed_capture(self, cancel: threading.Event, seconds: int) -> None:
        for left in range(seconds - 1, -1, -1):
            if cancel.wait(1.0):
                return
            with self._lock:
                if cancel.is_set():
                    return
                if left == 0:
                    self._capture_cancel = None
                self._set_capture_left(left)
        self.open_picker("quick_capture")

    # ------------------------------------------------------------------
    # Engine controls
    # ------------------------------------------------------------------
    def _dismiss_capture(self) -> None:
        """Clear the overlay and countdown so clicks never land on our own picker."""
        self._cancel_delayed_capture()
        self._picker.close()

    def start(self) -> dict[str, Any]:
        self._settle()
        self._dismiss_capture()
        with self._lock:
            if self._closed:
                return self._fail("Ứng dụng đang đóng.", "busy", toast=False)
            if self._engine.is_running():
                return self._fail("Vòng lặp đang chạy.", "busy", toast=False)
            needs_points = self._config.movement.target_mode in (
                TargetMode.AROUND_SAVED,
                TargetMode.RANDOM_SAVED,
            )
            if needs_points and not self._config.saved_points:
                # The engine would fall back to random full-screen targets, i.e. real
                # clicks in arbitrary places the user never asked for.
                return self._fail("Chưa có vị trí nào. Hãy chọn vị trí cần click trước.")
            self._flush_save()
            # Paths start where the user left the mouse, and the fail-safe measures
            # against that spot instead of a stale one.
            self._engine.backend.sync_position()
            self._engine.start(self._config)
            return self._ok()

    def stop(self, reason: str | None = None) -> dict[str, Any]:
        if self._engine.is_running():
            self._engine.stop(reason or "Đã dừng theo yêu cầu.")
        return self._ok()

    def toggle_start_stop(self) -> dict[str, Any]:
        self._settle()
        return self.stop() if self._engine.is_running() else self.start()

    def toggle_pause(self) -> dict[str, Any]:
        with self._lock:
            if self._engine.telemetry_snapshot().running:
                self._engine.toggle_pause()
                self._publish_state()
            return self._ok()

    def test_move(self) -> dict[str, Any]:
        self._settle()
        with self._lock:
            if self._engine.is_running():
                return self._fail(BUSY_MESSAGE, "busy")
            self._engine.backend.sync_position()
            if not self._engine.run_single_move_test(self._config):
                return self._fail(BUSY_MESSAGE, "busy")
            return self._ok()

    def test_click(self) -> dict[str, Any]:
        self._settle()
        with self._lock:
            # A real test click lands on whatever is under the cursor, which is usually
            # the test button itself. Ignore that echo or it would retrigger forever.
            if time.monotonic() < self._test_click_blocked_until:
                return self._fail("Vừa thử click xong.", "busy", toast=False)
            if self._engine.is_running():
                return self._fail(BUSY_MESSAGE, "busy", toast=False)
            self._engine.backend.sync_position()
            self._test_click_active = True
            if not self._engine.run_single_click_test(self._config):
                return self._fail(BUSY_MESSAGE, "busy", toast=False)
            return self._ok()

    # ------------------------------------------------------------------
    # Engine & hotkey callbacks (background threads)
    # ------------------------------------------------------------------
    def _on_engine_telemetry(self, _snapshot: EngineTelemetry) -> None:
        # Re-read under the lock: snapshots from two threads could arrive out of order.
        with self._lock:
            if self._subscribers:
                data = telemetry_to_dict(self._engine.telemetry_snapshot())
                self._publish("telemetry", {**data, "seq": self._next_seq()})

    def _on_engine_log(self, ts: str, message: str, level: str) -> None:
        self._log(message, level, ts)

    def _on_engine_running(self, _running: bool) -> None:
        # Very short tasks can report "stopped" before "started"; trust the telemetry.
        with self._lock:
            backend = self._engine.backend
            running = self._engine.telemetry_snapshot().running
            if not running and self._test_click_active:
                self._test_click_active = False
                if not backend.is_simulation:
                    self._test_click_blocked_until = time.monotonic() + TEST_CLICK_COOLDOWN_SEC
            if self._hotkeys is not None:
                self._hotkeys.set_failsafe_armed(
                    running
                    and self._config.failsafe_on_manual_move
                    and not backend.is_simulation
                )
            self._publish_state()

    def _on_failsafe(self) -> None:
        if self._engine.is_running():
            self._engine.stop("Tự dừng vì phát hiện bạn chạm chuột thật.")
            self._toast("Đã tự dừng vì bạn chạm chuột thật", "warning")

    def _debounced(self, key: str) -> bool:
        with self._lock:
            now = time.monotonic()
            if now - self._last_hotkey_ts.get(key, -math.inf) < HOTKEY_DEBOUNCE_SEC:
                return False
            self._last_hotkey_ts[key] = now
            return True

    def _hotkey_start_stop(self) -> None:
        if self._debounced("f6"):
            self.toggle_start_stop()

    def _hotkey_capture(self) -> None:
        if self._debounced("f7"):
            self.open_picker("quick_capture")

    def _hotkey_pause(self) -> None:
        if self._debounced("f8"):
            self.toggle_pause()

    # ------------------------------------------------------------------
    # Logs & lifecycle
    # ------------------------------------------------------------------
    def clear_logs(self) -> dict[str, Any]:
        with self._lock:
            self._logs.clear()
            self._publish_state()
            return self._ok()

    def shutdown(self) -> None:
        """Stop everything and persist the config. Safe to call more than once."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._dismiss_capture()
        self._engine.stop()
        if self._hotkeys is not None:
            self._hotkeys.stop()
        self._flush_save()
        self._engine.backend.close()
