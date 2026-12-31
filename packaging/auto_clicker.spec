# PyInstaller spec. Run from the repository root:
#
#     pyinstaller --clean --noconfirm packaging/auto_clicker.spec
#
# Windows -> dist/AutoClicker-Windows.exe   (single portable file)
# macOS   -> dist/AutoClicker.app
# Linux   -> dist/auto-clicker              (uses the system's GTK; prefer the .deb)
#
# AC_VERSION (e.g. "v2.0.0") overrides the version from pyproject.toml.

import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(SPECPATH).parent
PACKAGING = ROOT / "packaging"
WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"

with open(ROOT / "pyproject.toml", "rb") as f:
    VERSION = tomllib.load(f)["project"]["version"]
VERSION = (os.environ.get("AC_VERSION") or VERSION).removeprefix("v")

hiddenimports = []
excludes = []
if WINDOWS or MACOS:
    # Fail now rather than ship an app that cannot open its own window or picker.
    import tkinter  # noqa: F401
    import webview  # noqa: F401

    hiddenimports += ["auto_clicker.picker_tk", "tkinter"]
    hiddenimports += (
        ["webview.platforms.winforms", "webview.platforms.edgechromium", "clr"]
        if WINDOWS
        else ["webview.platforms.cocoa"]
    )
    excludes += ["auto_clicker.ui", "gi", "evdev"]  # Linux only
else:
    hiddenimports += ["auto_clicker.ui.overlay_cli", "auto_clicker.ui.window", "evdev"]

a = Analysis(
    [str(PACKAGING / "launch.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "auto_clicker" / "webui" / "static"), "auto_clicker/webui/static")],
    hiddenimports=hiddenimports,
    excludes=excludes,
)
pyz = PYZ(a.pure)

if MACOS:
    exe = EXE(
        pyz,
        a.scripts,
        exclude_binaries=True,
        name="AutoClicker",
        console=False,
        upx=False,
    )
    collected = COLLECT(exe, a.binaries, a.datas, name="AutoClicker", upx=False)
    app = BUNDLE(
        collected,
        name="AutoClicker.app",
        icon=str(PACKAGING / "icon.icns"),
        bundle_identifier="io.github.nguyennhuthuat.autoclicker",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "Auto-Clicker",
            "NSHighResolutionCapable": True,
            "NSAppleEventsUsageDescription": (
                "Auto-Clicker cần quyền này để điều khiển chuột theo yêu cầu của bạn."
            ),
            "NSAccessibilityUsageDescription": (
                "Auto-Clicker cần quyền Trợ năng để di chuyển, click chuột "
                "và nhận phím tắt F6/F7/F8."
            ),
            # The UI is served from 127.0.0.1 over plain HTTP.
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
            # App Nap would slow the click timer down whenever the window is hidden.
            "LSAppNapIsDisabled": True,
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        name="AutoClicker-Windows" if WINDOWS else "auto-clicker",
        console=not WINDOWS,
        icon=str(PACKAGING / "icon.ico") if WINDOWS else None,
        upx=False,  # packed executables trigger more antivirus false positives
    )
