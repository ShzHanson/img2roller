"""Tests for the pure-geometry side-view schematic (img2roller.gui.schematic)."""

from __future__ import annotations

import pytest

from img2roller import contracts
from img2roller.gui.schematic import View, fit_view, side_view


def test_default_body_outline() -> None:
    g = side_view(24.485, 78.0)
    pts = g["outline"]
    xs = [x for x, _y in pts]
    ys = [y for _x, y in pts]
    assert min(xs) == -39.0
    assert max(xs) == 39.0
    assert max(ys) == pytest.approx(24.485)
    for x, y in pts:
        assert (x, -y) in pts  # mirror-symmetric about the axis
    assert pts[0][0] == pts[-1][0] == 39.0  # polygon closes at the +L/2 end
    assert len(pts) == 2 * len(contracts.BodySpec().profile())
    assert g["length"] == 78.0
    assert g["diameter"] == pytest.approx(49.81)
    assert g["band_length"] == 62.0
    assert g["band"] == pytest.approx((-31.0, 31.0, 24.905))
    assert g["print"] is None
    assert g["bore"] == pytest.approx((-39.0, 39.0, 5.0))


def test_custom_body_and_print() -> None:
    g = side_view(40.0, 150.0, 0.42, 90.0)
    pts = g["outline"]
    xs = [x for x, _y in pts]
    ys = [y for _x, y in pts]
    assert min(xs) == pytest.approx(-75.0)
    assert max(xs) == pytest.approx(75.0)
    assert max(abs(y) for y in ys) == pytest.approx(40.0)
    assert g["band"][:2] == pytest.approx((-67.0, 67.0))  # +/- (150 / 2 - 8)
    assert g["print"] == pytest.approx((-45.0, 45.0, 40.42))
    assert g["diameter"] == pytest.approx(80.84)
    assert g["length"] == 150.0


def test_invalid_body_raises() -> None:
    with pytest.raises(ValueError):
        side_view(5.0, 78.0)  # end features collapse onto the bore
    with pytest.raises(ValueError):
        side_view(24.485, 10.0)  # length <= 2 * lip_end


def test_fit_view_centres_and_fits() -> None:
    v = fit_view(-39, 39, -24.485, 24.485, 600, 300, 20)
    assert isinstance(v, View)
    # On a 300 px canvas the height is the tight side: (300 - 40) / (2 * 24.485).
    assert v.scale == pytest.approx(260 / (2 * 24.485))
    for x in (-39.0, 39.0):
        for y in (-24.485, 24.485):
            px, _py = v.pt(x, y)
            assert 20.0 <= px <= 580.0
    assert v.pt(0.0, 24.485)[1] == pytest.approx(20.0)  # tight axis touches margin
    assert v.pt(0.0, -24.485)[1] == pytest.approx(280.0)
    assert v.pt(0, 0) == pytest.approx((300.0, 150.0))
    assert v.pt(0, 10)[1] < v.pt(0, 0)[1]  # +y is up on the canvas

    # With a taller canvas the width becomes the short side (560 / 78).
    wide = fit_view(-39, 39, -24.485, 24.485, 600, 400, 20)
    assert wide.scale == pytest.approx(560 / 78)
    assert wide.pt(-39.0, 0.0)[0] == pytest.approx(20.0)  # tight axis touches margin
    assert wide.pt(39.0, 0.0)[0] == pytest.approx(580.0)
    for x in (-39.0, 39.0):
        for y in (-24.485, 24.485):
            _px, py = wide.pt(x, y)
            assert 20.0 <= py <= 380.0


def test_fit_view_extreme_aspect() -> None:
    v = fit_view(-150, 150, -10, 10, 400, 400, 10)
    assert v.scale == pytest.approx(380 / 300)  # the width decides
    assert v.pt(150, 10)[0] == pytest.approx(390.0)
    assert v.pt(-150, -10)[0] == pytest.approx(10.0)
    assert v.pt(0, 0) == pytest.approx((200.0, 200.0))


def test_fit_view_rejects_degenerate() -> None:
    with pytest.raises(ValueError):
        fit_view(-39, -39, -10, 10, 600, 300, 20)  # x_min == x_max
    with pytest.raises(ValueError):
        fit_view(-39, 39, -10, -10, 600, 300, 20)  # y_min == y_max
    with pytest.raises(ValueError):
        fit_view(-39, 39, -10, 10, 10, 300, 10)  # no room horizontally
    with pytest.raises(ValueError):
        fit_view(-39, 39, -10, 10, 600, 10, 10)  # no room vertically
