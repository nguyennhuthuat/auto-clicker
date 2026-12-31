"""End-to-end smoke test of the Web UI in the same WebKit engine the app window uses."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from auto_clicker.models import SavedPoint
from auto_clicker.picker import LinuxSubprocessPicker, probe_screen_geometry

ROOT = Path(__file__).resolve().parents[1]
DRIVER = Path(__file__).with_name("webkit_driver.py")
SKIP = 77


def require_linux_display() -> None:
    if not sys.platform.startswith("linux"):
        raise unittest.SkipTest("These tests drive the Linux (GTK) windows")
    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        raise unittest.SkipTest("No display available")


class TestWebUIRender(unittest.TestCase):
    maxDiff = None

    def drive(self, width: int, height: int) -> dict:
        require_linux_display()
        proc = subprocess.run(
            [sys.executable, str(DRIVER), str(width), str(height)],
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            timeout=90,
        )
        if proc.returncode == SKIP:
            self.skipTest("GTK3 + WebKit2 4.1 not available")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertNotIn("failure", report, report)
        return report

    def check_user_journey(self, width: int, height: int) -> None:
        report = self.drive(width, height)
        self.assertEqual(report["errors"], [])
        self.assertEqual({k: v for k, v in report["overflow"].items() if v}, {})
        self.assertEqual(report["missingColors"], [])
        self.assertEqual(report["pillHeight"], report["pillHeightIdle"])
        self.assertEqual(len(set(report["logRowHeights"])), 1, report["logRowHeights"])
        self.assertEqual(report["backendChoices"], ["auto", "uinput", "ydotool", "simulation"])
        self.assertEqual(report["foreignBackend"], ["win32", True])
        self.assertEqual(report["initialStatus"], "Chạy thử")
        self.assertTrue(report["guideVisible"])
        self.assertAlmostEqual(report["added"]["x"], 640, delta=4)
        self.assertAlmostEqual(report["added"]["y"], 360, delta=4)
        self.assertAlmostEqual(report["dragged"]["x"], 900, delta=4)
        self.assertAlmostEqual(report["dragged"]["y"], 200, delta=4)
        self.assertEqual(report["readout"], f"{report['dragged']['x']}, {report['dragged']['y']}")
        self.assertEqual(report["presetPressed"], "true")
        self.assertEqual(report["radiusBadge"], "60 px")
        self.assertTrue(report["marginShown"])
        self.assertTrue(report["durationShown"])
        self.assertEqual(report["delayUsed"], 0)
        self.assertEqual(report["runningLabel"], "Dừng ngay (F6)")
        self.assertEqual(report["pausedLabel"], "Tiếp tục (F8)")
        self.assertTrue(report["locked"])
        self.assertTrue(report["unlocked"])
        self.assertGreater(report["logLines"], 2)
        self.assertEqual(report["theme"], "light")
        self.assertTrue(report["helpOpen"])

    def test_user_journey_at_default_size(self) -> None:
        self.check_user_journey(1100, 720)

    def test_user_journey_at_minimum_size(self) -> None:
        self.check_user_journey(920, 620)


# Runs the real launcher, reporting when a page connects and never opening a browser.
LAUNCH = """
import sys
from auto_clicker.webui import launcher
subscribe = launcher.AutoClickerController.subscribe
def reporting(self):
    print("CONNECTED", flush=True)
    return subscribe(self)
launcher.AutoClickerController.subscribe = reporting
launcher._open_in_browser = lambda url: sys.exit("fell back to a browser")
sys.exit(launcher.launch_webui())
"""


class TestLaunch(unittest.TestCase):
    def setUp(self) -> None:
        require_linux_display()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        config = Path(tmp.name) / "auto-clicker" / "config.json"
        config.parent.mkdir()
        config.write_text(json.dumps({"simulation_mode": True}), encoding="utf-8")
        self.config = config
        self.env = {**os.environ, "PYTHONPATH": str(ROOT), "XDG_CONFIG_HOME": tmp.name}

    def launch(self, *args: str) -> subprocess.Popen:
        proc = subprocess.Popen(
            [sys.executable, *args],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        watchdog = threading.Timer(30, proc.kill)  # unblocks readline() if startup hangs
        watchdog.start()
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.addCleanup(watchdog.cancel)
        return proc

    def assert_clean_exit(self, proc: subprocess.Popen) -> None:
        proc.terminate()
        self.assertEqual(proc.wait(timeout=10), 0)
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertIn("movement", saved)  # shutdown flushed the full config

    def test_headless_mode_prints_url_and_exits_cleanly(self) -> None:
        proc = self.launch("-m", "auto_clicker", "--no-window")
        url = proc.stdout.readline().strip()
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+/$")
        with urllib.request.urlopen(url, timeout=5) as response:
            self.assertIn(b"Auto-Clicker", response.read())
        self.assert_clean_exit(proc)

    def test_native_window_loads_ui_and_exits_cleanly(self) -> None:
        # Checked separately from the launcher, so a launcher bug cannot look like a skip.
        check = "import gi; gi.require_version('WebKit2', '4.1')"
        if subprocess.run([sys.executable, "-c", check], capture_output=True).returncode:
            self.skipTest("WebKit2 4.1 not available")
        proc = self.launch("-c", LAUNCH)
        self.assertEqual(proc.stdout.readline().strip(), "CONNECTED")
        self.assert_clean_exit(proc)

    def test_geometry_helper_reports_screen(self) -> None:
        geometry = probe_screen_geometry()
        if geometry is None:
            self.skipTest("GTK4 not available")
        self.assertGreater(geometry.width, 0)
        self.assertGreater(geometry.height, 0)

    def test_real_overlay_process_opens_and_closes(self) -> None:
        geometry = probe_screen_geometry()
        if geometry is None:
            self.skipTest("GTK4 not available")
        picker = LinuxSubprocessPicker()
        self.addCleanup(picker.close)
        ignore = lambda *_: None  # noqa: E731
        closed: queue.Queue = queue.Queue()
        points = [SavedPoint(100, 100, "Điểm “1”")]
        self.assertTrue(picker.open("region", geometry, points, ignore, ignore, closed.put))
        with self.assertRaises(queue.Empty):  # a startup crash would report within this time
            closed.get(timeout=1.2)
        picker.close()
        self.assertIsNone(closed.get(timeout=5))


if __name__ == "__main__":
    unittest.main()
