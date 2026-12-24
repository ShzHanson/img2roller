"""Stage 1a: turn a picture into an ink mask and trace it into polygons.

Chain of this module::

    load_image -> ink_mask -> cleanup_mask -> surface_canvas -> trace_components
                                                          -> render_print_preview

Masks are uint8 with values {0, 255}; 255 means "ink".  ``surface_canvas``
tiles the mask onto the one-revolution canvas and mirrors it horizontally
(the roller prints a mirrored picture).  ``trace_components`` returns
millimetre polygons in the sheet coordinates of :mod:`img2roller.contracts`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from . import contracts

__all__ = [
    "MAX_SOURCE_PIXELS",
    "load_image",
    "dominant_color",
    "ink_mask",
    "cleanup_mask",
    "MaskStats",
    "mask_stats",
    "surface_canvas",
    "trace_components",
    "render_print_preview",
]

#: upper bound for the source picture in pixels; decoding ~32 bytes per pixel,
#: anything near the old unbounded limit could ask for gigabytes of RAM
MAX_SOURCE_PIXELS = 50_000_000


def _binary255(mask: np.ndarray) -> np.ndarray:
    """Normalize any mask-like array to a uint8 array with values {0, 255}."""
    m = np.asarray(mask)
    if m.dtype == bool:
        return m.astype(np.uint8) * 255
    return (m > 0).astype(np.uint8) * 255


def _ellipse(k: int) -> np.ndarray:
    """(2k+1, 2k+1) elliptical structuring element."""
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1))


def _require_mm_per_px(name: str, mm_per_px: float) -> None:
    """Common guard: paper resolution must be a finite positive number."""
    if not math.isfinite(mm_per_px) or mm_per_px <= 0:
        raise ValueError(f"{name} 必须是大于 0 的有限数，得到 {mm_per_px}")


def _too_big_message(w: int, h: int) -> str:
    """Chinese error for pictures above the pixel cap."""
    return (
        f"图片太大：{w} x {h}（共 {w * h} 像素），超过 {MAX_SOURCE_PIXELS} 像素的"
        "处理上限；请先用图片工具缩小后再试——长边约 2600 像素就足够印刷了。"
    )


class _SourceTooBig(ValueError):
    """Sentinel: our own pixel-cap error, re-raised verbatim by ``load_image``."""


def load_image(path: str | Path) -> np.ndarray:
    """Read an image as HxWx3 uint8 RGB.

    Transparency is composited onto white; the EXIF orientation is applied.
    Raises ``ValueError`` naming the file when it cannot be read, and a
    clear size message when the picture exceeds :data:`MAX_SOURCE_PIXELS`
    (checked before any decoding happens).
    """
    p = Path(path)
    try:
        im = Image.open(p)
    except Image.DecompressionBombError as exc:
        # Pillow refuses to even open pictures beyond its own hard bomb limit;
        # its message carries the pixel count
        raise ValueError(
            f"图片太大，无法处理（{exc}）；"
            f"请换一张不超过 {MAX_SOURCE_PIXELS} 像素（长边约 2600 像素）的图片。"
        ) from exc
    except Exception as exc:  # surface the file name to the user
        raise ValueError(f"无法读取图片文件：{p}") from exc
    try:
        with im:
            if im.width * im.height > MAX_SOURCE_PIXELS:
                raise _SourceTooBig(_too_big_message(im.width, im.height))
            im = ImageOps.exif_transpose(im)
            rgba = np.asarray(im.convert("RGBA"), dtype=np.float32)
    except Image.DecompressionBombError as exc:
        raise ValueError(_too_big_message(im.width, im.height)) from exc
    except _SourceTooBig:
        raise
    except Exception as exc:  # surface the file name to the user
        raise ValueError(f"无法读取图片文件：{p}") from exc
    alpha = rgba[..., 3:4] / 255.0
    rgb = rgba[..., :3] * alpha + 255.0 * (1.0 - alpha)
    return np.rint(rgb).astype(np.uint8)


def dominant_color(rgb: np.ndarray) -> tuple[int, int, int]:
    """Most common 4-bit-quantized colour bucket, averaged over its pixels."""
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] < 3 or arr.size == 0:
        raise ValueError("dominant_color 需要 HxWx3 的 RGB 图像")
    px = arr[..., :3].reshape(-1, 3).astype(np.int32)
    keys = ((px[:, 0] >> 4) << 8) | ((px[:, 1] >> 4) << 4) | (px[:, 2] >> 4)
    counts = np.bincount(keys, minlength=4096)
    sel = keys == int(counts.argmax())
    mean = px[sel].mean(axis=0)
    return (int(round(float(mean[0]))), int(round(float(mean[1]))), int(round(float(mean[2]))))


def ink_mask(
    rgb: np.ndarray,
    *,
    mode: str = "dark",
    threshold: float | None = None,
    bg_color=None,
    ink_colors=None,
    color_tol: float = 60.0,
    invert: bool = False,
    blur_sigma: float = 0.0,
) -> np.ndarray:
    """Binary ink mask (255 = ink) from an HxWx3 RGB image.

    Modes: ``dark`` (dark pixels via fixed/Otsu threshold), ``not-bg``
    (everything far from the background colour), ``color`` (near any of
    ``ink_colors``), ``outline`` (Canny edges).  ``invert`` flips the result.
    """
    arr = np.asarray(rgb)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError("ink_mask 需要 HxWx3 的 RGB 图像")
    if threshold is not None:
        thr_value = float(threshold)
        if not math.isfinite(thr_value) or not 0.0 < thr_value < 255.0:
            raise ValueError(f"threshold 必须大于 0 且小于 255，得到 {threshold}")
    if not math.isfinite(blur_sigma) or not 0.0 <= float(blur_sigma) <= 100.0:
        raise ValueError(f"blur_sigma 必须在 0 到 100 之间，得到 {blur_sigma}")
    if not math.isfinite(color_tol) or not 0.0 <= float(color_tol) <= 255.0:
        raise ValueError(f"color_tol 必须在 0 到 255 之间，得到 {color_tol}")

    if mode == "dark":
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        if blur_sigma > 0:
            gray = cv2.GaussianBlur(gray, (0, 0), blur_sigma)
        if threshold is not None:
            thr = float(threshold)
        else:
            thr = float(cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0])
            if thr <= 0:
                # strictly two-valued 0/255 images make Otsu tie at 0 and
                # would yield an empty mask; keep black pixels as ink instead
                thr = 128.0
        mask = np.zeros(gray.shape, np.uint8)
        mask[gray < thr] = 255
    elif mode == "not-bg":
        bg = bg_color if bg_color is not None else dominant_color(arr)
        diff = arr.astype(np.float32) - np.asarray(bg, dtype=np.float32)
        dist = np.sqrt((diff * diff).sum(axis=2))
        mask = np.zeros(arr.shape[:2], np.uint8)
        mask[dist > color_tol] = 255
    elif mode == "color":
        if ink_colors is None:
            raise ValueError("mode='color' 需要提供 ink_colors（一个或多个 (r,g,b) 颜色）")
        colors = np.asarray(ink_colors, dtype=np.float32).reshape(-1, 3)
        if colors.shape[0] == 0:
            raise ValueError("mode='color' 需要至少一个 ink_colors 颜色")
        # keep a running minimum of the squared distance instead of building
        # a C x H x W x 3 array (which explodes for many colours)
        px = arr.astype(np.float32)
        best_d2: np.ndarray | None = None
        for color in colors:
            diff = px - color
            d2 = (diff * diff).sum(axis=2)
            best_d2 = d2 if best_d2 is None else np.minimum(best_d2, d2)
        dist = np.sqrt(best_d2)  # type: ignore[arg-type]
        mask = np.zeros(arr.shape[:2], np.uint8)
        mask[dist < color_tol] = 255
    elif mode == "outline":
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        sigma = blur_sigma if blur_sigma > 0 else 1.0
        blurred = cv2.GaussianBlur(gray, (0, 0), sigma)
        med = float(np.median(blurred))
        t1 = max(0.0, 0.66 * med)
        t2 = min(255.0, 1.33 * med)
        mask = cv2.Canny(blurred, t1, t2)
    else:
        raise ValueError(f"未知的 ink_mask 模式：{mode!r}（可选 dark / not-bg / color / outline）")

    if invert:
        mask = cv2.bitwise_not(mask)
    return mask


def cleanup_mask(
    mask: np.ndarray,
    *,
    mm_per_px: float,
    dilate_mm: float = 0.0,
    erode_mm: float = 0.0,
    min_line_mm: float = 0.0,
    min_island_mm2: float = 0.0,
) -> np.ndarray:
    """Morphological clean-up, all sizes in paper millimetres.

    Order: erode -> dilate -> thicken thin strokes (``min_line_mm``) ->
    drop small islands (``min_island_mm2``).  Zero-valued parameters are
    skipped; an all-empty mask is returned as a copy.
    """
    _require_mm_per_px("mm_per_px", mm_per_px)
    for name, value in (
        ("dilate_mm", dilate_mm),
        ("erode_mm", erode_mm),
        ("min_line_mm", min_line_mm),
        ("min_island_mm2", min_island_mm2),
    ):
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"{name} 必须是不小于 0 的有限数，得到 {value}")

    out = _binary255(mask)
    if not out.any():
        return out

    if erode_mm > 0:
        k = round(erode_mm / mm_per_px)
        if k > 500:
            raise ValueError(
                f"erode_mm 相对当前分辨率过大：核半径约 {k} 像素（上限 500）；"
                "请减小 erode_mm 或提高图片分辨率。"
            )
        if k >= 1:
            out = cv2.erode(out, _ellipse(k))
    if dilate_mm > 0:
        k = round(dilate_mm / mm_per_px)
        if k > 500:
            raise ValueError(
                f"dilate_mm 相对当前分辨率过大：核半径约 {k} 像素（上限 500）；"
                "请减小 dilate_mm 或提高图片分辨率。"
            )
        if k >= 1:
            out = cv2.dilate(out, _ellipse(k))

    if min_line_mm > 0:
        dt = cv2.distanceTransform(out, cv2.DIST_L2, 5)
        limit = min_line_mm / mm_per_px / 2.0 + 0.5
        if math.ceil(limit) > 500:
            raise ValueError(
                f"min_line_mm 相对当前分辨率过大：笔画核半径约 {math.ceil(limit)} 像素（上限 500）；"
                "请减小 min_line_mm 或提高图片分辨率。"
            )
        # only ink pixels need growing; background pixels get need = 0
        need = np.where(out > 0, np.clip(limit - dt, 0.0, None), 0.0)
        need_max = float(need.max())
        for k in range(1, int(math.ceil(need_max)) + 1):
            seeds = (need >= k).astype(np.uint8) * 255
            grown = cv2.dilate(seeds, _ellipse(k))
            out = cv2.bitwise_or(out, grown)  # keep the original ink

    if min_island_mm2 > 0:
        n, labels, stats, _ = cv2.connectedComponentsWithStats(out, connectivity=8)
        min_px_area = min_island_mm2 / (mm_per_px * mm_per_px)
        for i in range(1, n):
            if stats[i, cv2.CC_STAT_AREA] < min_px_area:
                out[labels == i] = 0
    return out


@dataclass(frozen=True)
class MaskStats:
    """Quality metrics of an ink mask."""

    coverage: float
    components: int
    thin_fraction: float
    tiny_islands: int
    smallest_island_mm2: float
    largest_island_mm2: float
    thinnest_stroke_mm: float


def mask_stats(
    mask: np.ndarray,
    mm_per_px: float,
    *,
    min_line_mm: float = 0.4,
    tiny_island_mm2: float = 0.25,
) -> MaskStats:
    """Measure coverage, connectivity and stroke thinness of an ink mask."""
    _require_mm_per_px("mm_per_px", mm_per_px)
    m = _binary255(mask)
    ink = int(np.count_nonzero(m))
    if ink == 0:
        return MaskStats(0.0, 0, 0.0, 0, 0.0, 0.0, 0.0)

    n, labels, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    areas_mm2 = stats[1:, cv2.CC_STAT_AREA].astype(np.float64) * mm_per_px * mm_per_px

    dt = cv2.distanceTransform(m, cv2.DIST_L2, 5)
    thin_limit = min_line_mm / 2.0
    thin_count = int(np.count_nonzero((dt * mm_per_px < thin_limit) & (m > 0)))

    # per-label maximum distance transform value (index 0 = background)
    dt_max = np.zeros(n, dtype=np.float64)
    np.maximum.at(dt_max, labels.ravel(), dt.ravel().astype(np.float64))

    big = areas_mm2 >= tiny_island_mm2
    if big.any():
        strokes = 2.0 * (dt_max[1:] - 0.5) * mm_per_px
        thinnest = float(strokes[big].min())
    else:
        thinnest = 0.0

    return MaskStats(
        coverage=ink / m.size,
        components=n - 1,
        thin_fraction=thin_count / ink,
        tiny_islands=int(np.count_nonzero(areas_mm2 < tiny_island_mm2)),
        smallest_island_mm2=float(areas_mm2.min()),
        largest_island_mm2=float(areas_mm2.max()),
        thinnest_stroke_mm=thinnest,
    )


def surface_canvas(ink: np.ndarray, layout) -> np.ndarray:
    """Tile the ink mask onto the one-revolution surface canvas.

    Copies are pasted at ``layout.copies``; columns wrap around horizontally
    (seam-to-seam), out-of-canvas rows are clipped.  The canvas is returned
    horizontally mirrored, because a roller prints a mirrored picture.
    """
    src = _binary255(ink)
    ih, iw = src.shape
    canvas_w, canvas_h = layout.canvas_w, layout.canvas_h
    canvas = np.zeros((canvas_h, canvas_w), np.uint8)
    for x0, y0 in layout.copies:
        ry0, ry1 = max(y0, 0), min(y0 + ih, canvas_h)
        if ry1 <= ry0:
            continue
        piece = src[ry0 - y0 : ry1 - y0]
        pw = piece.shape[1]
        col = x0 % canvas_w
        pos = 0
        while pos < pw:
            seg = min(pw - pos, canvas_w - col)
            target = canvas[ry0:ry1, col : col + seg]
            np.maximum(target, piece[:, pos : pos + seg], out=target)
            pos += seg
            col = 0
    return np.ascontiguousarray(canvas[:, ::-1])


def trace_components(
    canvas: np.ndarray,
    mm_per_px: float,
    *,
    upscale: int = 4,
    epsilon_px: float = 1.5,
    min_area_mm2: float = 0.0,
    pad_px: int = 2,
) -> list[contracts.Component]:
    """Trace the (already mirrored) surface canvas into millimetre polygons.

    The canvas is padded with ``pad_px`` wrapped columns so shapes crossing the
    seam stay connected, upscaled for sub-pixel accuracy and traced with
    ``cv2.findContours(RETR_CCOMP)``.  Outer contours become :class:`Component`
    instances, their direct children become holes; islands inside holes are
    separate components.  Coordinates may slightly exceed ``0`` /
    ``circumference`` at the seam — never clamp them.
    """
    _require_mm_per_px("mm_per_px", mm_per_px)
    if upscale < 1:
        raise ValueError(f"upscale 必须 >= 1，得到 {upscale}")
    if pad_px < 0:
        raise ValueError(f"pad_px 必须 >= 0，得到 {pad_px}")
    if not math.isfinite(epsilon_px) or epsilon_px < 0:
        raise ValueError(f"epsilon_px 必须是不小于 0 的有限数，得到 {epsilon_px}")
    src = _binary255(canvas)
    height, width = src.shape
    padded = np.pad(src, ((0, 0), (pad_px, pad_px)), mode="wrap")
    if upscale > 1:
        up = cv2.resize(
            padded,
            ((width + 2 * pad_px) * upscale, height * upscale),
            interpolation=cv2.INTER_LINEAR,
        )
        up = np.where(up >= 128, 255, 0).astype(np.uint8)
    else:
        up = padded

    contours, hierarchy = cv2.findContours(up, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None or len(contours) == 0:
        return []
    hier = hierarchy[0]  # rows of [next, previous, first_child, parent]

    p4 = mm_per_px / upscale
    loops: list[contracts.Loop] = []
    for cnt in contours:
        approx = cv2.approxPolyDP(cnt, epsilon_px, True)
        loop: contracts.Loop = [
            (
                (float(x) - pad_px * upscale + 0.5) * p4,
                (height * upscale / 2.0 - (float(y) + 0.5)) * p4,
            )
            for x, y in approx[:, 0, :2]
        ]
        loops.append(loop)

    components: list[contracts.Component] = []
    for i, loop in enumerate(loops):
        if hier[i][3] != -1:
            continue  # a hole, handled together with its parent
        if len(loop) < 3:
            continue  # degenerate outer contour: dropped together with its holes
        holes = [
            loops[j]
            for j in range(len(loops))
            if hier[j][3] == i and len(loops[j]) >= 3
        ]
        area = abs(contracts.signed_area(loop)) - sum(
            abs(contracts.signed_area(h)) for h in holes
        )
        if area < min_area_mm2:
            continue
        components.append(contracts.Component(outer=loop, holes=holes, area_mm2=area))

    components.sort(key=lambda c: c.area_mm2, reverse=True)
    return components


def render_print_preview(
    canvas: np.ndarray,
    path: str | Path,
    *,
    mm_per_px: float,
    ink_color=(29, 56, 110),
    paper_color=(255, 255, 255),
    px_per_mm: float | None = None,
) -> None:
    """Save a PNG of what the paper will look like (canvas mirrored back).

    Ink pixels get ``ink_color``, the rest ``paper_color``.  With
    ``px_per_mm`` the picture is rescaled to ``mm_per_px * px_per_mm`` times
    the canvas size, otherwise the canvas resolution is kept.
    """
    _require_mm_per_px("mm_per_px", mm_per_px)
    m = _binary255(canvas)
    shown = m[:, ::-1]  # mirror back: what the paper sees
    h, w = shown.shape
    out = np.empty((h, w, 3), np.uint8)
    out[:] = paper_color
    out[shown > 0] = ink_color
    img = Image.fromarray(out, "RGB")
    if px_per_mm is not None:
        scale = mm_per_px * px_per_mm
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
        img = img.resize(size, Image.NEAREST)
    img.save(path)
