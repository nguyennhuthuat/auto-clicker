"""Continuous loop, timer, and natural action execution engine."""

from __future__ import annotations

import copy
import random
import threading
import time
from collections.abc import Callable
from datetime import datetime

from .input_backend import MouseBackend
from .models import (
    AppConfig,
    ClickType,
    EnginePhase,
    EngineTelemetry,
    LoopMode,
    ScreenGeometry,
)
from .motion import generate_natural_trajectory, pick_target_point

TelemetryCallback = Callable[[EngineTelemetry], None]
LogCallback = Callable[[str, str, str], None]  # (hh:mm:ss, message, level)


def format_duration_hms(seconds: float) -> str:
    """Format elapsed seconds as HH:MM:SS."""
    total = max(0, int(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def format_countdown(seconds: float) -> str:
    """Format remaining timer seconds as MM:SS.d."""
    val = max(0.0, float(seconds))
    mins = int(val // 60)
    secs = val - mins * 60
    return f"{mins:02d}:{secs:04.1f}"


class AutoClickerEngine:
    """Thread-safe automation engine driving continuous move + click + timer loops."""

    def __init__(
        self,
        backend: MouseBackend,
        on_telemetry: TelemetryCallback | None = None,
        on_log: LogCallback | None = None,
        on_running_changed: Callable[[bool], None] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._backend = backend
        self._on_telemetry = on_telemetry
        self._on_log = on_log
        self._on_running_changed = on_running_changed
        self._rng = rng or random.Random()

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._telemetry = EngineTelemetry(current_pos=backend.last_position())
        self._active_elapsed_accum: float = 0.0
        self._run_segment_start: float = 0.0

    @property
    def backend(self) -> MouseBackend:
        return self._backend

    def set_backend(self, backend: MouseBackend) -> None:
        """Swap active backend when idle."""
        with self._lock:
            if self._is_running_unlocked():
                raise RuntimeError("Không thể đổi backend khi đang chạy.")
            self._backend = backend
            self._telemetry.current_pos = backend.last_position()
        self._emit_telemetry()

    def is_running(self) -> bool:
        with self._lock:
            return self._is_running_unlocked()

    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def telemetry_snapshot(self) -> EngineTelemetry:
        with self._lock:
            return self._telemetry.copy()

    def _is_running_unlocked(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _emit_log(self, message: str, level: str = "info") -> None:
        if self._on_log is not None:
            ts = datetime.now().strftime("%H:%M:%S")
            try:
                self._on_log(ts, message, level)
            except Exception:
                pass

    def _emit_telemetry(self) -> None:
        if self._on_telemetry is not None:
            snap = self.telemetry_snapshot()
            try:
                self._on_telemetry(snap)
            except Exception:
                pass

    def _current_active_elapsed(self) -> float:
        if self._pause_event.is_set() or self._run_segment_start <= 0.0:
            return self._active_elapsed_accum
        return self._active_elapsed_accum + max(0.0, time.monotonic() - self._run_segment_start)

    def start(self, config: AppConfig) -> bool:
        """Start the continuous automation loop with a snapshot of `config`."""
        with self._lock:
            if self._is_running_unlocked():
                return False
            cfg = copy.deepcopy(config)
            self._stop_event.clear()
            self._pause_event.clear()
            self._active_elapsed_accum = 0.0
            self._run_segment_start = 0.0
            self._telemetry = EngineTelemetry(
                phase=EnginePhase.START_DELAY if cfg.timer.start_delay_sec > 0 else EnginePhase.MOVING,
                running=True,
                paused=False,
                current_pos=self._backend.last_position(),
                status_text="Đang khởi động...",
            )
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(cfg,),
                name="AutoClickerEngine",
                daemon=True,
            )
            self._thread.start()

        self._notify_running(True)
        self._emit_telemetry()
        return True

    def stop(self, reason: str | None = None) -> None:
        """Request immediate stop and wait briefly for worker exit."""
        self._stop_event.set()
        self._pause_event.clear()
        thread = None
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if reason:
            self._emit_log(reason, "warning")

    def toggle_pause(self) -> bool:
        """Toggle pause/resume while running. Returns new paused state."""
        if not self.is_running():
            return False
        if self._pause_event.is_set():
            # Resuming
            self._run_segment_start = time.monotonic()
            self._pause_event.clear()
            with self._lock:
                self._telemetry.paused = False
                self._telemetry.status_text = "Đang tiếp tục..."
            self._emit_log("Đã tiếp tục vòng lặp.", "info")
            self._emit_telemetry()
            return False

        # Pausing
        if self._run_segment_start > 0.0:
            self._active_elapsed_accum += max(0.0, time.monotonic() - self._run_segment_start)
            self._run_segment_start = 0.0
        self._pause_event.set()
        with self._lock:
            self._telemetry.paused = True
            self._telemetry.phase = EnginePhase.PAUSED
            self._telemetry.elapsed_sec = self._active_elapsed_accum
            self._telemetry.status_text = "Đang tạm dừng (nhấn F8 để tiếp tục)"
        self._emit_log("Đã tạm dừng vòng lặp.", "warning")
        self._emit_telemetry()
        return True

    def run_single_move_test(self, config: AppConfig) -> bool:
        """Run a single natural move to a random target (no loop)."""
        with self._lock:
            if self._is_running_unlocked():
                return False
            cfg = copy.deepcopy(config)
            self._stop_event.clear()
            self._pause_event.clear()
            self._telemetry.running = True
            self._telemetry.phase = EnginePhase.MOVING
            self._telemetry.status_text = "Đang thử di chuyển tự nhiên..."
            self._thread = threading.Thread(
                target=self._run_single_move_worker,
                args=(cfg,),
                name="AutoClickerTestMove",
                daemon=True,
            )
            self._thread.start()
        self._notify_running(True)
        self._emit_telemetry()
        return True

    def run_single_click_test(self, config: AppConfig) -> bool:
        """Perform one left-click test action (no loop)."""
        with self._lock:
            if self._is_running_unlocked():
                return False
            cfg = copy.deepcopy(config)
            self._stop_event.clear()
            self._pause_event.clear()
            self._telemetry.running = True
            self._telemetry.phase = EnginePhase.CLICKING
            self._telemetry.status_text = "Đang thử click chuột trái..."
            self._thread = threading.Thread(
                target=self._run_single_click_worker,
                args=(cfg,),
                name="AutoClickerTestClick",
                daemon=True,
            )
            self._thread.start()
        self._notify_running(True)
        self._emit_telemetry()
        return True

    def run_jump_to_point(self, x: float, y: float, natural: bool = True) -> bool:
        """Move smoothly to a specific saved coordinate to verify its location."""
        with self._lock:
            if self._is_running_unlocked():
                return False
            self._stop_event.clear()
            self._pause_event.clear()
            self._telemetry.running = True
            self._telemetry.phase = EnginePhase.MOVING
            self._telemetry.status_text = f"Di chuyển tới ({int(round(x))}, {int(round(y))})..."
            self._thread = threading.Thread(
                target=self._run_jump_worker,
                args=(float(x), float(y), bool(natural)),
                name="AutoClickerJump",
                daemon=True,
            )
            self._thread.start()
        self._notify_running(True)
        self._emit_telemetry()
        return True

    def _notify_running(self, running: bool) -> None:
        if self._on_running_changed is not None:
            try:
                self._on_running_changed(running)
            except Exception:
                pass

    def _wait_if_paused(self) -> bool:
        """Block while paused; returns False if stop was requested."""
        while self._pause_event.is_set():
            if self._stop_event.wait(0.05):
                return False
        return not self._stop_event.is_set()

    def _sleep_interruptible(
        self,
        duration_sec: float,
        phase: EnginePhase,
        status_template: str,
        max_duration_limit: float | None = None,
    ) -> bool:
        """Sleep for `duration_sec` while emitting smooth countdown updates.

        Returns True if the wait completed normally, False if stopped or duration limit hit.
        """
        remaining = max(0.0, float(duration_sec))
        total = remaining
        tick = 0.05

        while remaining > 0.0:
            if not self._wait_if_paused():
                return False

            elapsed = self._current_active_elapsed()
            if max_duration_limit is not None and elapsed >= max_duration_limit:
                return False

            with self._lock:
                self._telemetry.phase = phase
                self._telemetry.elapsed_sec = elapsed
                self._telemetry.countdown_sec = remaining
                self._telemetry.countdown_total_sec = total
                self._telemetry.status_text = status_template.format(rem=format_countdown(remaining))
            self._emit_telemetry()

            step = min(tick, remaining)
            t0 = time.monotonic()
            if self._stop_event.wait(step):
                return False
            if not self._pause_event.is_set():
                remaining -= max(0.0, time.monotonic() - t0)

        with self._lock:
            self._telemetry.countdown_sec = 0.0
        self._emit_telemetry()
        return not self._stop_event.is_set()

    def _execute_move(
        self,
        target: tuple[float, float],
        duration: float,
        natural_curve: bool,
        human_jitter: bool,
        phase: EnginePhase,
        status_text: str,
    ) -> bool:
        start = self._backend.last_position()
        screen: ScreenGeometry = self._backend.screen
        steps = generate_natural_trajectory(
            start=start,
            end=target,
            screen=screen,
            duration=duration,
            natural_curve=natural_curve,
            human_jitter=human_jitter,
            hz=self._backend.preferred_hz,
            rng=self._rng,
        )

        # Downsample path for lightweight canvas drawing
        stride = max(1, len(steps) // 60)
        preview_path = [start] + [(s.x, s.y) for s in steps[::stride]]
        if preview_path[-1] != (steps[-1].x, steps[-1].y):
            preview_path.append((steps[-1].x, steps[-1].y))

        with self._lock:
            self._telemetry.phase = phase
            self._telemetry.last_target = (steps[-1].x, steps[-1].y)
            self._telemetry.active_path = preview_path
            self._telemetry.status_text = status_text
            self._telemetry.elapsed_sec = self._current_active_elapsed()
        self._emit_telemetry()

        last_ui_emit = 0.0
        for idx, step in enumerate(steps):
            if not self._wait_if_paused():
                return False
            self._backend.move_to(step.x, step.y)
            now = time.monotonic()
            if idx == len(steps) - 1 or (now - last_ui_emit) >= 0.035:
                with self._lock:
                    self._telemetry.current_pos = (step.x, step.y)
                    self._telemetry.elapsed_sec = self._current_active_elapsed()
                self._emit_telemetry()
                last_ui_emit = now

            if step.dt > 0.0:
                if self._stop_event.wait(step.dt):
                    return False

        return not self._stop_event.is_set()

    def _execute_clicks(self, config: AppConfig) -> int:
        click_cfg = config.click
        if not click_cfg.enabled:
            return 0

        low_ms = min(click_cfg.hold_min_ms, click_cfg.hold_max_ms)
        high_ms = max(click_cfg.hold_min_ms, click_cfg.hold_max_ms)
        performed = 0

        with self._lock:
            self._telemetry.phase = EnginePhase.CLICKING
            self._telemetry.status_text = "Đang click chuột trái..."
        self._emit_telemetry()

        for i in range(click_cfg.clicks_per_cycle):
            if not self._wait_if_paused():
                break

            if click_cfg.click_type == ClickType.DOUBLE:
                for sub in range(2):
                    if not self._wait_if_paused():
                        break
                    hold_s = self._rng.uniform(low_ms, high_ms) / 1000.0
                    self._backend.left_click(hold_s, self._stop_event)
                    performed += 1
                    self._record_click()
                    if sub == 0 and self._stop_event.wait(self._rng.uniform(0.065, 0.115)):
                        break
            elif click_cfg.click_type == ClickType.HOLD:
                hold_s = max(0.20, high_ms / 1000.0)
                self._backend.left_click(hold_s, self._stop_event)
                performed += 1
                self._record_click()
            else:
                hold_s = self._rng.uniform(low_ms, high_ms) / 1000.0
                self._backend.left_click(hold_s, self._stop_event)
                performed += 1
                self._record_click()

            if i < click_cfg.clicks_per_cycle - 1:
                delay_s = max(0.02, click_cfg.inter_click_delay_ms / 1000.0)
                if self._stop_event.wait(delay_s):
                    break

        return performed

    def _record_click(self) -> None:
        pos = self._backend.last_position()
        with self._lock:
            self._telemetry.clicks_performed += 1
            self._telemetry.last_click_pos = pos
            self._telemetry.last_click_seq += 1
            self._telemetry.elapsed_sec = self._current_active_elapsed()
        self._emit_telemetry()

    def _finish_worker(self, final_status: str) -> None:
        elapsed = self._current_active_elapsed()
        self._run_segment_start = 0.0
        self._pause_event.clear()
        with self._lock:
            self._telemetry.running = False
            self._telemetry.paused = False
            self._telemetry.phase = EnginePhase.IDLE
            self._telemetry.elapsed_sec = elapsed
            self._telemetry.countdown_sec = 0.0
            self._telemetry.countdown_total_sec = 0.0
            self._telemetry.status_text = final_status
        self._emit_telemetry()
        self._notify_running(False)

    def _run_loop(self, cfg: AppConfig) -> None:
        mode_label = {
            LoopMode.INFINITE: "lặp liên tục (∞)",
            LoopMode.FIXED_CYCLES: f"tối đa {cfg.timer.max_cycles} vòng",
            LoopMode.DURATION: f"trong {format_duration_hms(cfg.timer.max_duration_sec)}",
        }[cfg.timer.loop_mode]
        sim_tag = " [MÔ PHỎNG]" if self._backend.is_simulation else ""
        self._emit_log(f"Bắt đầu auto-clicker ({mode_label}){sim_tag}.", "success")

        try:
            # 1. Start delay countdown
            if cfg.timer.start_delay_sec > 0:
                self._emit_log(f"Đếm ngược {cfg.timer.start_delay_sec}s trước khi bắt đầu...", "info")
                if not self._sleep_interruptible(
                    cfg.timer.start_delay_sec,
                    EnginePhase.START_DELAY,
                    "Bắt đầu sau {rem}...",
                ):
                    self._finish_worker("Đã dừng")
                    return

            self._run_segment_start = time.monotonic()
            max_dur = (
                float(cfg.timer.max_duration_sec)
                if cfg.timer.loop_mode == LoopMode.DURATION
                else None
            )

            cycle_index = 0
            while not self._stop_event.is_set():
                if not self._wait_if_paused():
                    break

                elapsed = self._current_active_elapsed()
                if max_dur is not None and elapsed >= max_dur:
                    self._emit_log("Đã hết thời lượng đếm giờ. Tự động dừng.", "success")
                    break

                # 2. Pick next random target point
                target, active_idx, anchor = pick_target_point(
                    config=cfg.movement,
                    saved_points=cfg.saved_points,
                    screen=self._backend.screen,
                    cycle_index=cycle_index,
                    rng=self._rng,
                )
                with self._lock:
                    self._telemetry.active_point_index = active_idx

                d_min = min(cfg.movement.duration_min, cfg.movement.duration_max)
                d_max = max(cfg.movement.duration_min, cfg.movement.duration_max)
                move_dur = self._rng.uniform(d_min, d_max)

                tx_i, ty_i = int(round(target[0])), int(round(target[1]))
                if not self._execute_move(
                    target=target,
                    duration=move_dur,
                    natural_curve=cfg.movement.natural_curve,
                    human_jitter=cfg.movement.human_jitter,
                    phase=EnginePhase.MOVING,
                    status_text=f"Vòng #{cycle_index + 1}: di chuyển tới ({tx_i}, {ty_i})",
                ):
                    break

                # 3. Left click
                clicks = self._execute_clicks(cfg)
                if self._stop_event.is_set():
                    break

                click_summary = f" + {clicks} click trái" if clicks > 0 else " (không click)"
                self._emit_log(
                    f"Vòng #{cycle_index + 1}: tới ({tx_i}, {ty_i}) [{move_dur:.2f}s]{click_summary}",
                    "info",
                )

                # 4. Optional smooth return to saved anchor
                if cfg.movement.return_to_saved and anchor is not None:
                    ret_dur = self._rng.uniform(d_min, d_max)
                    if not self._execute_move(
                        target=(float(anchor.x), float(anchor.y)),
                        duration=ret_dur,
                        natural_curve=cfg.movement.natural_curve,
                        human_jitter=cfg.movement.human_jitter,
                        phase=EnginePhase.RETURNING,
                        status_text=f"Quay về vị trí đã lưu ({anchor.x}, {anchor.y})",
                    ):
                        break

                cycle_index += 1
                with self._lock:
                    self._telemetry.cycles_completed = cycle_index
                    self._telemetry.elapsed_sec = self._current_active_elapsed()
                self._emit_telemetry()

                # 5. Check completion conditions
                if cfg.timer.loop_mode == LoopMode.FIXED_CYCLES and cycle_index >= cfg.timer.max_cycles:
                    self._emit_log(f"Hoàn thành đủ {cfg.timer.max_cycles} vòng lặp!", "success")
                    break

                elapsed = self._current_active_elapsed()
                if max_dur is not None and elapsed >= max_dur:
                    self._emit_log("Đã hết thời lượng đếm giờ. Tự động dừng.", "success")
                    break

                # 6. Wait randomized interval before next continuous cycle
                jitter = cfg.timer.interval_jitter_sec
                wait_sec = cfg.timer.interval_sec
                if jitter > 0:
                    wait_sec += self._rng.uniform(-jitter, jitter)
                wait_sec = max(0.05, wait_sec)

                if max_dur is not None:
                    remaining_budget = max_dur - self._current_active_elapsed()
                    if remaining_budget <= 0:
                        self._emit_log("Đã hết thời lượng đếm giờ. Tự động dừng.", "success")
                        break
                    wait_sec = min(wait_sec, remaining_budget)

                if not self._sleep_interruptible(
                    wait_sec,
                    EnginePhase.WAITING,
                    "Chờ vòng tiếp theo ({rem})...",
                    max_duration_limit=max_dur,
                ):
                    if max_dur is not None and self._current_active_elapsed() >= max_dur:
                        self._emit_log("Đã hết thời lượng đếm giờ. Tự động dừng.", "success")
                    break

            final_msg = "Đã dừng" if self._stop_event.is_set() else "Hoàn tất"
            self._finish_worker(final_msg)
        except Exception as exc:
            self._emit_log(f"Lỗi thực thi: {exc}", "error")
            self._finish_worker("Lỗi — đã dừng")

    def _run_single_move_worker(self, cfg: AppConfig) -> None:
        try:
            target, active_idx, _ = pick_target_point(
                config=cfg.movement,
                saved_points=cfg.saved_points,
                screen=self._backend.screen,
                cycle_index=0,
                rng=self._rng,
            )
            with self._lock:
                self._telemetry.active_point_index = active_idx
            d_min = min(cfg.movement.duration_min, cfg.movement.duration_max)
            d_max = max(cfg.movement.duration_min, cfg.movement.duration_max)
            dur = self._rng.uniform(d_min, d_max)
            tx_i, ty_i = int(round(target[0])), int(round(target[1]))
            self._execute_move(
                target=target,
                duration=dur,
                natural_curve=cfg.movement.natural_curve,
                human_jitter=cfg.movement.human_jitter,
                phase=EnginePhase.MOVING,
                status_text=f"Thử di chuyển tới ({tx_i}, {ty_i})",
            )
            self._emit_log(f"Thử di chuyển tự nhiên → ({tx_i}, {ty_i}) [{dur:.2f}s]", "info")
        except Exception as exc:
            self._emit_log(f"Lỗi thử di chuyển: {exc}", "error")
        finally:
            self._finish_worker("Sẵn sàng")

    def _run_single_click_worker(self, cfg: AppConfig) -> None:
        try:
            forced_cfg = copy.deepcopy(cfg)
            forced_cfg.click.enabled = True
            clicks = self._execute_clicks(forced_cfg)
            pos = self._backend.last_position()
            self._emit_log(
                f"Thử click chuột trái ({clicks} lần) tại ({int(round(pos[0]))}, {int(round(pos[1]))})",
                "info",
            )
        except Exception as exc:
            self._emit_log(f"Lỗi thử click: {exc}", "error")
        finally:
            self._finish_worker("Sẵn sàng")

    def _run_jump_worker(self, x: float, y: float, natural: bool) -> None:
        try:
            self._execute_move(
                target=(x, y),
                duration=0.35 if natural else 0.0,
                natural_curve=natural,
                human_jitter=False,
                phase=EnginePhase.MOVING,
                status_text=f"Di chuyển tới ({int(round(x))}, {int(round(y))})",
            )
            self._emit_log(f"Đã đưa chuột tới ({int(round(x))}, {int(round(y))})", "info")
        except Exception as exc:
            self._emit_log(f"Lỗi di chuyển: {exc}", "error")
        finally:
            self._finish_worker("Sẵn sàng")
