"""Starts the local Web UI and hosts it in the best available window."""

from __future__ import annotations

import shutil
import signal
import subprocess
import sys
import threading
import time
import webbrowser

from ..controller import AutoClickerController
from ..picker import probe_screen_geometry
from .server import WebUIServer

TITLE = "Auto-Clicker"
WIDTH, HEIGHT = 1100, 720
MIN_WIDTH, MIN_HEIGHT = 920, 620
BACKGROUND = "#0B0F17"

APP_MODE_BROWSERS = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "microsoft-edge",
)


# Without a console there is no Ctrl+C, so the app quits by itself once its page is closed.
BROWSER_CONNECT_SEC = 120.0
BROWSER_GONE_SEC = 20.0


def _webview2_installed() -> bool:
    """Whether Windows has the Edge WebView2 runtime (documented registry check)."""
    import winreg

    client = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, prefix in (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node"),
        (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE"),
        (winreg.HKEY_CURRENT_USER, "SOFTWARE"),
    ):
        try:
            with winreg.OpenKey(root, f"{prefix}\\{client}") as key:
                if winreg.QueryValueEx(key, "pv")[0] not in ("", "0.0.0.0"):
                    return True
        except OSError:
            continue
    return False


def _run_pywebview(url: str) -> bool:
    """Host the UI in pywebview. Returns False if no window could be shown."""
    if sys.platform == "win32" and not _webview2_installed():
        return False  # pywebview would fall back to Internet Explorer, which cannot run the UI
    try:
        import webview
    except ImportError:
        return False

    shown = threading.Event()
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True  # preset export
        window = webview.create_window(
            TITLE,
            url,
            width=WIDTH,
            height=HEIGHT,
            min_size=(MIN_WIDTH, MIN_HEIGHT),
            background_color=BACKGROUND,
        )
        window.events.shown += shown.set
        webview.start()
    except Exception as exc:
        print(f"pywebview không khởi động được: {exc}", file=sys.stderr)
    return shown.is_set()


def _run_gtk3_webkit(url: str) -> bool:
    """Host the UI in a GTK3 + WebKit2GTK 4.1 window. Returns False if unavailable."""
    try:
        import gi

        gi.require_version("Gdk", "3.0")  # otherwise Gdk 4 loads first and breaks Gtk 3
        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import Gdk, GLib, Gtk, WebKit2
    except (ImportError, ValueError):
        return False
    if not Gtk.init_check(None)[0]:
        return False

    GLib.set_prgname("auto-clicker")
    Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)

    window = Gtk.Window(title=TITLE)
    window.set_default_size(WIDTH, HEIGHT)
    window.set_size_request(MIN_WIDTH, MIN_HEIGHT)
    window.set_icon_name("input-mouse")

    # Nothing worth keeping on disk: preferences live in the app's own config folder.
    context = WebKit2.WebContext.new_ephemeral()
    view = WebKit2.WebView.new_with_context(context)
    # WebKit aborts the whole process when it cannot create a GL context, and this
    # small UI does not need the GPU.
    view.get_settings().set_hardware_acceleration_policy(
        WebKit2.HardwareAccelerationPolicy.NEVER
    )
    background = Gdk.RGBA()
    background.parse(BACKGROUND)
    view.set_background_color(background)

    def on_context_menu(_view, _menu, _event, hit) -> bool:
        return not hit.context_is_editable()  # keep copy/paste inside text fields

    def on_decide_destination(download, suggested_name: str) -> bool:
        dialog = Gtk.FileChooserNative.new(
            "Xuất cấu hình", window, Gtk.FileChooserAction.SAVE, "Lưu", "Hủy"
        )
        dialog.set_do_overwrite_confirmation(True)
        dialog.set_current_name(suggested_name or "auto-clicker-preset.json")
        if dialog.run() == Gtk.ResponseType.ACCEPT:
            download.set_allow_overwrite(True)
            download.set_destination(dialog.get_uri())
        else:
            download.cancel()
        dialog.destroy()
        return True

    def on_download_started(_context, download) -> None:
        download.connect("decide-destination", on_decide_destination)

    def on_quit_signal() -> bool:
        window.destroy()
        return GLib.SOURCE_REMOVE

    view.connect("context-menu", on_context_menu)
    context.connect("download-started", on_download_started)
    window.connect("destroy", Gtk.main_quit)
    for signum in (signal.SIGINT, signal.SIGTERM):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, on_quit_signal)

    window.add(view)
    view.load_uri(url)
    window.show_all()
    Gtk.main()
    return True


def _open_in_browser(url: str) -> None:
    for name in APP_MODE_BROWSERS:
        binary = shutil.which(name)
        if binary is None:
            continue
        try:
            subprocess.Popen(
                [binary, f"--app={url}", f"--window-size={WIDTH},{HEIGHT}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        except OSError:
            continue
    webbrowser.open(url)


def _wait_for_exit_signal() -> None:
    done = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: done.set())
    while not done.wait(0.5):  # an endless wait would ignore Ctrl+C on Windows
        pass


def _wait_for_page_closed(controller: AutoClickerController) -> None:
    deadline = time.monotonic() + BROWSER_CONNECT_SEC
    while time.monotonic() < deadline:
        time.sleep(0.5)
        if controller.has_subscribers():
            deadline = time.monotonic() + BROWSER_GONE_SEC


def launch_webui(prefer_browser: bool = False, port: int = 0, headless: bool = False) -> int:
    """Run the app until its window closes (or Ctrl+C without a window)."""
    controller = AutoClickerController(screen=probe_screen_geometry())
    server: WebUIServer | None = None
    try:
        try:
            server = WebUIServer(controller, port=port)
        except OSError as exc:
            print(f"Không mở được cổng {port}: {exc}", file=sys.stderr)
            return 1
        server.start()

        if headless:
            print(server.url, flush=True)
            _wait_for_exit_signal()
            return 0

        if not prefer_browser and (_run_pywebview(server.url) or _run_gtk3_webkit(server.url)):
            return 0

        _open_in_browser(server.url)
        if getattr(sys, "frozen", False):
            _wait_for_page_closed(controller)
            return 0
        print(f"Auto-Clicker đang chạy tại {server.url} (nhấn Ctrl+C để thoát)", flush=True)
        _wait_for_exit_signal()
        return 0
    finally:
        # Stop the engine first so clicking ends immediately, then drop the UI streams.
        controller.shutdown()
        if server is not None:
            server.stop()
