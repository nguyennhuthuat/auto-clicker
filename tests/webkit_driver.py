"""Drives the real Web UI in an offscreen GTK3 + WebKit2 view and prints a JSON report.

Run by test_webui_render.py in its own process, because GTK3 cannot be loaded next
to the GTK4 used by the other tests. Exits with 77 when WebKit or a display is missing.
Always runs in simulation mode with a throwaway config.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

SKIP = 77

try:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import GLib, Gtk, WebKit2
except (ImportError, ValueError):
    sys.exit(SKIP)

from auto_clicker.controller import AutoClickerController
from auto_clicker.models import ScreenGeometry
from auto_clicker.webui.server import WebUIServer

COLLECT_ERRORS = """
window.__errors = [];
addEventListener("error", (e) => __errors.push(`${e.message} @${e.filename}:${e.lineno}`));
addEventListener("unhandledrejection", (e) => __errors.push(String(e.reason)));
addEventListener("securitypolicyviolation", (e) => __errors.push(`CSP ${e.violatedDirective}`));
"""

HELPERS = """
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const until = async (what, check) => {
  for (let i = 0; i < 250; i++) { if (check()) return; await sleep(20); }
  throw new Error(`timeout: ${what}`);
};
const visible = (el) => el.getClientRects().length > 0;
const overflowing = () => {
  const root = document.documentElement;
  const found = [];
  if (root.scrollWidth > innerWidth) found.push(`page width ${root.scrollWidth}>${innerWidth}`);
  if (root.scrollHeight > innerHeight) found.push(`page height ${root.scrollHeight}>${innerHeight}`);
  const lockset = $("lockset");
  if (lockset.scrollWidth > lockset.clientWidth) found.push("config panel scrolls sideways");
  for (const el of document.querySelectorAll("button, .field, .toggle-row, .kpi b, .panel-head, .seg")) {
    if (visible(el) && el.scrollWidth > el.clientWidth + 1) {
      found.push(`${el.id || el.className}: ${el.textContent.trim().slice(0, 40)}`);
    }
  }
  return found;
};
"""

SCENARIO = (
    HELPERS
    + """
const report = { overflow: {} };
await until("connected", () => state && connected);
report.initialStatus = $("status-text").textContent;
report.backendChoices = [...$("backend").options].map((option) => option.value);
renderBackendChoices(state.available_backends, "win32"); // as after importing a Windows config
report.foreignBackend = [$("backend").options[4].value, $("backend").options[4].disabled];
render();
report.guideVisible = visible($("quick-guide"));
report.pillHeightIdle = $("status-pill").offsetHeight;
await until("page load", () => document.readyState === "complete");
await sleep(50);
report.missingColors = Object.keys(map.colors).filter((name) => !map.colors[name]);

for (const tab of ["points", "settings", "advanced"]) {
  $(`tab-${tab}`).click();
  await sleep(30);
  report.overflow[tab] = overflowing();
}

// Click the empty map to add a point, then drag its pin.
const canvas = $("map");
canvas.setPointerCapture = () => {}; // synthetic pointers cannot be captured
const box = canvas.getBoundingClientRect();
const fire = (type, x, y) => canvas.dispatchEvent(new PointerEvent(type, {
  clientX: box.left + x, clientY: box.top + y, button: 0, pointerId: 1, bubbles: true }));
const [ax, ay] = map.toCanvas(640, 360);
fire("pointerdown", ax, ay); fire("pointerup", ax, ay);
await until("point added", () => state.config.saved_points.length === 1);
report.added = { ...state.config.saved_points[0] };
const [bx, by] = map.toCanvas(900, 200);
fire("pointerdown", ax, ay); fire("pointermove", (ax + bx) / 2, by); fire("pointermove", bx, by);
report.readout = $("map-readout").textContent;
fire("pointerup", bx, by);
await until("point dragged", () => state.config.saved_points[0].x !== report.added.x);
report.dragged = { ...state.config.saved_points[0] };

// Rename inline.
$("tab-points").click();
const label = document.querySelector(".point-label");
label.focus(); label.value = "Nút nhận thưởng"; label.blur();
await until("renamed", () => state.config.saved_points[0].label === "Nút nhận thưởng");
await sleep(30);
report.overflow.pointRow = overflowing();

// One-tap preset, slider, conditional controls.
$("tab-settings").click();
document.querySelector('[data-preset="fast"]').click();
await until("preset", () => state.config.movement.random_radius === 8);
report.presetPressed = document.querySelector('[data-preset="fast"]').getAttribute("aria-pressed");
const radius = $("radius");
radius.value = 60; radius.dispatchEvent(new Event("input"));
await until("radius saved", () => pending.movement === undefined && inFlight.length === 0
  && state.config.movement.random_radius === 60);
