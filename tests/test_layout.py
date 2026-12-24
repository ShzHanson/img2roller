"""Tests for the layout stage (img2roller.layout)."""
import math

import pytest

from img2roller import contracts
from img2roller.layout import (
    MAX_CANVAS_PIXELS,
    MAX_REPEAT,
    LayoutError,
    compute_layout,
    fit_body,
)

BODY = contracts.BodySpec()
CIRC = BODY.circumference
BAND = BODY.band_length


def test_default_fit_1600x794_is_centered():
    lay = compute_layout(1600, 794, BODY)
    assert lay.repeat == 1
    # default fit is limited by the band height: 62 - 2 * 1 mm over 794 px;
    # canvas_w rounding shifts p by well under 0.1%
    assert lay.mm_per_px == pytest.approx((BAND - 2.0) / 794, rel=1e-3)
    # the canvas width is exact: canvas_w * p == one full circumference
    assert lay.canvas_w * lay.mm_per_px == pytest.approx(CIRC, rel=1e-12)
    assert lay.canvas_h == round(BAND / lay.mm_per_px)
    # the single copy sits centred (within a pixel)
    x0, y0 = lay.copies[0]
    assert abs((x0 + 800) - lay.canvas_w / 2) <= 1
    assert abs((y0 + 397) - lay.canvas_h / 2) <= 1
    assert not lay.warnings


def test_wide_image_fills_circumference():
    # 3000 px wide: the fit resolves to exactly 3000 canvas columns and stays
    # under the MAX_CANVAS_PIXELS cap (4000 px wide would now be clamped,
    # see test_wide_image_canvas_is_capped below)
    lay = compute_layout(3000, 500, BODY)
    assert lay.canvas_w == 3000
    assert lay.mm_per_px == pytest.approx(CIRC / 3000, rel=1e-12)
    assert lay.source_scale == 1.0


def test_width_60_repeat_2_two_symmetric_copies():
    lay = compute_layout(1600, 794, BODY, width_mm=60, repeat=2)
    assert len(lay.copies) == 2
    assert lay.print_width_mm == pytest.approx(60, rel=0.01)  # one copy
    assert 2 * lay.print_width_mm == pytest.approx(120, rel=0.01)  # total width
    c0 = lay.copies[0][0] + 800
    c1 = lay.copies[1][0] + 800
    assert abs((c0 + c1) - lay.canvas_w) <= 2  # mirrored about the canvas centre


def test_width_too_wide_raises_layout_error():
    with pytest.raises(LayoutError):
        compute_layout(1600, 794, BODY, width_mm=100, repeat=2)  # 200 mm > 156 mm


def test_width_too_tall_raises_layout_error():
    # 140 mm wide fits the circumference but scales the 794 px height past 62 mm
    with pytest.raises(LayoutError):
        compute_layout(1600, 794, BODY, width_mm=140)


def test_height_only_too_wide_raises_layout_error():
    # height_mm=60 sets p = 60/794 mm/px; 4000 px then wrap to ~302 mm,
    # more than one circumference, so the copies would overlap themselves
    with pytest.raises(LayoutError):
        compute_layout(4000, 794, BODY, height_mm=60)


def test_invalid_arguments_raise_value_error():
    with pytest.raises(ValueError):
        compute_layout(0, 100, BODY)
    with pytest.raises(ValueError):
        compute_layout(100, 0, BODY)
    with pytest.raises(ValueError):
        compute_layout(-5, 100, BODY)
    with pytest.raises(ValueError):
        compute_layout(100, 100, BODY, repeat=0)
    with pytest.raises(ValueError):
        compute_layout(100, 100, BODY, width_mm=0)
    with pytest.raises(ValueError):
        compute_layout(100, 100, BODY, width_mm=-3.0)
    with pytest.raises(ValueError):
        compute_layout(100, 100, BODY, height_mm=-1.0)


def test_warnings_low_resolution_and_tiny_print():
    # 100x80 on the default body: p = 0.75 mm/px -> low resolution warning
    lay = compute_layout(100, 80, BODY)
    assert lay.mm_per_px > 0.25
    assert any("分辨率" in w for w in lay.warnings)
    # 20 mm wide print: the 794 px height prints at ~9.9 mm -> tiny warning,
    # but p = 0.0125 mm/px is fine
    lay2 = compute_layout(1600, 794, BODY, width_mm=20)
    assert any("过小" in w or "过 小" in w for w in lay2.warnings)
    assert not any("分辨率" in w for w in lay2.warnings)


