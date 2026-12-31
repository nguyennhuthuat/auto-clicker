"""Tests for the UI-agnostic controller, picker process bridge, and Web UI server."""

from __future__ import annotations

import http.client
import json
import queue
import random
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from auto_clicker.__main__ import build_parser
from auto_clicker.controller import (
    LOG_CAPACITY,
    QUEUE_CAPACITY,
    AutoClickerController,
    EventQueue,
)
from auto_clicker.models import ScreenGeometry
from auto_clicker.picker import LinuxSubprocessPicker, ScreenPicker
from auto_clicker.storage import load_config
from auto_clicker.webui import get_resource_path
from auto_clicker.webui.server import WebUIServer

FAST_RUN = {
    "movement": {"duration_min": 0.05, "duration_max": 0.05, "random_radius": 5},
    "click": {"hold_min_ms": 10, "hold_max_ms": 10},
    "timer": {
        "loop_mode": "fixed_cycles",
        "max_cycles": 2,
        "interval_sec": 0.05,
        "interval_jitter_sec": 0,
        "start_delay_sec": 0,
    },
}


class FakePicker(ScreenPicker):
    """Lets a test play the user's part in the screen overlay."""

    def __init__(self) -> None:
        self.mode: str | None = None
        self.callbacks: tuple = ()

    @property
    def is_active(self) -> bool:
        return self.mode is not None

    def open(self, mode, screen, points, on_point, on_region, on_closed) -> bool:
        self.mode = mode
        self.callbacks = (on_point, on_region, on_closed)
        return True

    def close(self) -> None:
        if self.mode is not None:
            self.mode = None
            self.callbacks[2](None)


