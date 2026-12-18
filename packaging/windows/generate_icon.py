#!/usr/bin/env python3
"""Deterministically generate multi-resolution WordCheck Windows .ico and .png icons.

Uses only the Python standard library (struct, zlib, math) with 4x supersampling
for crisp anti-aliased rendering across all Windows shell/tray icon sizes.
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ICON_SIZES: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)
ASSETS_DIR = Path(__file__).resolve().parent / "assets"


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _dist_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    if denom <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = _clamp(((px - ax) * dx + (py - ay) * dy) / denom)
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _sdf_rounded_box(px: float, py: float, cx: float, cy: float, hx: float, hy: float, r: float) -> float:
    qx = abs(px - cx) - (hx - r)
    qy = abs(py - cy) - (hy - r)
    outside = math.hypot(max(qx, 0.0), max(qy, 0.0))
    inside = min(max(qx, qy), 0.0)
    return outside + inside - r


def _blend(dst: tuple[float, float, float, float], src: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    sr, sg, sb, sa = src
    dr, dg, db, da = dst
    out_a = sa + da * (1.0 - sa)
    if out_a <= 1e-9:
        return (0.0, 0.0, 0.0, 0.0)
    r = (sr * sa + dr * da * (1.0 - sa)) / out_a
    g = (sg * sa + dg * da * (1.0 - sa)) / out_a
    b = (sb * sa + db * da * (1.0 - sa)) / out_a
    return (r, g, b, out_a)


def _sample_pixel(nx: float, ny: float) -> tuple[float, float, float, float]:
    """Evaluate RGBA color in [0, 1] at normalized coordinate (nx, ny) in [0, 1]."""
    color = (0.0, 0.0, 0.0, 0.0)

    # 1. Rounded-square deep blue-indigo badge with subtle diagonal gradient
    badge_d = _sdf_rounded_box(nx, ny, 0.5, 0.5, 0.455, 0.455, 0.20)
    if badge_d <= 0.0:
        t = _clamp(0.42 * nx + 0.58 * ny)
        # #1E3A8A -> #2563EB -> #0EA5E9 accent gradient
        r = 0.115 + 0.065 * t
        g = 0.255 + 0.235 * t
        b = 0.620 + 0.305 * t
        color = (r, g, b, 1.0)
        # Subtle top-left inner highlight rim
        if -0.025 < badge_d <= 0.0 and (nx + ny) < 1.05:
            color = _blend(color, (1.0, 1.0, 1.0, 0.16))

    # 2. Clean white technical document page with folded top-right corner
    doc_d = _sdf_rounded_box(nx, ny, 0.455, 0.495, 0.245, 0.315, 0.055)
    # Fold cut plane in top-right corner: diagonal from (0.56, 0.18) to (0.70, 0.32)
    fold_cut = (nx - 0.56) > (ny - 0.18)
    if doc_d <= 0.0 and not fold_cut:
        color = _blend(color, (0.975, 0.985, 1.0, 0.98))
        # Subtle horizontal report text lines inside page
        for ly, rx_end in ((0.39, 0.56), (0.49, 0.61), (0.59, 0.52)):
            line_d = _sdf_rounded_box(nx, ny, (0.28 + rx_end) * 0.5, ly, (rx_end - 0.28) * 0.5, 0.024, 0.014)
            if line_d <= 0.0:
                color = _blend(color, (0.58, 0.67, 0.82, 0.92))

    # Dog-ear triangle flush on document top-right corner
    if 0.56 <= nx <= 0.70 and 0.18 <= ny <= 0.32 and not fold_cut:
        color = _blend(color, (0.79, 0.86, 0.97, 0.98))

    # 3. Emerald verification circle badge (bottom-right) with crisp white checkmark
    check_cx, check_cy, check_r = 0.695, 0.685, 0.215
    cd = math.hypot(nx - check_cx, ny - check_cy)
    if cd <= check_r + 0.024:
        # Outer contrast ring
        if cd > check_r:
            color = _blend(color, (0.12, 0.27, 0.66, 0.92))
        else:
            # #059669 -> #10B981 emerald gradient
            ct = _clamp((ny - (check_cy - check_r)) / (2.0 * check_r))
            color = _blend(color, (0.04 + 0.03 * ct, 0.60 + 0.14 * ct, 0.42 + 0.10 * ct, 1.0))

    # Crisp white checkmark stroke inside emerald circle
    d1 = _dist_segment(nx, ny, 0.595, 0.690, 0.665, 0.760)
    d2 = _dist_segment(nx, ny, 0.665, 0.760, 0.800, 0.610)
    if min(d1, d2) <= 0.038:
        color = _blend(color, (1.0, 1.0, 1.0, 1.0))

    return color


def render_png(size: int, *, supersample: int = 4) -> bytes:
    """Render an RGBA PNG byte string of `size x size` pixels."""
    ss = max(1, supersample)
    inv_ss2 = 1.0 / (ss * ss)
    rows: list[bytes] = []

    for y in range(size):
        row = bytearray(1 + size * 4)
        row[0] = 0  # PNG filter type None
        for x in range(size):
            ar = ag = ab = aa = 0.0
            for sy in range(ss):
                ny = (y + (sy + 0.5) / ss) / size
                for sx in range(ss):
                    nx = (x + (sx + 0.5) / ss) / size
                    r, g, b, a = _sample_pixel(nx, ny)
                    ar += r * a
                    ag += g * a
                    ab += b * a
                    aa += a
            aa *= inv_ss2
            if aa > 1e-6:
                r_out = int(round(_clamp(ar * inv_ss2 / aa) * 255))
                g_out = int(round(_clamp(ag * inv_ss2 / aa) * 255))
                b_out = int(round(_clamp(ab * inv_ss2 / aa) * 255))
                a_out = int(round(_clamp(aa) * 255))
            else:
                r_out = g_out = b_out = a_out = 0
            offset = 1 + x * 4
            row[offset] = r_out
            row[offset + 1] = g_out
            row[offset + 2] = b_out
            row[offset + 3] = a_out
        rows.append(bytes(row))

    raw = b"".join(rows)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(raw, level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def build_ico(png_frames: list[tuple[int, bytes]]) -> bytes:
    """Pack multiple RGBA PNG images into a standard Windows multi-size .ico container."""
    count = len(png_frames)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries: list[bytes] = []
    blobs: list[bytes] = []

    for size, png_data in png_frames:
        dim_byte = 0 if size >= 256 else size
        entry = struct.pack(
            "<BBBBHHII",
            dim_byte,
            dim_byte,
            0,
            0,
            1,
            32,
            len(png_data),
            offset,
        )
        entries.append(entry)
        blobs.append(png_data)
        offset += len(png_data)

    return header + b"".join(entries) + b"".join(blobs)


def generate_assets(out_dir: Path = ASSETS_DIR) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    frames: list[tuple[int, bytes]] = []
    png_256 = b""
    for size in ICON_SIZES:
        ss = 4 if size <= 64 else 2
        png_bytes = render_png(size, supersample=ss)
        frames.append((size, png_bytes))
        if size == 256:
            png_256 = png_bytes

    ico_path = out_dir / "wordcheck.ico"
    png_path = out_dir / "wordcheck.png"
    ico_path.write_bytes(build_ico(frames))
    png_path.write_bytes(png_256)
    return ico_path, png_path


def main() -> int:
    ico_path, png_path = generate_assets()
    print(f"Generated {ico_path} ({ico_path.stat().st_size} bytes)")
    print(f"Generated {png_path} ({png_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