def test_fit_body_widens_radius_for_wide_picture():
    # 200 mm on a 1600x400 picture -> 50 mm tall, fits the 78 mm body length
    res = fit_body(1600, 400, BODY, width_mm=200)
    assert res.circumference >= 200
    assert res.length == BODY.length
    res.validate()


def test_fit_body_lengthens_for_tall_picture():
    # height_mm=100 -> width 400 mm from the 4:1 aspect ratio: radius and length grow
    res = fit_body(1600, 400, BODY, height_mm=100)
    assert res.length >= 100 + 2 * (1 + BODY.lip_end) - 1e-9
    assert res.circumference >= 400
    res.validate()


def test_fit_body_no_arguments_returns_body_unchanged():
    res = fit_body(1600, 794, BODY)
    assert res == BODY
    BODY.validate()


def test_fit_body_repeat_multiplies_required_circumference():
    # two copies of 100 mm need 200 mm of circumference
    res = fit_body(1000, 200, BODY, width_mm=100, repeat=2)
    assert res.circumference >= 200
    res.validate()


def test_fit_body_results_are_valid_bodies():
    for kwargs in ({"width_mm": 200}, {"height_mm": 100}):
        res = fit_body(1600, 400, BODY, **kwargs)
        res.validate()
        # end features keep their offsets from the reference body
        assert math.isclose(res.chamfer_end, BODY.chamfer_end)
        assert res.neck_end == BODY.neck_end and res.lip_end == BODY.lip_end


# ------------------------------------------------------- canvas size clamping


def test_default_fit_1600x800_unchanged_with_source_scale_one():
    """The plain default fit must stay exactly as before the clamp existed."""
    lay = compute_layout(1600, 800, BODY)
    assert lay.mm_per_px == pytest.approx((BAND - 2.0) / 800, rel=1e-3)
    assert lay.canvas_w * lay.mm_per_px == pytest.approx(CIRC, rel=1e-12)
    assert lay.canvas_h == round(BAND / lay.mm_per_px)
    assert lay.canvas_w * lay.canvas_h <= MAX_CANVAS_PIXELS
    assert lay.source_scale == 1.0


def test_repeat_400_canvas_is_capped_and_source_shrinks():
    """repeat=400 on a 128 px wide picture used to ask for a ~51200 px canvas."""
    lay = compute_layout(128, 64, BODY, repeat=400)
    assert lay.canvas_w * lay.canvas_h <= MAX_CANVAS_PIXELS
    assert 0 < lay.source_scale < 1


def test_wide_image_canvas_is_capped():
    """4000x500 fit used to give a 4000x1585 canvas (6.3 M px); now clamped."""
    lay = compute_layout(4000, 500, BODY)
    assert lay.canvas_w < 4000
    assert lay.canvas_w * lay.canvas_h <= MAX_CANVAS_PIXELS
    assert 0 < lay.source_scale < 1
    # the printed size is the requested fit, not the clamped canvas resolution
    assert lay.print_width_mm == pytest.approx(CIRC, rel=0.02)


def test_very_long_band_stays_under_cap():
    """A giant --length inflates the band; the canvas must still fit the cap."""
    body = contracts.BodySpec(length=100_000.0)
    body.validate()
    lay = compute_layout(1600, 800, body)
    assert lay.canvas_w * lay.canvas_h <= MAX_CANVAS_PIXELS
    assert lay.source_scale < 1


def test_nonfinite_mm_arguments_raise_value_error():
    with pytest.raises(ValueError):
        compute_layout(100, 100, BODY, width_mm=float("nan"))
    with pytest.raises(ValueError):
        compute_layout(100, 100, BODY, width_mm=float("inf"))
    with pytest.raises(ValueError):
        compute_layout(100, 100, BODY, height_mm=float("inf"))
    with pytest.raises(ValueError):
        compute_layout(100, 100, BODY, margin_mm=float("nan"))


def test_repeat_out_of_range_raises_layout_error():
    with pytest.raises(LayoutError) as excinfo:
        compute_layout(100, 100, BODY, repeat=MAX_REPEAT + 1)
    assert str(MAX_REPEAT) in str(excinfo.value)
    with pytest.raises(LayoutError):
        compute_layout(100, 100, BODY, repeat=2.5)  # not an integer
