"""CLI entry point for launching Auto-Clicker GUI."""

from __future__ import annotations

import os
import sys


def main(argv: list[str] | None = None) -> int:
    # Prefer GTK4's OpenGL renderer by default on Wayland to avoid Vulkan
    # VK_SUBOPTIMAL_KHR swapchain resize warnings while keeping smooth GPU rendering.
    os.environ.setdefault("GSK_RENDERER", "gl")

    from .ui.window import AutoClickerApp

    app = AutoClickerApp()
    return app.run(argv if argv is not None else sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