def wait_until(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class ControllerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config_path = Path(tmp.name) / "config.json"
        # Every test must run in simulation: never touch the developer's real mouse.
        self.config_path.write_text(json.dumps({"simulation_mode": True}), encoding="utf-8")
        self.picker = FakePicker()
        self.ctl = self.make_controller()

    def make_controller(self) -> AutoClickerController:
        ctl = AutoClickerController(
            screen=ScreenGeometry(width=1280, height=720),
            config_path=self.config_path,
            enable_global_hotkeys=False,
            picker=self.picker,
            rng=random.Random(4),
        )
        self.addCleanup(ctl.shutdown)
        self.assertTrue(ctl.get_state()["backend"]["is_simulation"])
        return ctl

    def wait_idle(self) -> None:
        self.assertTrue(wait_until(lambda: not self.ctl.get_state()["running"]))


class TestController(ControllerTestCase):
    def test_state_is_json_serializable_with_expected_keys(self) -> None:
        state = self.ctl.get_state()
        json.dumps(state, allow_nan=False)
        expected = {
            "config", "telemetry", "screen", "backend", "hotkeys", "running", "paused",
            "delayed_capture_left", "logs", "presets",
        }  # fmt: skip
        self.assertLessEqual(expected, state.keys())
        self.assertFalse(state["hotkeys"]["available"])

    def test_update_config_merges_and_validates(self) -> None:
        result = self.ctl.update_config({"movement": {"random_radius": 77}, "unknown": 1})
        self.assertTrue(result["ok"])
        self.assertEqual(result["config"]["movement"]["random_radius"], 77)
        self.assertTrue(result["config"]["movement"]["natural_curve"])

        # Raising the minimum past the maximum carries the maximum along.
        movement = self.ctl.update_config({"movement": {"duration_min": 2.0}})["config"]["movement"]
        self.assertEqual((movement["duration_min"], movement["duration_max"]), (2.0, 2.0))

        before = self.ctl.get_state()["config"]
        for bad in (
            {"timer": {"interval_sec": "fast"}},
            {"timer": {"interval_sec": float("nan")}},
            {"timer": {"max_cycles": True}},
            {"click": {"click_type": "triple"}},
            {"click": {"enabled": "yes"}},
            {"movement": 5},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.ctl.update_config(bad)["error_kind"], "invalid")
        self.assertEqual(self.ctl.get_state()["config"], before)

    def test_backend_rebuilds_only_when_its_settings_change(self) -> None:
        with mock.patch(
            "auto_clicker.controller.create_backend",
            wraps=lambda _pref, screen, simulation_override: (
                type(self.ctl._engine.backend)(screen),
                "cảnh báo",
            ),
        ) as create:
            self.ctl.update_config({"movement": {"random_radius": 5}})
            create.assert_not_called()
            state = self.ctl.update_config({"simulation_mode": False})
            create.assert_called_once()
        self.assertEqual(state["backend"]["warning"], "cảnh báo")

    def test_presets(self) -> None:
        cfg = self.ctl.apply_preset("fast")["config"]
        self.assertEqual(cfg["movement"]["random_radius"], 8)
        self.assertEqual((cfg["click"]["hold_min_ms"], cfg["click"]["hold_max_ms"]), (30, 55))
        self.assertEqual(cfg["timer"]["interval_sec"], 0.25)

        state = self.ctl.apply_preset("keep_awake")
        self.assertEqual(state["config"]["movement"]["target_mode"], "full_screen")
        self.assertEqual(state["config"]["movement"]["screen_margin"], 80)
        self.assertFalse(state["config"]["click"]["enabled"])
        self.assertEqual(state["config"]["timer"]["interval_sec"], 25.0)
        self.assertEqual([p["id"] for p in state["presets"] if p["active"]], ["keep_awake"])

        cfg = self.ctl.apply_preset("natural")["config"]
        self.assertEqual(cfg["movement"]["target_mode"], "around_saved")
        self.assertEqual(cfg["movement"]["random_radius"], 30)
        self.assertTrue(cfg["click"]["enabled"])
        self.assertEqual(cfg["timer"]["start_delay_sec"], 3)
        self.assertTrue(cfg["simulation_mode"], "presets must not leave simulation mode")

        self.assertEqual(self.ctl.apply_preset("nope")["error_kind"], "not_found")

    def test_point_crud(self) -> None:
        self.ctl.add_point(100, 100)
        self.ctl.add_point(200, 200, label="Nút B")
        points = self.ctl.add_point(99999, -5)["config"]["saved_points"]
        self.assertEqual([p["label"] for p in points], ["Điểm #1", "Nút B", "Điểm #3"])
        self.assertEqual((points[2]["x"], points[2]["y"]), (1279, 0))  # clamped to screen

        points = self.ctl.update_point(0, x=150, label="  Nhận thưởng ")["config"]["saved_points"]
        self.assertEqual(points[0], {"x": 150, "y": 100, "label": "Nhận thưởng"})

        points = self.ctl.reorder_point(0, 1)["config"]["saved_points"]
        self.assertEqual([p["label"] for p in points], ["Nút B", "Nhận thưởng", "Điểm #3"])

        points = self.ctl.delete_point(0)["config"]["saved_points"]
        self.assertEqual(len(points), 2)
        self.assertEqual(self.ctl.delete_point(9)["error_kind"], "not_found")
        self.assertEqual(self.ctl.update_point(-1, x=1)["error_kind"], "not_found")
        self.assertEqual(self.ctl.clear_points()["config"]["saved_points"], [])

    def test_export_import_and_reset(self) -> None:
        self.ctl.add_point(10, 20, label="A")
        self.ctl.update_config({"timer": {"max_cycles": 7}})
        exported = self.ctl.export_config_json()

        with mock.patch.object(self.ctl, "_rebuild_backend"):  # default config is not simulated
            state = self.ctl.reset_defaults()
            self.assertEqual(state["config"]["saved_points"], [])
            self.assertEqual(state["config"]["timer"]["max_cycles"], 50)

            state = self.ctl.import_config_json(exported)
        self.assertTrue(state["ok"])
        self.assertEqual(state["config"], json.loads(exported))
        self.assertEqual(load_config(self.config_path).to_dict(), json.loads(exported))

        for bad in ("{oops", "[]", "{}", '{"hello": 1}', '{"timer": {"interval_sec": Infinity}}',
                    '{"saved_points": [{"x": null}]}'):  # fmt: skip
            with self.subTest(bad=bad):
                self.assertFalse(self.ctl.import_config_json(bad)["ok"])
        self.assertEqual(self.ctl.get_state()["config"], json.loads(exported))

    def test_autosave_is_debounced_and_shutdown_flushes(self) -> None:
        self.ctl.update_config({"movement": {"random_radius": 41}})
        self.assertNotEqual(load_config(self.config_path).movement.random_radius, 41)
        self.assertTrue(
            wait_until(lambda: load_config(self.config_path).movement.random_radius == 41, 2.0)
        )
        self.ctl.update_config({"movement": {"random_radius": 42}})
        self.ctl.shutdown()
        self.assertEqual(load_config(self.config_path).movement.random_radius, 42)

    def test_malformed_config_file_falls_back_to_defaults(self) -> None:
        self.config_path.write_text('{"movement": null}', encoding="utf-8")
        with mock.patch(
            "auto_clicker.controller.create_backend",
            return_value=(self.ctl._engine.backend, None),
        ):
            ctl = self.make_controller()
        self.assertEqual(ctl.get_state()["config"]["movement"]["random_radius"], 30)

    def test_theme_survives_restart(self) -> None:
        self.assertIsNone(self.ctl.theme)
        self.assertTrue(self.ctl.set_theme("light"))
        self.assertFalse(self.ctl.set_theme("neon"))
        self.assertEqual(self.make_controller().theme, "light")

    def test_simulated_loop_runs_to_completion(self) -> None:
        events = self.ctl.subscribe()
        self.ctl.update_config(FAST_RUN)
        self.ctl.add_point(400, 300)
        self.assertTrue(self.ctl.start()["running"])
        self.wait_idle()

        state = self.ctl.get_state()
        self.assertEqual(state["telemetry"]["cycles_completed"], 2)
        self.assertEqual(state["telemetry"]["clicks_performed"], 2)
        self.assertTrue(any("Hoàn thành" in entry["message"] for entry in state["logs"]))

        received = []
        while not events.empty():
            received.append(events.get_nowait())
        self.assertLessEqual({"state", "telemetry", "log", "toast"}, {e["type"] for e in received})
        self.assertFalse([e for e in received if e["type"] == "state"][-1]["data"]["running"])

    def test_edits_are_rejected_while_running_and_stop_works(self) -> None:
        self.ctl.add_point(400, 300)
        self.assertTrue(self.ctl.start()["ok"])  # sits in the default 3s start delay
        self.assertEqual(self.ctl.update_config({"click": {"enabled": False}})["error_kind"], "busy")
        self.assertEqual(self.ctl.add_point(1, 1)["error_kind"], "busy")
        self.assertEqual(self.ctl.delete_point(0)["error_kind"], "busy")
        self.assertEqual(self.ctl.open_picker("point")["error_kind"], "busy")
        self.assertTrue(self.ctl.toggle_pause()["paused"])
        self.assertFalse(self.ctl.toggle_pause()["paused"])
        self.assertFalse(self.ctl.toggle_start_stop()["running"])
        self.assertTrue(self.ctl.add_point(1, 1)["ok"])  # editable again immediately

    def test_start_without_points_is_refused_in_saved_modes(self) -> None:
        result = self.ctl.start()
        self.assertFalse(result["ok"])
        self.assertFalse(result["running"])

    def test_back_to_back_short_actions(self) -> None:
        self.ctl.update_config({"movement": {"natural_curve": False}})
        self.ctl.add_point(10, 10)
        for _ in range(10):
            self.assertTrue(self.ctl.jump_to_point(0)["ok"])
            self.wait_idle()

    def test_test_click_ignores_its_own_echo_on_real_backends(self) -> None:
        self.ctl.update_config(FAST_RUN)
        self.assertTrue(self.ctl.test_click()["ok"])
        self.wait_idle()
        self.assertTrue(self.ctl.test_click()["ok"])  # no cooldown in simulation
        self.wait_idle()

        self.ctl._engine.backend.is_simulation = False
        self.assertTrue(self.ctl.test_click()["ok"])
        self.wait_idle()
        self.assertFalse(self.ctl.test_click()["ok"])

    def test_picker_streams_points_and_region(self) -> None:
        self.assertTrue(self.ctl.open_picker("point")["picker_active"])
        self.assertEqual(self.ctl.open_picker("point")["error_kind"], "busy")
        on_point, on_region, _ = self.picker.callbacks
        on_point(11, 22)
        on_point(33, 44)
        on_region(100, 120, 300, 320)
        self.picker.close()

        state = self.ctl.get_state()
        self.assertEqual([(p["x"], p["y"]) for p in state["config"]["saved_points"]],
                         [(11, 22), (33, 44)])  # fmt: skip
        self.assertEqual(state["telemetry"]["current_pos"], [33, 44])
        self.assertEqual(state["config"]["movement"]["target_mode"], "custom_region")
        self.assertEqual(state["config"]["movement"]["region"]["x2"], 300)
        self.assertFalse(state["picker_active"])

    def test_delayed_capture_counts_down_and_can_be_cancelled(self) -> None:
        events = self.ctl.subscribe()
        self.assertEqual(self.ctl.toggle_delayed_capture(3)["delayed_capture_left"], 3)
        self.assertEqual(self.ctl.toggle_delayed_capture(3)["delayed_capture_left"], 0)
        self.ctl.toggle_delayed_capture(1)
        self.assertTrue(wait_until(lambda: self.picker.mode == "quick_capture", 3.0))
        counts = []
        while not events.empty():
            event = events.get_nowait()
            if event["type"] == "capture_countdown":
                counts.append(event["data"]["left"])
        self.assertEqual(counts, [3, 0, 1, 0])

    def test_hotkeys_are_debounced(self) -> None:
        self.ctl.add_point(5, 5)
        self.ctl._hotkey_start_stop()
        self.ctl._hotkey_start_stop()
        self.assertTrue(self.ctl.get_state()["running"])
        self.ctl._on_failsafe()
        self.wait_idle()

    def test_slow_subscriber_drops_oldest_and_is_marked_lossy(self) -> None:
        slow = self.ctl.subscribe()
        for i in range(QUEUE_CAPACITY + 50):
            self.ctl._log(f"m{i}")
        self.assertEqual(slow.qsize(), QUEUE_CAPACITY)
        self.assertTrue(slow.lossy)
        self.assertEqual(slow.get_nowait()["data"]["message"], "m50")
        self.assertEqual(len(self.ctl.get_state()["logs"]), LOG_CAPACITY)
        self.assertEqual(self.ctl.clear_logs()["logs"], [])

        self.ctl.unsubscribe(slow)
        size = slow.qsize()
        self.ctl._log("sau khi hủy đăng ký")
        self.assertEqual(slow.qsize(), size)

        telemetry_only = EventQueue(maxsize=1)
        telemetry_only.push({"type": "telemetry", "data": {}})
        telemetry_only.push({"type": "telemetry", "data": {}})
        self.assertFalse(telemetry_only.lossy)


class TestSubprocessPicker(unittest.TestCase):
    """Drives the real pipe/thread plumbing with a stand-in for the GTK overlay."""

    def run_script(self, script: str) -> tuple[list, list, str | None]:
        picker = LinuxSubprocessPicker()
        points: list = []
        regions: list = []
        closed: queue.Queue = queue.Queue()
        with mock.patch.object(picker, "_build_command", return_value=[sys.executable, "-c", script]):
            opened = picker.open(
                "point", ScreenGeometry(), [],
                lambda *a: points.append(a), lambda *a: regions.append(a), closed.put,
            )  # fmt: skip
        self.assertTrue(opened)
        error = closed.get(timeout=10)
        self.assertFalse(picker.is_active)
        return points, regions, error

    def test_streams_events_and_skips_noise(self) -> None:
        points, regions, error = self.run_script(
            "print('noise'); print('{\"type\":\"point\",\"x\":1,\"y\":2}');"
            "print('{\"type\":\"region\",\"x1\":1,\"y1\":2,\"x2\":3,\"y2\":4}')"
        )
        self.assertEqual((points, regions, error), ([(1, 2)], [(1, 2, 3, 4)], None))

    def test_crash_is_reported(self) -> None:
        self.assertIsNotNone(self.run_script("raise SystemExit(3)")[2])

    def test_close_terminates_without_error(self) -> None:
        picker = LinuxSubprocessPicker()
        closed: queue.Queue = queue.Queue()
        command = [sys.executable, "-c", "import time; time.sleep(30)"]
        with mock.patch.object(picker, "_build_command", return_value=command):
            picker.open("point", ScreenGeometry(), [], mock.Mock(), mock.Mock(), closed.put)
        picker.close()
        self.assertIsNone(closed.get(timeout=5))


class TestServer(ControllerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = WebUIServer(self.ctl)
        self.server.start()
        self.addCleanup(self.server.stop)

    def request(self, method, path, body=None, token=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(conn.close)
        headers = dict(headers or {})
        if token:
            headers["X-AC-Token"] = self.server.token if token is True else token
        if body is not None:
            body = (body if isinstance(body, str) else json.dumps(body)).encode("utf-8")
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response, response.read()

    def api(self, method, path, body=None, expect=200):
        response, raw = self.request(method, path, body)
        self.assertEqual(response.status, expect, raw)
        return json.loads(raw)

    def open_events(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", f"/api/events?token={self.server.token}")
        response = conn.getresponse()
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        self.assertTrue(response.headers["Content-Type"].startswith("text/event-stream"))
        return response

    @staticmethod
    def read_event(stream):
        kind = data = None
        while line := stream.readline().decode().rstrip("\n"):
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        return kind, data

    def test_index_injects_token_and_theme(self) -> None:
        self.ctl.set_theme("light")
        response, body = self.request("GET", "/", token=False)
        html = body.decode()
        self.assertEqual(response.status, 200)
        self.assertIn(f'<meta name="ac-token" content="{self.server.token}">', html)
        self.assertIn('data-theme="light"', html)
        self.assertNotIn("__AC_", html)

    def test_binds_loopback_only_and_rejects_foreign_host(self) -> None:
        self.assertEqual(self.server._httpd.server_address[0], "127.0.0.1")
        response, body = self.request("GET", "/", token=False, headers={"Host": "evil.example"})
        self.assertEqual(response.status, 403)
        self.assertNotIn(self.server.token.encode(), body)

    def test_api_requires_token(self) -> None:
        for method, path in (
            ("GET", "/api/state"),
            ("GET", "/api/events"),
            ("GET", "/api/preset/export"),
            ("POST", "/api/engine/start"),
            ("PUT", "/api/points/0"),
            ("DELETE", "/api/points/0"),
        ):
            for token in (False, "wrong"):
                with self.subTest(path=path, token=token):
                    self.assertEqual(self.request(method, path, "{}", token=token)[0].status, 403)
        # A query token is accepted only where headers cannot be sent.
        query = f"?token={self.server.token}"
        self.assertEqual(self.request("GET", "/api/state" + query, token=False)[0].status, 403)
        self.assertEqual(
            self.request("POST", "/api/engine/start" + query, token=False)[0].status, 403
        )

    def test_static_files_and_traversal(self) -> None:
        for name, mime in (
            ("app.js", "text/javascript"),
            ("canvas.js", "text/javascript"),
            ("styles.css", "text/css"),
            ("icon.svg", "image/svg+xml"),
        ):
            response, _ = self.request("GET", f"/static/{name}", token=False)
            self.assertEqual(response.status, 200)
            self.assertTrue(response.headers["Content-Type"].startswith(mime))
        for path in (
            "/static/../server.py",
            "/static/..%2fserver.py",
            "/static/%2e%2e/%2e%2e/controller.py",
            "/static//etc/passwd",
            "/static/%00",
            "/static/",
            "/static/missing.js",
        ):
            with self.subTest(path=path):
                self.assertIn(self.request("GET", path, token=False)[0].status, (403, 404))

    def test_ui_has_no_external_resources(self) -> None:
        static = get_resource_path("auto_clicker/webui/static")
        for path in static.iterdir():
            text = path.read_text(encoding="utf-8").replace("http://www.w3.org/", "")
            self.assertNotRegex(text, r"https?://", path.name)

    def test_full_flow_with_sse(self) -> None:
        stream = self.open_events()
        kind, data = self.read_event(stream)
        self.assertEqual(kind, "state")
        self.assertEqual(data["config"], self.api("GET", "/api/state")["config"])

        self.api("POST", "/api/points", {"x": 300, "y": 200})
        points = self.api("PUT", "/api/points/0", {"x": 310, "label": "Nút"})["config"]["saved_points"]
        self.assertEqual(points, [{"x": 310, "y": 200, "label": "Nút"}])
        applied = self.api("POST", "/api/preset/apply", {"id": "fast"})
        self.assertEqual(applied["config"]["movement"]["random_radius"], 8)
        self.api("POST", "/api/config", FAST_RUN)
        self.assertTrue(self.api("POST", "/api/engine/start")["running"])
        self.api("POST", "/api/config", FAST_RUN, expect=409)

        kinds = set()
        cycles = 0
        started = False
        while True:
            kind, data = self.read_event(stream)
            kinds.add(kind)
            if kind == "telemetry":
                cycles = max(cycles, data["cycles_completed"])
            if kind == "state":
                started = started or data["running"]
                if started and not data["running"]:
                    break
        self.assertEqual(cycles, 2)
        self.assertLessEqual({"state", "telemetry", "log", "toast"}, kinds)
        final = self.api("GET", "/api/state")
        self.assertFalse(final["running"])
        self.assertEqual(final["telemetry"]["clicks_performed"], 2)

    def test_remaining_endpoints(self) -> None:
        for x in (1, 2, 3):
            self.api("POST", "/api/points", {"x": x, "y": 0})
        points = self.api("POST", "/api/points/0/move", {"delta": 1})["config"]["saved_points"]
        self.assertEqual([p["x"] for p in points], [2, 1, 3])
        self.assertEqual(len(self.api("DELETE", "/api/points/0")["config"]["saved_points"]), 2)
        for action in ("points/0/jump", "engine/test-move", "engine/test-click"):
            self.api("POST", f"/api/{action}")
            self.wait_idle()
        self.api("POST", "/api/engine/toggle")
        self.assertTrue(self.api("POST", "/api/engine/pause")["paused"])
        self.assertFalse(self.api("POST", "/api/engine/stop")["running"])

        response, raw = self.request("GET", f"/api/preset/export?token={self.server.token}", token=False)
        self.assertIn("auto-clicker-preset.json", response.headers["Content-Disposition"])
        self.api("POST", "/api/points/clear")
        restored = self.api("POST", "/api/preset/import", raw.decode())
        self.assertEqual(len(restored["config"]["saved_points"]), 2)

        self.assertEqual(self.api("POST", "/api/picker/delayed")["delayed_capture_left"], 3)
        self.assertEqual(self.api("POST", "/api/picker/delayed")["delayed_capture_left"], 0)
        self.assertTrue(self.api("POST", "/api/picker/open", {"mode": "region"})["picker_active"])
        self.assertEqual(self.api("POST", "/api/logs/clear")["logs"], [])
        self.api("POST", "/api/ui", {"theme": "dark"})
        with mock.patch.object(self.ctl, "_rebuild_backend"):  # default config is not simulated
            self.assertEqual(self.api("POST", "/api/reset")["config"]["saved_points"], [])

    def test_bad_requests(self) -> None:
        self.api("POST", "/api/points", {"x": 1}, expect=400)
        self.api("POST", "/api/points", {"x": "1", "y": 2}, expect=400)
        self.api("POST", "/api/points", '{"x": NaN, "y": 1}', expect=400)
        self.api("POST", "/api/points", "{bad", expect=400)
        self.api("POST", "/api/config", "[]", expect=400)
        self.api("POST", "/api/preset/import", "nope", expect=400)
        self.api("POST", "/api/preset/apply", {"id": "nope"}, expect=404)
        self.api("DELETE", "/api/points/7", expect=404)
        self.api("POST", "/api/unknown", expect=404)
        self.api("GET", "/nope", expect=404)

    def test_stop_unblocks_event_streams(self) -> None:
        stream = self.open_events()
        self.read_event(stream)
        started = time.monotonic()
        stopper = threading.Thread(target=self.server.stop)
        stopper.start()
        self.assertEqual(stream.read(), b"")  # stream ends instead of hanging
        stopper.join(timeout=3)
        self.assertFalse(stopper.is_alive())
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(self.ctl._subscribers, [])


class TestCommandLine(unittest.TestCase):
    def test_flags(self) -> None:
        args = build_parser().parse_args([])
        self.assertEqual((args.gtk, args.browser, args.no_window, args.port), (False, False, False, 0))
        self.assertEqual(build_parser().parse_args(["--no-window", "--port", "8123"]).port, 8123)

    def test_resource_path_supports_pyinstaller(self) -> None:
        self.assertTrue(get_resource_path("auto_clicker/webui/static/index.html").is_file())
        with mock.patch.object(sys, "_MEIPASS", "/bundle", create=True):
            self.assertEqual(get_resource_path("a/b"), Path("/bundle/a/b"))


if __name__ == "__main__":
    unittest.main()
