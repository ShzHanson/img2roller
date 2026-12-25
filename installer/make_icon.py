"""Generate ``res/img2roller.ico`` for the installer and the Start Menu.

Draws a simple flat badge: a rounded deep-blue square, a white horizontal
roller cylinder (left ellipse + body rectangle + right ellipse, with a small
axis dot on the end cap), and two short strokes underneath representing the
pattern the roller prints.  Re-run any time to regenerate:

    python installer/make_icon.py
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "res" / "img2roller.ico"

#: canvas the shapes are drawn on; the ICO export resizes down from it
CANVAS = 256
BG = (29, 78, 137, 255)  # deep blue #1D4E89
FG = (255, 255, 255, 255)


def build_icon() -> Image.Image:
    """Render the 256x256 RGBA icon and return it."""
    img = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # rounded badge
    d.rounded_rectangle([12, 12, 244, 244], radius=48, fill=BG)

    # horizontal roller: left cap + body + right cap, axis dot on the end cap
    d.ellipse([56, 96, 116, 156], fill=FG)
    d.rectangle([86, 96, 170, 156], fill=FG)
    d.ellipse([140, 96, 200, 156], fill=FG)
    d.ellipse([164, 120, 176, 132], fill=BG)

    # two short strokes: the pattern the roller prints
    d.rounded_rectangle([88, 184, 138, 194], radius=5, fill=FG)
    d.rounded_rectangle([126, 202, 176, 212], radius=5, fill=FG)
    return img


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 res/img2roller.ico 应用图标")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出路径")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    icon = build_icon()
    icon.save(out, sizes=[(16, 16), (32, 32), (48, 48), (256, 256)])
    print(f"已生成图标：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