report.radiusBadge = document.querySelector('[data-out="movement.random_radius"]').textContent;
document.querySelector('[data-value="full_screen"]').click();
report.marginShown = visible($("margin")) && !visible($("radius"));
document.querySelector('[data-value="around_saved"]').click();
for (const mode of ["fixed_cycles", "duration"]) {
  document.querySelector(`[data-value="${mode}"]`).click();
  await sleep(150);
  report.overflow[mode] = overflowing();
}
report.durationShown = visible($("dur-min")) && !visible($("cycles"));

// Typed but uncommitted value must be used by Start, which then locks the panel.
$("delay").focus(); $("delay").value = "0"; $("delay").dispatchEvent(new Event("change"));
$("start-btn").click();
await until("running", () => telemetry.running && telemetry.cycles_completed >= 1);
report.delayUsed = state.config.timer.start_delay_sec;
report.runningLabel = $("start-text").textContent;
report.pillHeight = $("status-pill").offsetHeight;
report.locked =$("lockset").disabled && $("test-click-btn").disabled && !$("pause-btn").disabled;
$("pause-btn").click();
await until("paused", () => telemetry.paused);
report.pausedLabel = $("pause-text").textContent;
await sleep(50);
report.overflow.running = overflowing();
$("log-toggle").click();
await sleep(50);
report.overflow.logOpen = overflowing();
report.logRowHeights = [...document.querySelectorAll(".log-line")].map((el) => el.offsetHeight);
report.logLines = document.querySelectorAll(".log-line").length;
$("log-toggle").click();
$("start-btn").click();
await until("stopped", () => !telemetry.running);
report.unlocked = !$("lockset").disabled;

// In-window shortcuts work because global hotkeys are off.
document.dispatchEvent(new KeyboardEvent("keydown", { key: "F6", cancelable: true }));
await until("F6 start", () => telemetry.running);
document.dispatchEvent(new KeyboardEvent("keydown", { key: "F6", cancelable: true }));
await until("F6 stop", () => !telemetry.running);

$("theme-btn").click();
report.theme = document.documentElement.dataset.theme;
$("help-btn").click();
report.helpOpen = $("help-dialog").open;
$("help-dialog").close();
await sleep(100);
report.errors = window.__errors;
return JSON.stringify(report);
"""
)


def run(width: int, height: int) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        config_path = Path(tmp) / "config.json"
        config_path.write_text(json.dumps({"simulation_mode": True}), encoding="utf-8")
        controller = AutoClickerController(
            screen=ScreenGeometry(width=1280, height=720),
            config_path=config_path,
            enable_global_hotkeys=False,
        )
        assert controller.get_state()["backend"]["is_simulation"]
        server = WebUIServer(controller)
        server.start()
        result: dict = {}

        content = WebKit2.UserContentManager()
        content.add_script(
            WebKit2.UserScript.new(
                COLLECT_ERRORS,
                WebKit2.UserContentInjectedFrames.TOP_FRAME,
                WebKit2.UserScriptInjectionTime.START,
                None,
                None,
            )
        )
        view = WebKit2.WebView.new_with_user_content_manager(content)
        view.get_settings().set_hardware_acceleration_policy(
            WebKit2.HardwareAccelerationPolicy.NEVER  # as in the app; offscreen has no GL
        )
        view.set_size_request(width, height)
        window = Gtk.OffscreenWindow()
        window.set_default_size(width, height)
        window.add(view)
        window.show_all()

        def finished(_view, task) -> None:
            try:
                value = view.call_async_javascript_function_finish(task)
                result.update(json.loads(value.to_string()))
            except GLib.Error as exc:
                result["failure"] = exc.message
            Gtk.main_quit()

        def loaded(_view, event) -> None:
            if event == WebKit2.LoadEvent.FINISHED:
                view.call_async_javascript_function(
                    SCENARIO, -1, None, None, None, None, finished
                )

        def timed_out() -> bool:
            result["failure"] = "driver timeout"
            Gtk.main_quit()
            return False

        view.connect("load-changed", loaded)
        GLib.timeout_add_seconds(40, timed_out)
        view.load_uri(server.url)
        try:
            Gtk.main()
        finally:
            window.destroy()
            controller.shutdown()
            server.stop()
        return result


if __name__ == "__main__":
    if not Gtk.init_check(None)[0]:
        sys.exit(SKIP)
    print(json.dumps(run(int(sys.argv[1]), int(sys.argv[2]))))
