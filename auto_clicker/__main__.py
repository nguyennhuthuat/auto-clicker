"""CLI entry point for launching Auto-Clicker."""

from __future__ import annotations

import argparse
import os
import sys


def _port(value: str) -> int:
    port = int(value)
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("cổng phải nằm trong khoảng 0–65535")
    return port


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="auto-clicker", description="Auto-Clicker")
    host = parser.add_mutually_exclusive_group()
    host.add_argument("--gtk", action="store_true", help="mở giao diện GTK4 cũ")
    host.add_argument("--browser", action="store_true", help="mở giao diện trong trình duyệt")
    host.add_argument(
        "--no-window", action="store_true", help="chỉ chạy máy chủ cục bộ và in URL ra stdout"
    )
    parser.add_argument(
        "--port", type=_port, default=0, help="cổng trên 127.0.0.1 (mặc định: tự chọn)"
    )
    return parser


def run_legacy_gtk() -> int:
    # Prefer GTK4's OpenGL renderer by default on Wayland to avoid Vulkan
    # VK_SUBOPTIMAL_KHR swapchain resize warnings while keeping smooth GPU rendering.
    os.environ.setdefault("GSK_RENDERER", "gl")

    from .ui.window import AutoClickerApp

    return AutoClickerApp().run(sys.argv[:1])


def run_internal_picker(argv: list[str]) -> int:
    """Act as the screen overlay helper (see ``picker._overlay_command``)."""
    if sys.platform in ("win32", "darwin"):
        from .picker_tk import main as picker_main
    else:
        from .ui.overlay_cli import main as picker_main
    return picker_main(argv)


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32":
        # Before anything else: importing pywebview or Tkinter may settle for less, and
        # Windows only accepts the first choice a process makes.
        from .input_backend import enable_windows_dpi_awareness

        enable_windows_dpi_awareness()

    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--internal-picker"]:
        return run_internal_picker(argv[1:])

    args = build_parser().parse_args(argv)
    if args.gtk:
        return run_legacy_gtk()

    from .webui.launcher import launch_webui

    return launch_webui(prefer_browser=args.browser, port=args.port, headless=args.no_window)


if __name__ == "__main__":
    raise SystemExit(main())
