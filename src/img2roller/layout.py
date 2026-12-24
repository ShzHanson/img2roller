"""Stage 1b: place the picture onto the roller's printable band.

All lengths are millimetres.  The "surface canvas" is a binary bitmap exactly
one circumference wide (arc length ``s``, measured at the ink radius) and one
printable band tall (axial position ``a``); each source pixel covers
``mm_per_px`` millimetres of paper.  Layout decides the scale, how many copies
wrap around the roller and where each copy goes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import contracts

__all__ = [
    "MAX_CANVAS_PIXELS",
    "MAX_REPEAT",
    "LayoutError",
    "Layout",
    "compute_layout",
    "fit_body",
]

#: upper bound for the surface canvas in pixels.  The relief mesh costs about
#: 3.3 triangles per ink pixel, so a solid picture on a full canvas is ~13 M
#: triangles; a typical 25 % ink picture stays near ~3 M.
MAX_CANVAS_PIXELS = 4_000_000
#: hard limit for the number of copies around the roller
MAX_REPEAT = 1000


class LayoutError(ValueError):
    """The picture cannot be printed at the requested size; the message says what to do."""


@dataclass(frozen=True)
class Layout:
    """Where the picture copies sit on the surface canvas."""

    #: paper millimetres covered by one source pixel
    mm_per_px: float
    repeat: int
    #: canvas size in pixels; canvas_w * mm_per_px is exactly one circumference
    canvas_w: int
    canvas_h: int
    #: top-left corner (x, y) of every copy; x may be negative or >= canvas_w
    copies: tuple[tuple[int, int], ...]
    print_width_mm: float
    print_height_mm: float
    #: human-readable Chinese hints (low source resolution, tiny print, ...)
    warnings: tuple[str, ...]
    #: factor (<= 1.0) by which the SOURCE picture must be reduced so that one
    #: source pixel is exactly ``mm_per_px`` and the canvas can paste the mask
    #: 1:1.  1.0 means the source is used at its native resolution (no
    #: resolution clamping happened).
    source_scale: float = 1.0


def compute_layout(
    img_w: int,
    img_h: int,
    body: contracts.BodySpec,
    *,
    width_mm: float | None = None,
    height_mm: float | None = None,
    repeat: int = 1,
    margin_mm: float = 1.0,
) -> Layout:
    """Scale ``img_w x img_h`` onto the printable band and place ``repeat`` copies.

    ``width_mm`` / ``height_mm`` fix the printed size of one copy; without them
    the picture is scaled so the copies fit the band (minus ``margin_mm`` on
    each side).  Raises :class:`LayoutError` when an explicit size cannot fit,
    ``ValueError`` for invalid arguments.
    """
    if img_w <= 0 or img_h <= 0:
        raise ValueError(f"图片尺寸必须是正数，得到 {img_w}x{img_h}")
    if not isinstance(repeat, int) or isinstance(repeat, bool) or not 1 <= repeat <= MAX_REPEAT:
        raise LayoutError(
            f"repeat 必须是 1 到 {MAX_REPEAT} 之间的整数，得到 {repeat!r}；"
            "份数太多会超出画布大小限制，请减小 --repeat。"
        )
    for arg_name, value in (
        ("width_mm", width_mm),
        ("height_mm", height_mm),
        ("margin_mm", margin_mm),
    ):
        if value is not None and not math.isfinite(value):
            raise ValueError(f"{arg_name} 必须是有限数，得到 {value}")
    if width_mm is not None and width_mm <= 0:
        raise ValueError(f"width_mm 必须是正数，得到 {width_mm}")
    if height_mm is not None and height_mm <= 0:
        raise ValueError(f"height_mm 必须是正数，得到 {height_mm}")
    if margin_mm < 0:
        raise ValueError(f"margin_mm 不能为负，得到 {margin_mm}")

    circ = body.circumference
    band = body.band_length

    # target paper millimetres per source pixel; width_mm/height_mm are the
    # printed size of ONE copy (all copies together need repeat * width_mm)
    if width_mm is not None:
        p_target = width_mm / img_w
    elif height_mm is not None:
        p_target = height_mm / img_h
    else:
        p_target = min((band - 2.0 * margin_mm) / img_h, circ / (repeat * img_w))
    if not math.isfinite(p_target) or p_target <= 0:
        raise LayoutError(
            f"边距 {margin_mm:.1f} mm 太大，可印带（{band:.1f} mm）里放不下任何内容；请减小边距。"
        )

    # Clamp the resolution so the canvas stays within MAX_CANVAS_PIXELS: the
    # canvas area is circ * band / p^2 pixels, so p_floor is the coarsest
    # resolution whose canvas still fits the cap exactly.  Finer requests
    # (huge --repeat, tiny --width-mm, gigantic --length) are clamped to it,
    # and source_scale records how much the source picture must shrink.
    p_floor = math.sqrt(circ * band / MAX_CANVAS_PIXELS)
    clamped = p_target < p_floor
    p = max(p_target, p_floor)
    canvas_w = max(4, round(circ / p))
    p = circ / canvas_w  # exact by construction: canvas_w * p == circ
    canvas_h = max(4, round(band / p))
    # rounding can push the product a hair over the cap (and an extreme
    # band/width ratio can blow up one side alone); shave the sides so the
    # cap always holds while canvas_w * p stays exactly one circumference
    if canvas_w * canvas_h > MAX_CANVAS_PIXELS:
        canvas_h = min(canvas_h, max(4, MAX_CANVAS_PIXELS // canvas_w))
        if canvas_w * canvas_h > MAX_CANVAS_PIXELS:
            canvas_w = max(4, MAX_CANVAS_PIXELS // canvas_h)
            p = circ / canvas_w
    source_scale = min(1.0, p_target / p) if clamped else 1.0

    # explicit sizes must fit; 1% slack absorbs the canvas rounding.  The fit
    # checks use the REQUESTED resolution p_target: the resolution clamp only
    # limits print fineness (the CLI resamples the source accordingly), not
    # how many copies fit around the roller.
    need_circ = repeat * width_mm if width_mm is not None else repeat * img_w * p_target
    if need_circ > circ * 1.01:
        raise LayoutError(
            f"图片太宽：{repeat} 份共需 {need_circ:.1f} mm，"
            f"超过滚筒一圈的周长 {circ:.1f} mm。"
            "请减小 --width-mm 或 --repeat，或者加大滚筒半径（--auto-body）。"
        )
    if (width_mm is not None or height_mm is not None) and img_h * p_target > band * 1.01:
        raise LayoutError(
            f"图片太高：需要 {img_h * p_target:.1f} mm，超过可印带长度 {band:.1f} mm。"
            "请减小宽度、加长滚筒（--length / --auto-body），"
            "或改用默认适配（不指定 --width-mm / --height-mm）。"
        )

    step = canvas_w / repeat
    y0 = round((canvas_h - img_h) / 2)
    copies = tuple((round(step * (i + 0.5) - img_w / 2), y0) for i in range(repeat))

    print_w = img_w * p_target
    print_h = img_h * p_target
    warns: list[str] = []
    if p > 0.25:
        warns.append(
            f"源图分辨率偏低：每个像素约 {p:.2f} mm，印出来边缘会比较粗糙，建议换更高分辨率的图片。"
        )
    if min(print_w, print_h) < 15:
        warns.append(
            f"图案打印尺寸过小（约 {print_w:.1f} x {print_h:.1f} mm），"
            "细小部分可能印不清楚，建议放大尺寸或提高 --repeat。"
        )

    return Layout(
        mm_per_px=p,
        repeat=repeat,
        canvas_w=canvas_w,
        canvas_h=canvas_h,
        copies=copies,
        print_width_mm=print_w,
        print_height_mm=print_h,
        warnings=tuple(warns),
        source_scale=source_scale,
    )


def fit_body(
    img_w: int,
    img_h: int,
    body: contracts.BodySpec,
    *,
    width_mm: float | None = None,
    height_mm: float | None = None,
    repeat: int = 1,
    margin_mm: float = 1.0,
) -> contracts.BodySpec:
    """Return a body whose circumference / length fit one copy of the picture.

    Without ``width_mm`` / ``height_mm`` the body is returned unchanged.  A
    missing dimension is derived from the image aspect ratio.  The radius only
    grows when ``repeat * W`` exceeds the current circumference; the length only
    grows when the picture plus end margins exceeds the current length.
    """
    if img_w <= 0 or img_h <= 0:
        raise ValueError(f"图片尺寸必须是正数，得到 {img_w}x{img_h}")
    if repeat < 1:
        raise ValueError(f"repeat 至少为 1，得到 {repeat}")
    if width_mm is not None and width_mm <= 0:
        raise ValueError(f"width_mm 必须是正数，得到 {width_mm}")
    if height_mm is not None and height_mm <= 0:
        raise ValueError(f"height_mm 必须是正数，得到 {height_mm}")
    if margin_mm < 0:
        raise ValueError(f"margin_mm 不能为负，得到 {margin_mm}")

    if width_mm is None and height_mm is None:
        return body

    if width_mm is not None:
        w_mm = float(width_mm)
        h_mm = float(height_mm) if height_mm is not None else w_mm * img_h / img_w
    else:
        h_mm = float(height_mm)
        w_mm = h_mm * img_w / img_h

    radius = body.radius
    need_circ = repeat * w_mm
    if need_circ > body.circumference:
        raw = need_circ / (2.0 * math.pi) - body.relief_height
        radius = math.ceil((raw - 1e-9) / 0.01) * 0.01  # round up to 0.01 mm

    length = body.length
    need_len = h_mm + 2.0 * (margin_mm + body.lip_end)
    if need_len > body.length:
        length = math.ceil((need_len - 1e-9) / 0.1) * 0.1  # round up to 0.1 mm

    new_body = contracts.BodySpec.with_radius(radius, length)
    new_body.validate()
    return new_body
