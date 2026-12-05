"""Unit tests for configuration serialization and storage round-trip."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from auto_clicker.models import (
    AppConfig,
    BackendPreference,
    ClickConfig,
    ClickType,
    LoopMode,
    MovementConfig,
    SavedPoint,
    TargetMode,
    TargetRegion,
    TimerConfig,
)
from auto_clicker.storage import load_config, save_config


class TestStorage(unittest.TestCase):
    def test_save_and_load_roundtrip(self) -> None:
        original = AppConfig(
            saved_points=[SavedPoint(120, 340, "Nút A"), SavedPoint(890, 510, "Nút B")],
            movement=MovementConfig(
                target_mode=TargetMode.CUSTOM_REGION,
                random_radius=45,
                screen_margin=60,
                region=TargetRegion(x1=100, y1=120, x2=900, y2=650),
                natural_curve=True,
                human_jitter=False,
                duration_min=0.25,
                duration_max=0.80,
                return_to_saved=True,
            ),
            click=ClickConfig(
                enabled=True,
                click_type=ClickType.DOUBLE,
                clicks_per_cycle=3,
                hold_min_ms=40,
                hold_max_ms=90,
                inter_click_delay_ms=150,
            ),
            timer=TimerConfig(
                loop_mode=LoopMode.DURATION,
                max_cycles=75,
                max_duration_sec=600,
                interval_sec=3.5,
                interval_jitter_sec=0.75,
                start_delay_sec=5,
            ),
            backend=BackendPreference.UINPUT,
            simulation_mode=True,
            failsafe_on_manual_move=True,
        )

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "preset.json"
            save_config(original, cfg_path)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.to_dict(), original.to_dict())

    def test_load_missing_or_corrupt_returns_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "does-not-exist.json"
            self.assertEqual(load_config(missing).to_dict(), AppConfig().to_dict())

            corrupt = Path(tmp) / "bad.json"
            corrupt.write_text("{not valid json", encoding="utf-8")
            self.assertEqual(load_config(corrupt).to_dict(), AppConfig().to_dict())


if __name__ == "__main__":
    unittest.main()
