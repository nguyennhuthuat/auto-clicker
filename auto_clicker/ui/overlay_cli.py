"""Standalone GTK4 screen-picker process.

The Web UI window may run on GTK3 + WebKit2, which cannot share a process with
GTK4, so the overlay runs here and reports newline-delimited JSON on stdout:

    {"type": "point", "x": 123, "y": 456}
    {"type": "region", "x1": 1, "y1": 2, "x2": 3, "y2": 4}

``--mode geometry`` shows nothing and prints the logical desktop bounds, so the
main process can use the same coordinate space as the overlay without GTK4:

    {"type": "geometry", "x": 0, "y": 0, "width": 1536, "height": 960, "scale": 2.0}
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from ..models import SavedPoint, ScreenGeometry


def emit(event: dict) -> None:
    print(json.dumps(event), flush=True)


def parse_points(raw: str) -> list[SavedPoint]:
    try:
        data = json.loads(raw)
        return [SavedPoint.from_dict(item) for item in data if isinstance(item, dict)]
    except (ValueError, TypeError):
        return []


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="auto_clicker.ui.overlay_cli")
    parser.add_argument(
        "--mode", choices=("point", "quick_capture", "region", "geometry"), default="point"
    )
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--x", type=int, default=0)
    parser.add_argument("--y", type=int, default=0)
    parser.add_argument("--points-json", default="[]")
    return parser


def print_geometry() -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, Gtk

    if not Gtk.init_check() or Gdk.Display.get_default() is None:
        return 1

    from .window import detect_gdk_screen_geometry

    geo = detect_gdk_screen_geometry()
    emit(
        {
            "type": "geometry",
            "x": geo.x,
            "y": geo.y,
            "width": geo.width,
            "height": geo.height,
            "scale": geo.scale,
        }
    )
    return 0


def run_overlay(args: argparse.Namespace) -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, Gtk

    from .overlay import ScreenPickerOverlay
    from .styles import APP_CSS

    screen = ScreenGeometry(x=args.x, y=args.y, width=args.width, height=args.height)
    app = Adw.Application(
        application_id="io.github.autoclicker.Picker",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )

    def on_activate(_app: Adw.Application) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_string(APP_CSS)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        overlay = ScreenPickerOverlay(
            parent=None,
            screen=screen,
            existing_points=parse_points(args.points_json),
            mode=args.mode,
            on_point_picked=lambda x, y: emit({"type": "point", "x": x, "y": y}),
            on_region_picked=lambda x1, y1, x2, y2: emit(
                {"type": "region", "x1": x1, "y1": y1, "x2": x2, "y2": y2}
            ),
            on_closed=app.quit,
        )
        overlay.set_application(app)
        overlay.launch()

    app.connect("activate", on_activate)
    return app.run([])


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("GSK_RENDERER", "gl")
    args = build_parser().parse_args(argv)
    if args.mode == "geometry":
        return print_geometry()
    return run_overlay(args)


if __name__ == "__main__":
    sys.exit(main())
