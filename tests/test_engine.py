"""Unit tests for the continuous loop and timer automation engine."""

from __future__ import annotations

import random
import time
import unittest

from auto_clicker.engine import AutoClickerEngine, format_countdown, format_duration_hms
from auto_clicker.input_backend import SimulationBackend
from auto_clicker.models import (
    AppConfig,
    ClickConfig,
    ClickType,
    LoopMode,
    MovementConfig,
    SavedPoint,
    ScreenGeometry,
    TargetMode,
    TimerConfig,
)


class TestEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.screen = ScreenGeometry(x=0, y=0, width=1280, height=720)
        self.backend = SimulationBackend(self.screen)

    def _wait_done(self, engine: AutoClickerEngine, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while engine.is_running() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(engine.is_running(), "Engine did not stop within timeout")

    def test_formatters(self) -> None:
        self.assertEqual(format_duration_hms(0), "00:00:00")
        self.assertEqual(format_duration_hms(3665), "01:01:05")
        self.assertEqual(format_countdown(65.4), "01:05.4")

    def test_fixed_cycles_with_double_click_and_return(self) -> None:
        engine = AutoClickerEngine(self.backend, rng=random.Random(10))
        cfg = AppConfig(
            saved_points=[SavedPoint(300, 250), SavedPoint(800, 500)],
            movement=MovementConfig(
                target_mode=TargetMode.AROUND_SAVED,
                random_radius=20,
                duration_min=0.05,
                duration_max=0.06,
                return_to_saved=True,
            ),
            click=ClickConfig(
                enabled=True,
                click_type=ClickType.DOUBLE,
                clicks_per_cycle=1,
                hold_min_ms=10,
                hold_max_ms=12,
            ),
            timer=TimerConfig(
                loop_mode=LoopMode.FIXED_CYCLES,
                max_cycles=3,
                interval_sec=0.05,
                interval_jitter_sec=0.0,
                start_delay_sec=0,
            ),
        )

        self.assertTrue(engine.start(cfg))
        self._wait_done(engine)

        snap = engine.telemetry_snapshot()
        self.assertEqual(snap.cycles_completed, 3)
        self.assertEqual(snap.clicks_performed, 6)  # 3 cycles * double click
        self.assertEqual(len(self.backend.click_history), 6)
        # Returned smoothly to saved point #1 (cycle 2 -> index 0)
        last_x, last_y = self.backend.last_position()
        self.assertAlmostEqual(last_x, 300.0, places=2)
        self.assertAlmostEqual(last_y, 250.0, places=2)

    def test_infinite_continuous_loop_pause_resume_and_stop(self) -> None:
        engine = AutoClickerEngine(self.backend, rng=random.Random(21))
        cfg = AppConfig(
            saved_points=[SavedPoint(400, 350)],
            movement=MovementConfig(
                target_mode=TargetMode.AROUND_SAVED,
                random_radius=15,
                duration_min=0.05,
                duration_max=0.05,
            ),
            click=ClickConfig(enabled=True, clicks_per_cycle=1, hold_min_ms=10, hold_max_ms=10),
            timer=TimerConfig(
                loop_mode=LoopMode.INFINITE,
                interval_sec=0.05,
                interval_jitter_sec=0.0,
                start_delay_sec=0,
            ),
        )

        self.assertTrue(engine.start(cfg))
        # Wait until at least 2 continuous cycles complete
        deadline = time.monotonic() + 3.0
        while engine.telemetry_snapshot().cycles_completed < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertGreaterEqual(engine.telemetry_snapshot().cycles_completed, 2)

        # Pause and confirm cycle count stops advancing
        self.assertTrue(engine.toggle_pause())
        time.sleep(0.08)
        paused_cycles = engine.telemetry_snapshot().cycles_completed
        time.sleep(0.20)
        self.assertEqual(engine.telemetry_snapshot().cycles_completed, paused_cycles)

        # Resume and confirm continuous loop advances again
        self.assertFalse(engine.toggle_pause())
        deadline = time.monotonic() + 3.0
        while engine.telemetry_snapshot().cycles_completed <= paused_cycles and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertGreater(engine.telemetry_snapshot().cycles_completed, paused_cycles)

        engine.stop("Test stop")
        self.assertFalse(engine.is_running())

    def test_duration_limited_loop_stops_automatically(self) -> None:
        engine = AutoClickerEngine(self.backend, rng=random.Random(5))
        cfg = AppConfig(
            saved_points=[SavedPoint(500, 400)],
            movement=MovementConfig(duration_min=0.05, duration_max=0.05),
            click=ClickConfig(enabled=True, hold_min_ms=10, hold_max_ms=10),
            timer=TimerConfig(
                loop_mode=LoopMode.DURATION,
                max_duration_sec=1,
                interval_sec=0.1,
                interval_jitter_sec=0.0,
                start_delay_sec=0,
            ),
        )
        t0 = time.monotonic()
        self.assertTrue(engine.start(cfg))
        self._wait_done(engine, timeout=4.0)
        elapsed = time.monotonic() - t0
        self.assertGreaterEqual(elapsed, 0.8)
        self.assertLess(elapsed, 2.5)
        self.assertGreaterEqual(engine.telemetry_snapshot().cycles_completed, 2)

    def test_single_move_and_click_tests(self) -> None:
        engine = AutoClickerEngine(self.backend, rng=random.Random(3))
        cfg = AppConfig(
            saved_points=[SavedPoint(250, 250)],
            movement=MovementConfig(duration_min=0.05, duration_max=0.05),
            click=ClickConfig(enabled=False, hold_min_ms=10, hold_max_ms=10),
        )
        self.assertTrue(engine.run_single_move_test(cfg))
        self._wait_done(engine)
        self.assertGreater(len(self.backend.move_history), 0)

        self.assertTrue(engine.run_single_click_test(cfg))
        self._wait_done(engine)
        self.assertEqual(len(self.backend.click_history), 1)


if __name__ == "__main__":
    unittest.main()
