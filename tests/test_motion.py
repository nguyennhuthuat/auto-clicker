"""Unit tests for natural cursor trajectory generation and random target sampling."""

from __future__ import annotations

import math
import random
import unittest

from auto_clicker.models import MovementConfig, SavedPoint, ScreenGeometry, TargetMode, TargetRegion
from auto_clicker.motion import (
    generate_natural_trajectory,
    minimum_jerk,
    pick_target_point,
    sample_random_in_circle,
)


class TestMotion(unittest.TestCase):
    def setUp(self) -> None:
        self.screen = ScreenGeometry(x=0, y=0, width=1536, height=960, scale=2.0)

    def test_minimum_jerk_boundaries_and_monotonicity(self) -> None:
        self.assertAlmostEqual(minimum_jerk(0.0), 0.0, places=6)
        self.assertAlmostEqual(minimum_jerk(0.5), 0.5, places=6)
        self.assertAlmostEqual(minimum_jerk(1.0), 1.0, places=6)
        vals = [minimum_jerk(i / 20.0) for i in range(21)]
        self.assertEqual(vals, sorted(vals))

    def test_sample_random_in_circle_stays_within_radius(self) -> None:
        rng = random.Random(42)
        for _ in range(200):
            x, y = sample_random_in_circle(500.0, 400.0, 35.0, rng=rng)
            self.assertLessEqual(math.hypot(x - 500.0, y - 400.0), 35.0001)

        exact = sample_random_in_circle(123.0, 456.0, 0.0, rng=rng)
        self.assertEqual(exact, (123.0, 456.0))

    def test_pick_target_around_saved_cycles_in_order(self) -> None:
        rng = random.Random(7)
        pts = [SavedPoint(200, 200), SavedPoint(900, 600)]
        cfg = MovementConfig(target_mode=TargetMode.AROUND_SAVED, random_radius=25)

        t0, idx0, anchor0 = pick_target_point(cfg, pts, self.screen, cycle_index=0, rng=rng)
        self.assertEqual(idx0, 0)
        self.assertEqual(anchor0, pts[0])
        self.assertLessEqual(math.hypot(t0[0] - 200, t0[1] - 200), 25.001)

        t1, idx1, anchor1 = pick_target_point(cfg, pts, self.screen, cycle_index=1, rng=rng)
        self.assertEqual(idx1, 1)
        self.assertEqual(anchor1, pts[1])
        self.assertLessEqual(math.hypot(t1[0] - 900, t1[1] - 600), 25.001)

        t2, idx2, _ = pick_target_point(cfg, pts, self.screen, cycle_index=2, rng=rng)
        self.assertEqual(idx2, 0)
        self.assertLessEqual(math.hypot(t2[0] - 200, t2[1] - 200), 25.001)

    def test_pick_target_custom_region_and_fullscreen_bounds(self) -> None:
        rng = random.Random(99)
        cfg_reg = MovementConfig(
            target_mode=TargetMode.CUSTOM_REGION,
            region=TargetRegion(x1=300, y1=200, x2=600, y2=450),
        )
        for _ in range(100):
            (tx, ty), _, _ = pick_target_point(cfg_reg, [], self.screen, rng=rng)
            self.assertGreaterEqual(tx, 300)
            self.assertLessEqual(tx, 600)
            self.assertGreaterEqual(ty, 200)
            self.assertLessEqual(ty, 450)

        cfg_fs = MovementConfig(target_mode=TargetMode.FULL_SCREEN, screen_margin=50)
        for _ in range(100):
            (tx, ty), _, _ = pick_target_point(cfg_fs, [], self.screen, rng=rng)
            self.assertGreaterEqual(tx, 50)
            self.assertLessEqual(tx, self.screen.width - 51)
            self.assertGreaterEqual(ty, 50)
            self.assertLessEqual(ty, self.screen.height - 51)

    def test_generate_natural_trajectory_curved_and_clamped(self) -> None:
        rng = random.Random(123)
        steps = generate_natural_trajectory(
            start=(100.0, 100.0),
            end=(1100.0, 700.0),
            screen=self.screen,
            duration=0.40,
            natural_curve=True,
            human_jitter=True,
            hz=60,
            rng=rng,
        )
        self.assertGreater(len(steps), 15)
        # Lands cleanly on target
        self.assertAlmostEqual(steps[-1].x, 1100.0, places=4)
        self.assertAlmostEqual(steps[-1].y, 700.0, places=4)
        # Every sample stays inside screen bounds
        for step in steps:
            self.assertGreaterEqual(step.x, 0.0)
            self.assertLessEqual(step.x, self.screen.width - 1)
            self.assertGreaterEqual(step.y, 0.0)
            self.assertLessEqual(step.y, self.screen.height - 1)

        # Verify path is genuinely curved (deviates from straight chord)
        dx = 1000.0
        dy = 600.0
        chord_len = math.hypot(dx, dy)
        max_perp = max(
            abs((s.x - 100.0) * (-dy / chord_len) + (s.y - 100.0) * (dx / chord_len))
            for s in steps
        )
        self.assertGreater(max_perp, 5.0)


if __name__ == "__main__":
    unittest.main()
