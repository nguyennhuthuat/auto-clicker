"""Standalone Tkinter screen-picker process for Windows and macOS.

Speaks the same newline-delimited JSON as the GTK4 overlay used on Linux:

    {"type": "point", "x": 123, "y": 456}
    {"type": "region", "x1": 1, "y1": 2, "x2": 3, "y2": 4}

Coordinates are global: physical pixels on Windows, points on macOS.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from collections.abc import Callable

from .input_backend import enable_windows_dpi_awareness, get_cursor_position
from .models import SavedPoint, ScreenGeometry

MIN_REGION_PX = 10

BANNERS = {
    "point": "Click trái để lưu vị trí • Giữ Shift + Click để thêm nhiều điểm • "
    "Esc hoặc Chuột phải để đóng",
    "region": "Kéo giữ chuột trái để khoanh vùng chọn ngẫu nhiên • "
    "Esc hoặc Chuột phải để hủy",
}

BACKDROP = "#0B0F17"
KEY_COLOR = "#010203"  # made transparent on Windows
PILL = "#0F172A"
TEXT = "#F5FAFF"
ACCENT = "#3B82F6"
CROSSHAIR = "#61BFFF"
PIN = "#10B981"
MUTED = "#64748B"


def emit(event: dict) -> None:
    data = (json.dumps(event) + "\n").encode("ascii")
    if sys.stdout is not None:
        sys.stdout.buffer.write(data)
        sys.stdout.flush()
    else:  # windowed builds may have no sys.stdout even when it is redirected to a pipe
        os.write(1, data)


class PickerSession:
    """Picking rules, independent of any toolkit. Takes global coordinates.

    ``press``, ``release`` and ``confirm`` return True once the overlay should close.
    """

    def __init__(
        self,
        mode: str,
        screen: ScreenGeometry,
        points: list[SavedPoint],
        on_event: Callable[[dict], None] = emit,
    ) -> None:
        self.mode = mode
        self.screen = screen
        self.points = list(points)
        self.drag_start: tuple[int, int] | None = None
        self._emit = on_event

    def clamp(self, x: float, y: float) -> tuple[int, int]:
        cx, cy = self.screen.clamp(x, y)
        return int(round(cx)), int(round(cy))

    def press(self, x: float, y: float, keep_open: bool = False) -> bool:
        if self.mode == "region":
            self.drag_start = self.clamp(x, y)
            return False
        px, py = self.clamp(x, y)
        self.points.append(SavedPoint(px, py))
        self._emit({"type": "point", "x": px, "y": py})
        return not keep_open

    def release(self, x: float, y: float) -> bool:
        if self.drag_start is None:
            return False
        x1, y1 = self.drag_start
        x2, y2 = self.clamp(x, y)
        self.drag_start = None
        if abs(x2 - x1) < MIN_REGION_PX or abs(y2 - y1) < MIN_REGION_PX:
            return False  # a stray click: let the user try again
        self._emit(
            {
                "type": "region",
                "x1": min(x1, x2),
                "y1": min(y1, y2),
                "x2": max(x1, x2),
                "y2": max(y1, y2),
            }
        )
        return True

    def confirm(self, x: float, y: float) -> bool:
        """Enter or Space: pick the point under the cursor."""
        return self.mode != "region" and self.press(x, y)


class PickerOverlay:
    """Borderless translucent window covering every monitor."""

    def __init__(self, session: PickerSession) -> None:
        import tkinter as tk

        self._session = session
        self._screen = session.screen
        self._shift = 0x0001
        self._redraw_pending = False

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Chọn vị trí chuột")
        self._setup_window(self.root)
        windows = [self.root]
        if self.root.tk.call("tk", "windowingsystem") == "win32":
            # A dimmed backdrop catches the mouse; the drawing sits in its own window
            # above it, where everything but the drawing is fully transparent. It is
            # owned by the backdrop, so clicking the backdrop cannot cover it.
            self.root.attributes("-alpha", 0.22)
            layer = tk.Toplevel(self.root)
            layer.withdraw()
            self._setup_window(layer)
            layer.transient(self.root)
            # Any other color here would cover the screen until the canvas is painted.
            layer.configure(background=KEY_COLOR)
            layer.attributes("-transparentcolor", KEY_COLOR)
            windows.append(layer)
        else:
            self.root.attributes("-alpha", 0.24)
            layer = self.root
        self._canvas = tk.Canvas(
            layer,
            background=KEY_COLOR if layer is not self.root else BACKDROP,
            highlightthickness=0,
            cursor="crosshair",
        )
        self._canvas.pack(fill="both", expand=True)

        for window in windows:
            window.bind("<Motion>", self._on_motion)
            window.bind("<ButtonPress-1>", self._on_press)
            window.bind("<ButtonRelease-1>", self._on_release)
            for button in (2, 3):  # the right button is 2 on older macOS builds of Tk
                window.bind(f"<ButtonPress-{button}>", lambda _e: self.close())
            window.bind("<Escape>", lambda _e: self.close())
            for key in ("<Return>", "<KP_Enter>", "<space>"):
                window.bind(key, self._on_confirm)
            window.deiconify()
        layer.lift()
        self.root.update_idletasks()
        self.root.focus_force()

        self._cursor = self._pointer()
        self._draw()

    def _pointer(self, event=None) -> tuple[float, float]:
        """Global pointer position.

        On Windows this asks the same API as F7, whatever Tk makes of display scaling.
        """
        position = get_cursor_position() if sys.platform == "win32" else None
        if position is not None:
            return position
        return self.root.winfo_pointerxy() if event is None else (event.x_root, event.y_root)

    def _setup_window(self, window) -> None:
        screen = self._screen
        window.overrideredirect(True)
        window.configure(background=BACKDROP, cursor="crosshair")
        # "+-1920" is how Tk spells an offset left of the primary monitor.
        window.geometry(f"{screen.width}x{screen.height}+{screen.x}+{screen.y}")
        window.attributes("-topmost", True)

    def run(self) -> None:
        self.root.mainloop()

    def close(self) -> None:
        self.root.destroy()

    def close_when(self, stopped: threading.Event) -> None:
        """Tk is single-threaded, so poll for a request made by another thread."""
        if stopped.is_set():
            self.close()
        else:
            self.root.after(50, self.close_when, stopped)

    # ------------------------------------------------------------------
    # Input
    # ------------------------------------------------------------------
    def _on_motion(self, event) -> None:
        self._cursor = self._pointer(event)
        if not self._redraw_pending:
            self._redraw_pending = True
            self.root.after_idle(self._draw)

    def _on_press(self, event) -> None:
        self._cursor = self._pointer(event)
        if self._session.press(*self._cursor, keep_open=bool(event.state & self._shift)):
            self.close()
        else:
            self._draw()

    def _on_release(self, event) -> None:
        self._cursor = self._pointer(event)
        if self._session.release(*self._cursor):
            self.close()
        else:
            self._draw()

    def _on_confirm(self, _event) -> None:
        if self._session.confirm(*self._pointer()):
            self.close()

    # ------------------------------------------------------------------
    # Drawing
    # ------------------------------------------------------------------
    def _to_canvas(self, x: float, y: float) -> tuple[float, float]:
        return x - self._screen.x, y - self._screen.y

    def _draw(self) -> None:
        self._redraw_pending = False
        canvas = self._canvas
        canvas.delete("all")
        width, height = self._screen.width, self._screen.height

        for number, point in enumerate(self._session.points, start=1):
            x, y = self._to_canvas(point.x, point.y)
            canvas.create_oval(x - 11, y - 11, x + 11, y + 11, fill=PIN, outline=TEXT, width=2)
            canvas.create_text(x, y, text=str(number), fill=TEXT, font=("TkDefaultFont", 8, "bold"))

        cx, cy = self._to_canvas(*self._cursor)
        if self._session.drag_start is not None:
            x1, y1 = self._to_canvas(*self._session.drag_start)
            x2, y2 = self._to_canvas(*self._session.clamp(*self._cursor))
            canvas.create_rectangle(
                x1, y1, x2, y2, outline=ACCENT, width=3, fill=ACCENT, stipple="gray25"
            )
            size = f"{int(abs(x2 - x1))} × {int(abs(y2 - y1))} px"
            self._draw_pill((x1 + x2) / 2, max(36, min(y1, y2) - 22), size)

        canvas.create_line(cx, 0, cx, height, fill=CROSSHAIR, dash=(5, 5))
        canvas.create_line(0, cy, width, cy, fill=CROSSHAIR, dash=(5, 5))
        canvas.create_oval(cx - 10, cy - 10, cx + 10, cy + 10, outline=TEXT, width=2)

        px, py = self._session.clamp(*self._cursor)
        self._draw_pill(
            cx + 100 if cx < width - 210 else cx - 100,
            cy + 36 if cy < height - 80 else cy - 36,
            f"X: {px}   Y: {py}",
        )

        # Centered on the primary monitor: the middle of all of them may be a bezel.
        bx, by = self._to_canvas(self.root.winfo_screenwidth() / 2, 48)
        self._draw_pill(bx, by, BANNERS[self._session.mode], accent=True)

    def _draw_pill(self, x: float, y: float, text: str, accent: bool = False) -> None:
        canvas = self._canvas
        font = ("TkDefaultFont", 11 if accent else 10, "bold" if accent else "normal")
        label = canvas.create_text(x, y, text=text, fill=TEXT, font=font)
        left, top, right, bottom = canvas.bbox(label)
        radius = (bottom - top) / 2 + (8 if accent else 5)
        # Thick round-capped lines make a pill: the outline first, then the body over it.
        for extra, color in ((3, ACCENT if accent else MUTED), (0, PILL)):
            canvas.create_line(
                left, y, right, y, width=2 * radius + extra, capstyle="round", fill=color
            )
        canvas.tag_raise(label)


def _watch_stdin(stopped: threading.Event) -> None:
    try:
        while os.read(0, 1024):
            pass
    except OSError:
        return  # no usable stdin: the user can still close the overlay
    stopped.set()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="auto_clicker.picker_tk")
    parser.add_argument("--mode", choices=("point", "region"), default="point")
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    parser.add_argument("--x", type=int, default=0)
    parser.add_argument("--y", type=int, default=0)
    parser.add_argument("--points-json", default="[]")
    parser.add_argument(
        "--exit-with-stdin", action="store_true", help="close once stdin reaches end of file"
    )
    return parser


def parse_points(raw: str) -> list[SavedPoint]:
    try:
        return [SavedPoint.from_dict(item) for item in json.loads(raw) if isinstance(item, dict)]
    except (ValueError, TypeError):
        return []


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    enable_windows_dpi_awareness()
    screen = ScreenGeometry(x=args.x, y=args.y, width=args.width, height=args.height)
    overlay = PickerOverlay(PickerSession(args.mode, screen, parse_points(args.points_json)))
    if args.exit_with_stdin:
        stopped = threading.Event()
        threading.Thread(target=_watch_stdin, args=(stopped,), daemon=True).start()
        overlay.close_when(stopped)
    overlay.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
