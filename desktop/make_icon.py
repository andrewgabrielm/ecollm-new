"""Render the UI logo (frontend/public/icon.svg) to desktop/ecolm.ico.

The logo is simple geometry, so it is rasterised here directly (4x4
supersampling) instead of adding an image library dependency:
a #155e45 rounded square (rx 9 on a 32-unit grid) with a white "E"
stroke 3 units wide with round caps:
    M23 9 H13 a6 6 0 0 0 0 12 h10    and    M11 15 h10

Run: .venv\\Scripts\\python desktop\\make_icon.py
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

SIZES = (16, 24, 32, 48, 64, 128, 256)
GREEN = (0x15, 0x5E, 0x45)
WHITE = (0xFF, 0xFF, 0xFF)
SEGMENTS = (((23, 9), (13, 9)), ((13, 21), (23, 21)), ((11, 15), (21, 15)))
ARC_CENTRE, ARC_RADIUS = (13.0, 15.0), 6.0
HALF_STROKE = 1.5
SAMPLES = 4


def _segment_distance(px: float, py: float, a: tuple[int, int], b: tuple[int, int]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _inside_rounded_square(x: float, y: float, radius: float = 9.0) -> bool:
    if not (0 <= x <= 32 and 0 <= y <= 32):
        return False
    cx = min(max(x, radius), 32 - radius)
    cy = min(max(y, radius), 32 - radius)
    return math.hypot(x - cx, y - cy) <= radius


def _on_stroke(x: float, y: float) -> bool:
    if any(_segment_distance(x, y, a, b) <= HALF_STROKE for a, b in SEGMENTS):
        return True
    cx, cy = ARC_CENTRE
    return x <= cx and abs(math.hypot(x - cx, y - cy) - ARC_RADIUS) <= HALF_STROKE


def render(size: int) -> bytes:
    """Return RGBA rows for one square icon size."""
    scale = 32 / size
    rows = bytearray()
    for row in range(size):
        rows.append(0)  # PNG filter: none
        for column in range(size):
            coverage = white = 0
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    x = (column + (sx + 0.5) / SAMPLES) * scale
                    y = (row + (sy + 0.5) / SAMPLES) * scale
                    if _inside_rounded_square(x, y):
                        coverage += 1
                        white += _on_stroke(x, y)
            total = SAMPLES * SAMPLES
            if coverage == 0:
                rows += bytes(4)
                continue
            mix = white / coverage
            rgb = (round(g + (w - g) * mix) for g, w in zip(GREEN, WHITE, strict=True))
            rows += bytes((*rgb, round(255 * coverage / total)))
    return bytes(rows)


def png(size: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(render(size), 9))
        + chunk(b"IEND", b"")
    )


def ico(sizes: tuple[int, ...] = SIZES) -> bytes:
    images = [png(size) for size in sizes]
    directory = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for size, image in zip(sizes, images, strict=True):
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    return directory + entries + b"".join(images)


if __name__ == "__main__":
    target = Path(__file__).with_name("ecolm.ico")
    target.write_bytes(ico())
    print(f"Wrote {target}")
