"""Tests for the imaging stage (img2roller.imaging)."""
import math

import numpy as np
import pytest
from PIL import Image

from img2roller import imaging
from img2roller.layout import Layout

MM = 0.1  # mm per canvas pixel used throughout the trace tests
INK_COLOR = (29, 56, 110)
PAPER_COLOR = (255, 255, 255)


# ---------------------------------------------------------------- load_image


def test_load_image_rgb_png(tmp_path):
    arr = np.full((6, 8, 3), (200, 40, 30), np.uint8)
    arr[1, 2] = (10, 20, 30)
    p = tmp_path / "plain.png"
    Image.fromarray(arr, "RGB").save(p)
    out = imaging.load_image(p)
    assert out.shape == (6, 8, 3)
    assert out.dtype == np.uint8
    assert tuple(out[1, 2]) == (10, 20, 30)
    assert tuple(out[0, 0]) == (200, 40, 30)


def test_load_image_palette_png_transparent_becomes_white(tmp_path):
    img = Image.new("P", (10, 10), 0)
    img.putpalette([0, 255, 0, 255, 0, 0])  # index 0 = green, index 1 = red
    img.putdata([0] * 50 + [1] * 50)  # top half green, bottom half red
    p = tmp_path / "pal.png"
    img.save(p, transparency=0)  # green is transparent
    out = imaging.load_image(p)
    assert out.shape == (10, 10, 3)
    assert (out[:5] == 255).all()  # transparent green composited onto white
    assert (out[5:] == np.array([255, 0, 0], np.uint8)).all()


def test_load_image_applies_exif_orientation(tmp_path):
    stored = np.zeros((10, 20, 3), np.uint8)  # 20 wide, 10 high
    stored[:, :10] = (255, 0, 0)
    stored[:, 10:] = (0, 0, 255)
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate for display
    p = tmp_path / "rotated.jpg"
    Image.fromarray(stored, "RGB").save(p, exif=exif)
    out = imaging.load_image(p)
    # stored 10x20 must come back transposed as 20x10
    assert out.shape == (20, 10, 3)
    flat = out.reshape(-1, 3).astype(int)
    red = np.abs(flat - np.array([255, 0, 0])).sum(axis=1).min()
    blue = np.abs(flat - np.array([0, 0, 255])).sum(axis=1).min()
    assert min(red, blue) < 90  # colours survive JPEG compression


def test_load_image_unreadable_file_raises_with_name(tmp_path):
    with pytest.raises(ValueError, match="missing.png"):
        imaging.load_image(tmp_path / "missing.png")


def test_load_image_rejects_oversized_source(monkeypatch, tmp_path):
    """Pictures above MAX_SOURCE_PIXELS are refused before any decoding."""
    monkeypatch.setattr(imaging, "MAX_SOURCE_PIXELS", 1000)
    big = np.zeros((40, 40, 3), np.uint8)  # 1600 px > 1000
    p_big = tmp_path / "big.png"
    Image.fromarray(big, "RGB").save(p_big)
    with pytest.raises(ValueError, match="像素"):
        imaging.load_image(p_big)
    # below the cap nothing changes
    small = np.full((20, 20, 3), (1, 2, 3), np.uint8)
    p_small = tmp_path / "small.png"
    Image.fromarray(small, "RGB").save(p_small)
    assert imaging.load_image(p_small).shape == (20, 20, 3)


# ---------------------------------------------------------------- ink_mask


def solid_bg_with_boxes(boxes, gray_patch=False):
    img = np.full((40, 40, 3), 255, np.uint8)
    expected = np.zeros((40, 40), bool)
    for r0, r1, c0, c1, color in boxes:
        img[r0:r1, c0:c1] = color
        expected[r0:r1, c0:c1] = True
    if gray_patch:
        # a 20x20 mid-gray reference block: on a strictly two-valued 0/255
        # image OpenCV's Otsu returns threshold 0 (variance ties everywhere),
        # the third level gives a proper interior threshold
        img[10:30, 20:40] = (160, 160, 160)
    return img, expected


