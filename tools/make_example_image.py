"""Generate the example picture ``examples/geometric_shapes.png`` from code only.

The picture contains no third-party artwork: every figure is drawn here with
Pillow from fixed coordinates, so the repository stays free of borrowed
material and the chart can be regenerated at any time.  It doubles as a test
chart for img2roller, exercising large solid areas (star, discs), a hole
inside an island and an island inside a hole (target), an outline with a
solid core (hexagon), curves (circles and a sine-wave border), and small dots
and bars down to a printable minimum width.

Usage::

    python -I -X utf8 tools/make_example_image.py [out.png]

The default output is ``examples/geometric_shapes.png`` next to the repository
root.  All figures are drawn at 4x supersampling and downscaled with LANCZOS
so the curved edges stay smooth.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw

#: final picture size in pixels
WIDTH, HEIGHT = 1600, 800
#: supersampling factor: everything is drawn SS times larger, then averaged down
SS = 4
WHITE = (255, 255, 255)
INK = (0, 0, 0)


def _disc(draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color=INK) -> None:
    """Filled circle, coordinates in final pixels (scaled here)."""
    draw.ellipse(
        ((cx - r) * SS, (cy - r) * SS, (cx + r) * SS, (cy + r) * SS), fill=color
    )


def _star(cx: float, cy: float, r_outer: float, r_inner: float):
    """Ten-point outline of a five-point star, one tip straight up."""
    pts = []
    for k in range(5):
        a_out = math.radians(90 + 72 * k)
        a_in = math.radians(90 + 36 + 72 * k)
        pts.append((cx + r_outer * math.cos(a_out), cy - r_outer * math.sin(a_out)))
        pts.append((cx + r_inner * math.cos(a_in), cy - r_inner * math.sin(a_in)))
    return [(x * SS, y * SS) for x, y in pts]


def _polygon(cx: float, cy: float, r: float, sides: int, offset_deg: float):
    """Regular polygon; angles in maths convention, so 90 deg is screen-up."""
    pts = []
    for k in range(sides):
        a = math.radians(offset_deg + 360.0 * k / sides)
        pts.append((cx + r * math.cos(a), cy - r * math.sin(a)))
    return [(x * SS, y * SS) for x, y in pts]


def build_image() -> Image.Image:
    img = Image.new("RGB", (WIDTH * SS, HEIGHT * SS), WHITE)
    draw = ImageDraw.Draw(img)

    # Five-point star, solid, one tip straight up.
    draw.polygon(_star(240, 400, 210, 84), fill=INK)

    # Target: solid disc with a hole (56 px ring), a separate 18 px ring inside
    # the hole, and a solid core -- island with hole, island inside hole.
    _disc(draw, 680, 400, 210)
    _disc(draw, 680, 400, 154, WHITE)
    _disc(draw, 680, 400, 118)
    _disc(draw, 680, 400, 100, WHITE)
    _disc(draw, 680, 400, 60)

    # Hexagon with flat top/bottom (vertices at 0, 60, ... degrees): outline =
    # circumradius 210 minus circumradius 185, plus a solid inner hexagon.
    draw.polygon(_polygon(1120, 400, 210, 6, 0), fill=INK)
    draw.polygon(_polygon(1120, 400, 185, 6, 0), fill=WHITE)
    draw.polygon(_polygon(1120, 400, 86, 6, 0), fill=INK)

    # 4x4 dot grid, radius 10, spacing 42.  The grid is centred at y=290, not
    # y=330: at y=330 the bottom dot row (y 383..403) would fall completely
    # inside the top bar (y 374..410) and its leftmost dot would graze the
    # hexagon outline vertex at (1330, 400), so the dots could not come out as
    # 16 separate islands.
    for iy in range(4):
        for ix in range(4):
            cx = 1400 + (ix - 1.5) * 42
            cy = 290 + (iy - 1.5) * 42
            _disc(draw, cx, cy, 10)

    # Bar stack, the line-width test: 36/28/20/14/8 px (8 px is about 0.6 mm at
    # the default print scale, above the 0.4 mm print limit).  The bars start
    # at x=1340, not x=1320: the hexagon outline reaches x=1330 at its right
    # vertex (1330, 400), which lies on the top bar's centre row, so bars from
    # 1320 would weld the outline to the bar stack.
    for centre_y, thickness in zip((392, 436, 480, 524, 568), (36, 28, 20, 14, 8)):
        draw.rectangle(
            (1340 * SS, (centre_y - thickness / 2) * SS, 1580 * SS, (centre_y + thickness / 2) * SS),
            fill=INK,
        )

    # Wavy border, top and bottom: 9 px polyline along a sine wave, capped by
    # small solid diamonds at both ends.
    for base in (50, 750):
        pts = [
            (x * SS, (base + 14.0 * math.sin(2.0 * math.pi * x / 160.0)) * SS)
            for x in (60 + 0.5 * i for i in range(2961))  # 60 .. 1540 step 0.5
        ]
        draw.line(pts, fill=INK, width=9 * SS, joint="curve")
    for cx, cy in ((60, 50), (1540, 50), (60, 750), (1540, 750)):
        draw.polygon(
            [(cx * SS, (cy - 12) * SS), ((cx + 12) * SS, cy * SS),
             (cx * SS, (cy + 12) * SS), ((cx - 12) * SS, cy * SS)],
            fill=INK,
        )

    return img.resize((WIDTH, HEIGHT), Image.LANCZOS)


def main(argv: list[str]) -> int:
    if argv:
        out = Path(argv[0])
    else:
        out = Path(__file__).resolve().parents[1] / "examples" / "geometric_shapes.png"
    img = build_image()
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, format="PNG", optimize=False)
    print(f"saved {out} ({WIDTH}x{HEIGHT} {img.mode}, drawn from code only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
