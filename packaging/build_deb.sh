#!/usr/bin/env bash
# Builds auto-clicker_<version>_all.deb. Needs only dpkg-deb.
# Usage: packaging/build_deb.sh [output folder, default: dist]
# AC_VERSION (e.g. "v2.0.0") overrides the version from pyproject.toml.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUTPUT="$(realpath -m "${1:-$ROOT/dist}")"
cd "$ROOT"

VERSION="${AC_VERSION:-$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)}"
VERSION="${VERSION#v}"
if [[ ! "$VERSION" =~ ^[0-9][0-9A-Za-z.+~-]*$ ]]; then
  echo "Phiên bản không hợp lệ: '$VERSION'" >&2
  exit 1
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
LIB="$STAGE/usr/lib/auto-clicker"

mkdir -p "$LIB" "$STAGE/DEBIAN" "$STAGE/usr/bin"
cp -r auto_clicker "$LIB/"
find "$LIB" -name __pycache__ -type d -prune -exec rm -rf {} +
cp packaging/launch.py "$LIB/launch.py"
install -Dm644 packaging/icon.png "$STAGE/usr/share/icons/hicolor/256x256/apps/auto-clicker.png"

cat > "$STAGE/usr/bin/auto-clicker" <<'EOF'
#!/bin/sh
export GSK_RENDERER="${GSK_RENDERER:-gl}"
exec /usr/bin/python3 /usr/lib/auto-clicker/launch.py "$@"
EOF

mkdir -p "$STAGE/usr/share/applications"
cat > "$STAGE/usr/share/applications/auto-clicker.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=Auto-Clicker
Comment=Tự động di chuyển và click chuột tự nhiên
Exec=auto-clicker
Icon=auto-clicker
Terminal=false
Categories=Utility;
Keywords=click;mouse;chuột;tự động;
StartupWMClass=auto-clicker
EOF

mkdir -p "$STAGE/etc/udev/rules.d"
cat > "$STAGE/etc/udev/rules.d/99-auto-clicker-uinput.rules" <<'EOF'
# Lets members of the "input" group create the virtual mouse used by Auto-Clicker.
KERNEL=="uinput", SUBSYSTEM=="misc", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"
EOF
echo "/etc/udev/rules.d/99-auto-clicker-uinput.rules" > "$STAGE/DEBIAN/conffiles"

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = "configure" ]; then
  if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules || true
    udevadm trigger --name-match=uinput || true
  fi
  # Joining "input" lets every program of that user read the keyboard, so the user decides.
  echo "Auto-Clicker: để click thật và dùng phím tắt toàn cục, hãy chạy lệnh sau"
  echo "rồi đăng xuất và đăng nhập lại:"
  echo "    sudo usermod -aG input \$USER"
fi
EOF

# Permissions must not depend on the builder's umask.
find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE" -type f -exec chmod 644 {} +
chmod 755 "$STAGE/usr/bin/auto-clicker" "$STAGE/DEBIAN/postinst"

cat > "$STAGE/DEBIAN/control" <<EOF
Package: auto-clicker
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Installed-Size: $(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)
Depends: python3 (>= 3.10), python3-evdev, python3-gi, python3-gi-cairo, gir1.2-gtk-3.0, gir1.2-webkit2-4.1, gir1.2-gtk-4.0 (>= 4.12), gir1.2-adw-1
Recommends: xwayland
Maintainer: nguyennhuthuat <nguyennhuthuat@users.noreply.github.com>
Homepage: https://github.com/nguyennhuthuat/auto-clicker
Description: Auto-Clicker với di chuyển chuột tự nhiên
 Lưu vị trí, di chuyển chuột theo đường cong tự nhiên, click trái,
 đếm giờ và lặp liên tục. Hỗ trợ cả Wayland và X11.
EOF
chmod 644 "$STAGE/DEBIAN/control"

mkdir -p "$OUTPUT"
dpkg-deb --root-owner-group --build "$STAGE" "$OUTPUT/auto-clicker_${VERSION}_all.deb"