def test_ink_mask_dark_square_is_exact():
    img, expected = solid_bg_with_boxes([(10, 20, 12, 18, (0, 0, 0))], gray_patch=True)
    mask = imaging.ink_mask(img, mode="dark")
    assert mask.dtype == np.uint8
    assert set(np.unique(mask)) <= {0, 255}
    assert np.array_equal(mask > 0, expected)


def test_ink_mask_dark_bimodal_binary_image_falls_back():
    # strictly two-valued 0/255 image: Otsu returns 0, so the code must fall
    # back to 128 and still make the black square the ink
    img, expected = solid_bg_with_boxes([(10, 20, 12, 18, (0, 0, 0))])
    mask = imaging.ink_mask(img, mode="dark")
    assert np.array_equal(mask > 0, expected)


def test_ink_mask_dark_invert():
    img, expected = solid_bg_with_boxes([(10, 20, 12, 18, (0, 0, 0))], gray_patch=True)
    mask = imaging.ink_mask(img, mode="dark", invert=True)
    assert np.array_equal(mask > 0, ~expected)


def test_ink_mask_dark_explicit_threshold():
    img, expected = solid_bg_with_boxes([(10, 20, 12, 18, (0, 0, 0))])
    mask = imaging.ink_mask(img, mode="dark", threshold=128)
    assert np.array_equal(mask > 0, expected)


def test_ink_mask_not_bg_selects_red_and_black():
    img, expected = solid_bg_with_boxes(
        [(3, 9, 3, 9, (255, 0, 0)), (15, 21, 15, 21, (0, 0, 0))]
    )
    mask = imaging.ink_mask(img, mode="not-bg")  # dominant background = white
    assert np.array_equal(mask > 0, expected)


def test_ink_mask_color_selects_only_blue():
    img, _ = solid_bg_with_boxes(
        [(3, 9, 3, 9, (255, 0, 0)), (15, 21, 15, 21, (0, 0, 255))]
    )
    mask = imaging.ink_mask(img, mode="color", ink_colors=(0, 0, 255))  # single tuple
    expected = np.zeros((40, 40), bool)
    expected[15:21, 15:21] = True
    assert np.array_equal(mask > 0, expected)
    # several colours at once select both squares
    mask2 = imaging.ink_mask(img, mode="color", ink_colors=[(0, 0, 255), (255, 0, 0)])
    expected2 = np.zeros((40, 40), bool)
    expected2[3:9, 3:9] = True
    expected2[15:21, 15:21] = True
    assert np.array_equal(mask2 > 0, expected2)


def test_ink_mask_outline_gives_ring_around_disc():
    img = np.full((100, 100, 3), 255, np.uint8)
    yy, xx = np.mgrid[0:100, 0:100]
    img[(yy - 50) ** 2 + (xx - 50) ** 2 <= 45**2] = 0  # solid disc, ~half the area
    mask = imaging.ink_mask(img, mode="outline")
    assert mask.dtype == np.uint8
    assert mask[50, 50] == 0  # disc centre: no edge
    assert int(mask[45:56, 45:56].sum()) == 0  # interior stays empty
    assert int(mask[50, 88:98].max()) == 255  # an edge ring near the radius
    assert mask.sum() < 0.2 * 255 * 100 * 100  # only the ring, not the disc


def test_ink_mask_unknown_mode_raises():
    img = np.full((4, 4, 3), 255, np.uint8)
    with pytest.raises(ValueError):
        imaging.ink_mask(img, mode="nope")


def test_ink_mask_color_without_colors_raises():
    img = np.full((4, 4, 3), 255, np.uint8)
    with pytest.raises(ValueError):
        imaging.ink_mask(img, mode="color")


