"""Generate assets/livecue.ico for LiveCue EQ.

Pure standard library only (struct, zlib, os) so it runs under a stock system
Python with no third-party packages installed.

Design: a rounded green (#1D7A4D) tile carrying four vertical equalizer bars of
varying heights in off-white (#FBFAF7) and brand blue (#1B5FA8). Emitted as a
multi-size PNG-in-ICO (supported by Windows Vista+): 16, 32, 48, 64, 128, 256.

Run:
    py -3.14 assets/make_icon.py
"""

import struct
import zlib
import os

# Brand palette, as (R, G, B).
GREEN = (0x1D, 0x7A, 0x4D)
OFFWHITE = (0xFB, 0xFA, 0xF7)
BLUE = (0x1B, 0x5F, 0xA8)

ICON_SIZES = (16, 32, 48, 64, 128, 256)


def _png(width, height, rgba: bytes) -> bytes:
    """Encode raw top-to-bottom RGBA bytes as a minimal 8-bit PNG."""
    def chunk(typ, data):
        return (struct.pack(">I", len(data)) + typ + data
                + struct.pack(">I", zlib.crc32(typ + data) & 0xffffffff))

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # RGBA, 8-bit
    stride = width * 4
    raw = bytearray()
    for y in range(height):
        raw.append(0)                      # filter type 0 (None)
        raw += rgba[y * stride:(y + 1) * stride]
    return (sig
            + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b""))


def _render(size) -> bytes:
    """Paint the icon at `size` px and return size*size*4 RGBA bytes.

    Rendered at SS x supersampling and box-downsampled with premultiplied alpha,
    so edges and rounded corners come out smooth and free of dark fringing.
    """
    SS = 4
    W = size * SS

    # Rounded-square geometry: fills the tile, with corners left transparent.
    radius = int(round(W * 0.20))
    inner_lo = radius
    inner_hi = W - 1 - radius
    r2 = radius * radius

    # Four equalizer bars in a centred band sharing a common baseline. Gaps are
    # half a bar wide, so: n * bar_w + (n - 1) * gap == band.
    pad = W * 0.20
    x0 = pad
    band = W - 2 * pad
    n = 4
    bar_w = band / (n + 0.5 * (n - 1))
    gap = 0.5 * bar_w
    baseline = W * 0.80
    max_h = W * 0.60
    heights = (0.50, 0.82, 0.62, 0.95)       # varying, equalizer-like
    colors = (OFFWHITE, BLUE, OFFWHITE, BLUE)

    bars = []
    for i in range(n):
        bx0 = x0 + i * (bar_w + gap)
        bars.append((bx0, bx0 + bar_w,
                     baseline - heights[i] * max_h, baseline, colors[i]))

    out = bytearray(size * size * 4)         # zero-filled => transparent
    ss2 = SS * SS
    for oy in range(size):
        for ox in range(size):
            sr = sg = sb = k = 0
            for sy in range(oy * SS, oy * SS + SS):
                for sx in range(ox * SS, ox * SS + SS):
                    # Inside the rounded square? (clamp to the corner-arc centre)
                    cx = inner_lo if sx < inner_lo else (inner_hi if sx > inner_hi else sx)
                    cy = inner_lo if sy < inner_lo else (inner_hi if sy > inner_hi else sy)
                    dx = sx - cx
                    dy = sy - cy
                    if dx * dx + dy * dy > r2:
                        continue             # transparent rounded corner
                    col = GREEN
                    for bx0, bx1, by0, by1, bcol in bars:
                        if bx0 <= sx < bx1 and by0 <= sy < by1:
                            col = bcol
                            break
                    sr += col[0]
                    sg += col[1]
                    sb += col[2]
                    k += 1
            if k:
                idx = (oy * size + ox) * 4
                out[idx] = (sr + k // 2) // k
                out[idx + 1] = (sg + k // 2) // k
                out[idx + 2] = (sb + k // 2) // k
                out[idx + 3] = (k * 255 + ss2 // 2) // ss2
    return bytes(out)


def _ico(pngs: list) -> bytes:
    """Assemble (size, png_bytes) images into an ICO container."""
    count = len(pngs)
    header = struct.pack("<HHH", 0, 1, count)     # reserved=0, type=1, count
    entries = bytearray()
    data = bytearray()
    offset = 6 + count * 16                        # header + entry table
    for size, png in pngs:
        # A width/height byte of 0 means 256 (256 & 0xFF == 0 handles that).
        entries += struct.pack("<BBBBHHII",
                               size & 0xFF, size & 0xFF, 0, 0,
                               1, 32, len(png), offset)
        data += png
        offset += len(png)
    return header + bytes(entries) + bytes(data)


if __name__ == "__main__":
    pngs = [(s, _png(s, s, _render(s))) for s in ICON_SIZES]
    ico = _ico(pngs)
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "livecue.ico")
    with open(out_path, "wb") as f:
        f.write(ico)
    print("Wrote {} ({} bytes)".format(out_path, len(ico)))
