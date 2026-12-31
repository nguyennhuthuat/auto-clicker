#!/usr/bin/env python3
"""Draws the app icon and writes icon.png, icon.ico and icon.icns next to this file.

Standard library only. The mark is the one in auto_clicker/webui/static/icon.svg (a
target with a cursor, on a 32-unit grid) placed on a dark rounded tile. Edges are
anti-aliased from each shape's signed distance, so every size is drawn, not resized.
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

GRID = 32.0
TILE_TOP, TILE_BOTTOM = (30, 41, 66), (11, 15, 23)
RING = (129, 140, 248)
CURSOR = (16, 185, 129)
CURSOR_EDGE = (236, 253, 245)

CENTER = (13.0, 13.0)
TICKS = (((13, 1), (13, 6)), ((13, 20), (13, 25)), ((1, 13), (6, 13)))
ARROW = ((13, 13), (18.5, 29), (21.9, 21.9), (29, 18.5))

ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICNS_TYPES = ((b"ic07", 128), (b"ic08", 256), (b"ic09", 512))


def segment_distance(x, y, a, b) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(x - a[0] - t * dx, y - a[1] - t * dy)


def polygon_distance(x, y, points) -> float:
    """Signed distance: negative inside."""
    inside = False
    nearest = math.inf
    for a, b in zip(points, points[1:] + points[:1]):
        nearest = min(nearest, segment_distance(x, y, a, b))
        if (a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]:
            inside = not inside
    return -nearest if inside else nearest


def rounded_square_distance(x, y, half, radius) -> float:
    qx, qy = abs(x) - half + radius, abs(y) - half + radius
    return math.hypot(max(qx, 0), max(qy, 0)) + min(max(qx, qy), 0) - radius


def render(size: int) -> bytes:
    """Return ``size`` × ``size`` straight-alpha RGBA pixels."""
    unit = size / GRID  # output pixels per grid unit
    mark = 0.80  # the mark's scale inside the tile
    # Hairlines vanish at small sizes, so keep strokes at least about 1.6 px wide.
    stroke = max(2.6, 1.6 / (unit * mark))
    pixels = bytearray()
    for row in range(size):
        for column in range(size):
            x, y = (column + 0.5) / unit, (row + 0.5) / unit
            tile = rounded_square_distance(x - 16, y - 16, 15.5, 7.0)
            alpha = max(0.0, min(1.0, 0.5 - tile * unit))
            color = [a + (b - a) * y / GRID for a, b in zip(TILE_TOP, TILE_BOTTOM)]

            # The mark's own bounding box is 1..29; center it on the tile.
            mx, my = (x - 16) / mark + 15, (y - 16) / mark + 15
            ring = abs(math.dist((mx, my), CENTER) - 9)
            ring = min(ring, *(segment_distance(mx, my, a, b) for a, b in TICKS)) - stroke / 2
            arrow = polygon_distance(mx, my, ARROW)
            for distance, paint in ((ring, RING), (arrow - 1.1, CURSOR_EDGE), (arrow, CURSOR)):
                cover = max(0.0, min(1.0, 0.5 - distance * unit * mark))
                color = [c + (p - c) * cover for c, p in zip(color, paint)]
            pixels += bytes(round(c) for c in color) + bytes((round(alpha * 255),))
    return bytes(pixels)


def encode_png(size: int, rgba: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    stride = size * 4
    raw = b"".join(b"\0" + rgba[i : i + stride] for i in range(0, len(rgba), stride))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def encode_dib(size: int, rgba: bytes) -> bytes:
    """32-bit bitmap as stored in .ico files: bottom-up BGRA plus an (unused) AND mask."""
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    stride = size * 4
    body = bytearray()
    for start in range(len(rgba) - stride, -1, -stride):
        for i in range(start, start + stride, 4):
            red, green, blue, alpha = rgba[i : i + 4]
            body += bytes((blue, green, red, alpha))
    mask = bytes((size + 31) // 32 * 4 * size)
    return header + bytes(body) + mask


def encode_ico(images: dict[int, bytes]) -> bytes:
    offset = 6 + 16 * len(images)
    directory = struct.pack("<HHH", 0, 1, len(images))
    payload = b""
    for size, rgba in images.items():
        # Only the 256 px entry may safely be PNG; some shells expect bitmaps below that.
        data = encode_png(size, rgba) if size == 256 else encode_dib(size, rgba)
        directory += struct.pack(
            "<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset + len(payload)
        )
        payload += data
    return directory + payload


def encode_icns(images: dict[bytes, bytes]) -> bytes:
    body = b"".join(
        kind + struct.pack(">I", len(png) + 8) + png for kind, png in images.items()
    )
    return b"icns" + struct.pack(">I", len(body) + 8) + body


def main(folder: Path = Path(__file__).resolve().parent) -> None:
    images = {size: render(size) for size in (*ICO_SIZES, 512)}
    pngs = {size: encode_png(size, rgba) for size, rgba in images.items()}
    ico = encode_ico({size: images[size] for size in ICO_SIZES})
    icns = encode_icns({kind: pngs[size] for kind, size in ICNS_TYPES})
    for name, data in (("icon.png", pngs[256]), ("icon.ico", ico), ("icon.icns", icns)):
        (folder / name).write_bytes(data)
        print(f"{name}: {len(data)} bytes")


if __name__ == "__main__":
    main()