def test_ink_mask_color_matches_broadcast_reference():
    """The running-minimum colour loop must match the old C x H x W x 3 result."""
    rng = np.random.default_rng(42)
    img = rng.integers(0, 256, size=(17, 23, 3)).astype(np.uint8)
    colors = [(10, 200, 30), (200, 10, 120), (90, 90, 90)]
    tol = 95.0
    mask = imaging.ink_mask(img, mode="color", ink_colors=colors, color_tol=tol)
    px = img.astype(np.float32)
    cs = np.asarray(colors, dtype=np.float32)
    d2 = ((px[None, :, :, :] - cs[:, None, None, :]) ** 2).sum(axis=3)
    dist = np.sqrt(d2.min(axis=0))
    expected = np.zeros(img.shape[:2], np.uint8)
    expected[dist < tol] = 255
    assert np.array_equal(mask, expected)


def test_ink_mask_validates_threshold():
    img = np.full((4, 4, 3), 128, np.uint8)
    for bad in (-1, 0, 255, 256, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            imaging.ink_mask(img, threshold=bad)


def test_ink_mask_validates_blur_and_color_tol():
    img = np.full((4, 4, 3), 128, np.uint8)
    for bad in (-0.1, 100.5, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            imaging.ink_mask(img, blur_sigma=bad)
    for bad in (-1, 256, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            imaging.ink_mask(img, mode="not-bg", color_tol=bad)
    # the boundary values themselves stay legal
    imaging.ink_mask(img, blur_sigma=100.0)
    imaging.ink_mask(img, mode="not-bg", color_tol=255.0)


def test_dominant_color_picks_majority_bucket():
    rgb = np.full((8, 8, 3), (200, 0, 100), np.uint8)
    rgb[0, 0] = (10, 250, 5)  # a single outlier pixel
    assert imaging.dominant_color(rgb) == (200, 0, 100)


# ------------------------------------------------------------ cleanup_mask


def test_cleanup_dilate_thickens_1px_line():
    mask = np.zeros((20, 12), np.uint8)
    mask[5, 2:10] = 255  # 1 px horizontal line
    out = imaging.cleanup_mask(mask, mm_per_px=0.5, dilate_mm=1.0)  # k = 2 -> 5x5
    assert int((out[:, 6] > 0).sum()) == 2 * 2 + 1


def test_cleanup_erode_shrinks_block():
    mask = np.zeros((20, 20), np.uint8)
    mask[2:9, 2:9] = 255  # 7x7 block
    out = imaging.cleanup_mask(mask, mm_per_px=0.1, erode_mm=0.1)  # k = 1
    expected = np.zeros_like(mask)
    expected[3:8, 3:8] = 255
    assert np.array_equal(out, expected)


def test_cleanup_min_island_removes_dots_keeps_block():
    mask = np.zeros((30, 30), np.uint8)
    mask[2:12, 2:12] = 255  # 100 px block
    mask[20, 20] = 255  # 1 px dot
    out = imaging.cleanup_mask(mask, mm_per_px=1.0, min_island_mm2=5.0)
    assert out[20, 20] == 0
    assert int(np.count_nonzero(out)) == 100


def test_cleanup_min_line_thickens_to_requested_width():
    mask = np.zeros((20, 30), np.uint8)
    mask[5, 4:24] = 255  # 1 px line
    # mm_per_px=0.1, min_line 0.5 mm -> 2 * ceil(2.0) + 1 = 5 px wide
    out = imaging.cleanup_mask(mask, mm_per_px=0.1, min_line_mm=0.5)
    width = int((out[:, 14] > 0).sum())
    assert width == 5
    assert out[5, 14] == 255


def test_cleanup_empty_mask_returns_copy():
    out = imaging.cleanup_mask(
        np.zeros((6, 7), np.uint8),
        mm_per_px=0.1,
        dilate_mm=1.0,
        erode_mm=1.0,
        min_line_mm=1.0,
        min_island_mm2=1.0,
    )
    assert out.shape == (6, 7)
    assert not out.any()


def test_cleanup_mask_validates_mm_per_px_and_mm_args():
    mask = np.full((6, 6), 255, np.uint8)
    for bad in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            imaging.cleanup_mask(mask, mm_per_px=bad)
    for kwargs in (
        {"dilate_mm": -1.0},
        {"erode_mm": float("nan")},
        {"min_line_mm": -0.5},
        {"min_island_mm2": float("inf")},
    ):
        with pytest.raises(ValueError):
            imaging.cleanup_mask(mask, mm_per_px=0.1, **kwargs)


def test_cleanup_mask_refuses_kernel_radii_above_500_px():
    mask = np.full((10, 10), 255, np.uint8)
    with pytest.raises(ValueError, match="dilate_mm"):
        imaging.cleanup_mask(mask, mm_per_px=0.1, dilate_mm=60.0)  # k = 600
    with pytest.raises(ValueError, match="erode_mm"):
        imaging.cleanup_mask(mask, mm_per_px=0.1, erode_mm=60.0)  # k = 600
    with pytest.raises(ValueError, match="min_line_mm"):
        imaging.cleanup_mask(mask, mm_per_px=0.1, min_line_mm=200.0)  # r = 1001
    # just under the limit still works
    imaging.cleanup_mask(mask, mm_per_px=0.1, dilate_mm=50.0)  # k = 500


# -------------------------------------------------------------- mask_stats


def test_mask_stats_two_blobs():
    mask = np.zeros((20, 20), np.uint8)
    mask[1:7, 1:7] = 255  # 36 px
    mask[1:3, 12:14] = 255  # 4 px
    st = imaging.mask_stats(mask, 1.0)
    assert st.coverage == pytest.approx(40 / 400)
    assert st.components == 2
    assert st.thin_fraction == 0.0  # mm_per_px=1 keeps even the 2px blob non-thin
    assert st.tiny_islands == 0
    assert st.smallest_island_mm2 == pytest.approx(4.0)
    assert st.largest_island_mm2 == pytest.approx(36.0)
    # 6x6 blob: max dt 3 -> 5 mm; 2x2 blob: max dt 1 -> 1 mm; thinnest wins
    assert st.thinnest_stroke_mm == pytest.approx(1.0)


def test_mask_stats_thin_line_thin_fraction_positive():
    mask = np.zeros((10, 30), np.uint8)
    mask[5, 5:25] = 255  # 1 px line
    st = imaging.mask_stats(mask, 0.1)  # dt = 1 px -> 0.1 mm < min_line_mm / 2
    assert st.thin_fraction == 1.0
    assert st.components == 1


def test_mask_stats_tiny_islands():
    mask = np.zeros((20, 20), np.uint8)
    mask[2:12, 2:12] = 255  # 100 px
    mask[15, 15] = 255  # 1 px
    st = imaging.mask_stats(mask, 1.0, tiny_island_mm2=2.0)
    assert st.tiny_islands == 1
    assert st.smallest_island_mm2 == pytest.approx(1.0)
    assert st.largest_island_mm2 == pytest.approx(100.0)


def test_mask_stats_empty_mask():
    st = imaging.mask_stats(np.zeros((5, 5), np.uint8), 1.0)
    assert st.coverage == 0.0
    assert st.components == 0
    assert st.thin_fraction == 0.0
    assert st.tiny_islands == 0
    assert st.smallest_island_mm2 == 0.0
    assert st.largest_island_mm2 == 0.0
    assert st.thinnest_stroke_mm == 0.0


# ----------------------------------------------------------- surface_canvas


def make_layout(copies, canvas_w=100, canvas_h=40):
    return Layout(
        mm_per_px=MM,
        repeat=len(copies),
        canvas_w=canvas_w,
        canvas_h=canvas_h,
        copies=tuple(copies),
        print_width_mm=2.0,
        print_height_mm=1.0,
        warnings=(),
    )


def paste_expected(ink, canvas_w, canvas_h, x0, y0):
    """Where the mask would land before the final mirror flip."""
    ih, iw = ink.shape
    expected = np.zeros((canvas_h, canvas_w), np.uint8)
    ry0, ry1 = max(y0, 0), min(y0 + ih, canvas_h)
    for c in range(iw):
        col = (x0 + c) % canvas_w
        if ry1 > ry0:
            expected[ry0:ry1, col] = np.maximum(
                expected[ry0:ry1, col], ink[ry0 - y0 : ry1 - y0, c]
            )
    return expected[:, ::-1]


def test_surface_canvas_places_and_mirrors():
    ink = np.zeros((10, 20), np.uint8)
    ink[2, 3] = 255
    ink[7, 19] = 255
    lay = make_layout(((40, 15),))
    canvas = imaging.surface_canvas(ink, lay)
    assert canvas.shape == (40, 100)
    assert canvas.dtype == np.uint8
    assert np.array_equal(canvas, paste_expected(ink, 100, 40, 40, 15))
    # asymmetric marks prove the mirror happened
    assert canvas[17, 56] == 255  # canvas col 43 mirrored to 100 - 1 - 43
    assert canvas[17, 43] == 0


def test_surface_canvas_wraps_around_seam():
    ink = np.zeros((10, 60), np.uint8)
    ink[3, 50] = 255
    lay = make_layout(((80, 5),))  # 60 px wide starting at 80: wraps past the edge
    canvas = imaging.surface_canvas(ink, lay)
    assert np.array_equal(canvas, paste_expected(ink, 100, 40, 80, 5))


def test_surface_canvas_clips_rows():
    ink = np.zeros((10, 20), np.uint8)
    ink[0, 0] = 255
    ink[9, 19] = 255
    lay = make_layout(((40, -3),))  # rows -3..6: top 3 rows clipped
    canvas = imaging.surface_canvas(ink, lay)
    assert np.array_equal(canvas, paste_expected(ink, 100, 40, 40, -3))


# -------------------------------------------------------- trace_components


def test_trace_simple_rectangle():
    canvas = np.zeros((40, 100), np.uint8)
    canvas[10:20, 20:30] = 255
    comps = imaging.trace_components(canvas, MM)
    assert len(comps) == 1
    comp = comps[0]
    assert len(comp.outer) == 4
    assert comp.holes == []
    # pixel-centre coordinates of the four corners, within one pixel (0.1 mm)
    expected = [(2.05, 0.95), (2.95, 0.95), (2.95, 0.05), (2.05, 0.05)]
    for es, ea in expected:
        d = min(math.hypot(s - es, a - ea) for s, a in comp.outer)
        assert d <= 0.1


def test_trace_donut_and_island():
    canvas = np.zeros((40, 100), np.uint8)
    canvas[5:35, 30:70] = 255
    canvas[12:28, 42:58] = 0  # hole
    canvas[17:23, 47:53] = 255  # island inside the hole
    comps = imaging.trace_components(canvas, MM)
    assert len(comps) == 2
    donut, island = comps  # sorted by area, donut is much bigger
    assert len(donut.holes) == 1
    assert island.holes == []
    assert donut.area_mm2 > island.area_mm2
    # sanity check: (1200 - 256) px * 0.01 mm2; the traced hole runs along the
    # ink pixels surrounding it, so the exact value sits a few percent lower
    assert donut.area_mm2 == pytest.approx(9.44, abs=0.6)


def test_trace_seam_crossing_square_yields_two_pieces():
    canvas = np.zeros((40, 100), np.uint8)
    canvas[15:25, 97:100] = 255
    canvas[15:25, 0:3] = 255
    circ = 100 * MM
    comps = imaging.trace_components(canvas, MM)
    assert len(comps) == 2
    smins = [min(s for s, _ in c.outer) for c in comps]
    smaxs = [max(s for s, _ in c.outer) for c in comps]
    assert min(smins) < 0  # one piece hangs over the s=0 seam
    assert max(smaxs) > circ - 0.5  # the other hangs over the s=circumference seam


def test_trace_full_band_is_single_piece_overlapping_seam():
    canvas = np.zeros((40, 100), np.uint8)
    canvas[10:20, :] = 255  # band across the whole circumference
    comps = imaging.trace_components(canvas, MM)
    assert len(comps) == 1
    ss = [s for s, _ in comps[0].outer]
    circ = 100 * MM
    assert min(ss) < 0 and max(ss) > circ


def test_trace_min_area_drops_speck():
    canvas = np.zeros((40, 100), np.uint8)
    canvas[2:5, 2:5] = 255  # 3x3 speck: 9 px * 0.01 = 0.09 mm2
    canvas[10:30, 10:60] = 255  # big blob
    assert len(imaging.trace_components(canvas, MM)) == 2
    comps = imaging.trace_components(canvas, MM, min_area_mm2=0.5)
    assert len(comps) == 1
    assert comps[0].area_mm2 > 5.0


def test_trace_sorted_by_area():
    canvas = np.zeros((40, 100), np.uint8)
    canvas[5:25, 5:45] = 255  # 20x40 blob
    canvas[8:23, 50:80] = 255  # smaller blob
    comps = imaging.trace_components(canvas, MM)
    assert len(comps) == 2
    assert comps[0].area_mm2 > comps[1].area_mm2


def test_trace_area_matches_pixel_area():
    # big shapes only: the traced polygon runs along the boundary pixel
    # centres, so it loses ~0.25 px per side; that is ~1% on a 70x30 blob
    for rows, cols in ((slice(5, 35), slice(15, 85)), (slice(4, 36), slice(10, 90))):
        canvas = np.zeros((40, 100), np.uint8)
        canvas[rows, cols] = 255
        n_px = (rows.stop - rows.start) * (cols.stop - cols.start)
        comps = imaging.trace_components(canvas, MM)
        assert len(comps) == 1
        assert comps[0].area_mm2 == pytest.approx(n_px * MM * MM, rel=0.03)


def test_trace_empty_canvas_returns_empty_list():
    canvas = np.zeros((40, 100), np.uint8)
    assert imaging.trace_components(canvas, MM) == []


def test_trace_components_validates_arguments():
    canvas = np.zeros((10, 10), np.uint8)
    for bad_mm in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            imaging.trace_components(canvas, bad_mm)
    with pytest.raises(ValueError):
        imaging.trace_components(canvas, MM, upscale=0)
    with pytest.raises(ValueError):
        imaging.trace_components(canvas, MM, pad_px=-1)
    for bad_eps in (-0.1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            imaging.trace_components(canvas, MM, epsilon_px=bad_eps)


# ---------------------------------------------------- render_print_preview


def test_render_print_preview_mirrors_and_scales(tmp_path):
    canvas = np.zeros((10, 20), np.uint8)
    canvas[2, 3] = 255
    p = tmp_path / "preview.png"
    imaging.render_print_preview(canvas, p, mm_per_px=MM)
    assert p.exists()
    img = Image.open(p)
    assert img.size == (20, 10)  # no px_per_mm -> canvas resolution kept
    arr = np.asarray(img)
    assert tuple(arr[2, 16]) == INK_COLOR  # canvas col 3 -> mirrored col 20-1-3
    assert tuple(arr[2, 3]) == PAPER_COLOR  # mirrored position is paper
    p2 = tmp_path / "preview_small.png"
    imaging.render_print_preview(canvas, p2, mm_per_px=MM, px_per_mm=5)
    assert Image.open(p2).size == (10, 5)  # 20 * 0.1 * 5 = 10, 10 * 0.1 * 5 = 5


def test_render_print_preview_validates_mm_per_px(tmp_path):
    canvas = np.zeros((5, 5), np.uint8)
    p = tmp_path / "preview.png"
    for bad in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            imaging.render_print_preview(canvas, p, mm_per_px=bad)
