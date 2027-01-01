"""Geometry tests for img2roller.handles (pure Python, no Blender needed).

The handles are described as lists of prisms (:func:`img2roller.handles.pieces`)
that the Blender stage turns into a solid.  These tests pin down what the
pure geometry promises before any boolean runs:

* ``dimensions()`` reproduces the numbers the Blender design probe measured
  for six rollers (the probe's log lives in
  ``analysis/handles/reference/REFERENCE.md``, which is not in the repository);
* the handles never reach the roller envelope (cylinder of radius ``r_top``
  and length ``L`` around the origin);
* the tenons fit the mortises, the eye is a simple teardrop on the roller axis;
* the crush ribs lie flat on the tenon flanks, start ``RIB_LEAD`` high at the
  end face and stay off the tenon's tip chamfers;
* the piece lists have the documented shape and the print pose puts the
  finished handle on the bed at the origin.

Assembly coordinates: roller axis = +x through the origin, ``y`` up, ``z``
across the width; the male half sits at ``x >= 0``, the female half is its
mirror image.
"""
from __future__ import annotations

import dataclasses
import math

import pytest

from img2roller import contracts, handles

#: (radius, length) of the six rollers the design probe measured
SIZES = [
    (24.485, 78.0),
    (10.0, 20.0),
    (12.0, 30.0),
    (60.0, 200.0),
    (9.4, 16.2),
    (100.0, 78.0),
]

#: ``dimensions()`` per roller, measured with the Blender design probe.
#: ``tenon_y`` (= ``riser_y`` + ``TENON_Y``) and ``tenon_z`` (= ``TENON_Z``) are
#: asserted separately.
DIMENSIONS = {
    (24.485, 78.0): dict(
        r_top=24.905, s=40.0, grip_half=10.0, tenon_depth=4.0, riser_thickness=6.0,
        tip_depth=12.0, tip_half=0.0, riser_y=26.905, tip_y=-12.0, riser_top=32.905,
        grip_top=90.905, plate_outer=46.0, tenon_chamfer=2.0,
    ),
    (10.0, 20.0): dict(
        r_top=10.42, s=11.0, grip_half=5.5, tenon_depth=2.5, riser_thickness=6.0,
        tip_depth=8.0, tip_half=4.0, riser_y=12.42, tip_y=-8.0, riser_top=18.42,
        grip_top=76.42, plate_outer=17.0, tenon_chamfer=2.0,
    ),
    (12.0, 30.0): dict(
        r_top=12.42, s=16.0, grip_half=8.0, tenon_depth=4.0, riser_thickness=6.0,
        tip_depth=9.42, tip_half=2.58, riser_y=14.42, tip_y=-9.42, riser_top=20.42,
        grip_top=78.42, plate_outer=22.0, tenon_chamfer=2.0,
    ),
    (60.0, 200.0): dict(
        r_top=60.42, s=101.0, grip_half=10.0, tenon_depth=4.0, riser_thickness=8.1309,
        tip_depth=12.0, tip_half=0.0, riser_y=62.42, tip_y=-12.0, riser_top=70.5509,
        grip_top=126.42, plate_outer=107.0, tenon_chamfer=2.0,
    ),
    (9.4, 16.2): dict(
        r_top=9.82, s=9.1, grip_half=4.55, tenon_depth=1.55, riser_thickness=6.0,
        tip_depth=8.0, tip_half=4.0, riser_y=11.82, tip_y=-8.0, riser_top=17.82,
        grip_top=75.82, plate_outer=15.1, tenon_chamfer=1.45,
    ),
    (100.0, 78.0): dict(
        r_top=100.42, s=40.0, grip_half=10.0, tenon_depth=4.0, riser_thickness=10.0,
        tip_depth=12.0, tip_half=0.0, riser_y=102.42, tip_y=-12.0, riser_top=112.42,
        grip_top=166.42, plate_outer=46.0, tenon_chamfer=2.0,
    ),
}

#: max corner of ``print_bbox()`` per roller: (male, female); min corner is the origin
PRINT_BBOX = {
    (24.485, 78.0): ((50.0, 102.905, 24.0), (46.0, 102.905, 24.0)),
    (10.0, 20.0): ((19.5, 84.42, 24.0), (17.0, 84.42, 24.0)),
    (12.0, 30.0): ((26.0, 87.84, 24.0), (22.0, 87.84, 24.0)),
    (60.0, 200.0): ((111.0, 138.42, 24.0), (107.0, 138.42, 24.0)),
    (9.4, 16.2): ((16.65, 83.82, 24.0), (15.1, 83.82, 24.0)),
    (100.0, 78.0): ((50.0, 178.42, 24.0), (46.0, 178.42, 24.0)),
}

#: a cutting prism is pushed 1 mm past the surface it cuts so the boolean
#: leaves no sliver; this is how far a ``sub`` piece may stick out of the solid
CUT_OVERSHOOT = 1.0


def _body(radius: float, length: float) -> contracts.BodySpec:
    return contracts.BodySpec.with_radius(radius, length)


def _dims(radius: float, length: float) -> handles.Dimensions:
    return handles.dimensions(_body(radius, length))


def _corners(piece: handles.Piece) -> list[tuple[float, float, float]]:
    """The ``2 * len(poly)`` corners of a prism, in assembly coordinates."""
    ax = "xyz".index(piece.axis)
    others = [i for i in range(3) if i != ax]
    out: list[tuple[float, float, float]] = []
    for a in (piece.lo, piece.hi):
        for p in piece.poly:
            v = [0.0, 0.0, 0.0]
            v[ax] = a
            v[others[0]] = p[0]
            v[others[1]] = p[1]
            out.append((v[0], v[1], v[2]))
    return out


def _tenons(male: tuple[handles.Piece, ...]) -> list[handles.Piece]:
    """The two tenon prisms of a male piece list, in TENON_Z order.

    A tenon is an ``add`` prism along z whose z range is centred on a
    ``TENON_Z`` value; the grip body (also ``add`` along z) spans the whole
    width and is centred on 0, so the two never collide.
    """
    out = []
    for zc in handles.TENON_Z:
        hits = [
            p for p in male
            if p.op == "add" and p.axis == "z" and abs((p.lo + p.hi) / 2.0 - zc) < 1e-9
        ]
        assert len(hits) == 1, (zc, hits)
        out.append(hits[0])
    return out


def _mortises(female: tuple[handles.Piece, ...]) -> list[handles.Piece]:
    """The two mortise prisms of a female piece list, in TENON_Z order."""
    out = [p for p in female if p.op == "sub" and p.axis == "z"]
    assert len(out) == 2
    return out


def _ribs(male: tuple[handles.Piece, ...]) -> list[handles.Piece]:
    """The crush ribs of a male piece list (``add`` prisms along y), in list order."""
    out = [p for p in male if p.op == "add" and p.axis == "y"]
    assert len(out) == 4
    return out


def _rib_offsets(rib: handles.Piece, tenon: handles.Piece) -> tuple[list[tuple[float, float]], float]:
    """A rib's cross-section as (x, height above its tenon flank), and that flank.

    A rib is extruded along y, so its ``poly`` holds (x, z) pairs: z is the
    flank itself (height 0) or the flank plus/minus the height.  The rib sits
    on whichever face of its tenon (``lo`` or ``hi`` along z) appears in it
    and stands proud of it, outwards: towards -z on the ``lo`` flank.
    """
    zs = [z for _, z in rib.poly]
    if any(abs(z - tenon.lo) < 1e-9 for z in zs):
        flank, sign = tenon.lo, -1.0
    else:
        assert any(abs(z - tenon.hi) < 1e-9 for z in zs), (rib, tenon)
        flank, sign = tenon.hi, 1.0
    return [(x, (z - flank) * sign) for x, z in rib.poly], flank


def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _on_segment(a: tuple[float, float], b: tuple[float, float], p: tuple[float, float]) -> bool:
    """``p`` lies on the closed segment ab (caller has checked they are collinear)."""
    return (
        min(a[0], b[0]) - 1e-12 <= p[0] <= max(a[0], b[0]) + 1e-12
        and min(a[1], b[1]) - 1e-12 <= p[1] <= max(a[1], b[1]) + 1e-12
    )


def _segments_intersect(a, b, c, d) -> bool:
    """True when the closed segments ab and cd share at least one point."""
    d1, d2 = _cross(a, b, c), _cross(a, b, d)
    d3, d4 = _cross(c, d, a), _cross(c, d, b)
    if d1 != 0 and d2 != 0 and d3 != 0 and d4 != 0 and (d1 > 0) != (d2 > 0) and (d3 > 0) != (d4 > 0):
        return True
    # collinear cases: an endpoint of one segment on the other one
    return (
        (d1 == 0 and _on_segment(a, b, c))
        or (d2 == 0 and _on_segment(a, b, d))
        or (d3 == 0 and _on_segment(c, d, a))
        or (d4 == 0 and _on_segment(c, d, b))
    )


def _is_simple(poly) -> bool:
    """Closed polygon without self-contact: non-adjacent edges share no point."""
    n = len(poly)
    edges = [(poly[i], poly[(i + 1) % n]) for i in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue  # neighbours share exactly their common vertex
            if _segments_intersect(*edges[i], *edges[j]):
                return False
    return True


# ------------------------------------------------------------------- dimensions


@pytest.mark.parametrize(("radius", "length"), SIZES)
def test_dimensions_match_the_reference_values(radius: float, length: float) -> None:
    """Every field of Dimensions equals what the Blender design probe measured."""
    dims = handles.dimensions(_body(radius, length))
    ref = DIMENSIONS[(radius, length)]
    # the table must cover every scalar field, so a new field cannot slip by
    scalar_fields = {f.name for f in dataclasses.fields(handles.Dimensions)} - {"tenon_y", "tenon_z"}
    assert set(ref) == scalar_fields
    for name, expected in ref.items():
        assert getattr(dims, name) == pytest.approx(expected, abs=1e-6), name
    assert dims.tenon_y == pytest.approx(
        (dims.riser_y + handles.TENON_Y[0], dims.riser_y + handles.TENON_Y[1])
    )
    assert dims.tenon_z == handles.TENON_Z == (-7.0, 7.0)


def test_default_body_is_the_reference_size() -> None:
    """``BodySpec()`` and ``with_radius(24.485, 78)`` give the same handle."""
    assert handles.dimensions(contracts.BodySpec()) == handles.dimensions(_body(24.485, 78.0))


def test_dimensions_follow_only_the_length_when_the_length_changes() -> None:
    """s / plate_outer move with the length; nothing radial does."""
    short = handles.dimensions(_body(24.485, 60.0))
    long_ = handles.dimensions(_body(24.485, 120.0))
    assert short.s == pytest.approx(31.0)
    assert short.plate_outer == pytest.approx(37.0)
    assert long_.s == pytest.approx(61.0)
    assert long_.plate_outer == pytest.approx(67.0)
    for name in ("riser_y", "grip_top", "riser_thickness", "tip_depth"):
        assert getattr(short, name) == getattr(long_, name), name


def test_dimensions_follow_only_the_radius_when_the_radius_changes() -> None:
    """riser_y / grip_top move with the radius; the axial values do not."""
    small = handles.dimensions(_body(12.0, 78.0))
    big = handles.dimensions(_body(40.0, 78.0))
    for name in ("s", "plate_outer", "grip_half"):
        assert getattr(small, name) == getattr(big, name), name
    assert small.grip_half == pytest.approx(handles.GRIP_THICKNESS)
    for name in ("riser_y", "grip_top"):
        assert getattr(small, name) != getattr(big, name), name
    # the grip block itself keeps its hand size, only higher up
    for dims in (small, big):
        assert dims.grip_top - dims.riser_y == pytest.approx(handles.GRIP_LENGTH)
        assert dims.riser_y - dims.r_top == pytest.approx(handles.RADIAL_CLEARANCE)


def test_bigger_roller_lifts_the_grip() -> None:
    tops = [handles.dimensions(_body(r, 78.0)).grip_top for r in (10.0, 12.0, 24.485, 60.0, 100.0)]
    assert tops == sorted(tops)
    assert len(set(tops)) == len(tops)


# ------------------------------------------------------------- clears the roller


@pytest.mark.parametrize(("radius", "length"), SIZES)
def test_handles_never_reach_the_roller(radius: float, length: float) -> None:
    """Nothing of a handle comes nearer than the two clearances to the roller.

    The roller envelope is the cylinder of radius ``r_top`` (ink surface) and
    length ``L`` around the origin.  Whatever is above the roller (``|x| <=
    L / 2``) stays ``RADIAL_CLEARANCE`` above the ink surface; whatever dips
    below the ink surface stays ``AXIAL_CLEARANCE`` beyond the end face.
    """
    body = _body(radius, length)
    dims = handles.dimensions(body)
    r_top = body.radius + body.relief_height
    for side in handles.SIDES:
        fp = handles.footprint(side, dims)
        over_roller = [p for p in fp if abs(p[0]) <= length / 2.0]
        assert over_roller, side  # the grip block does sit above the roller
        assert all(y >= r_top + handles.RADIAL_CLEARANCE - 1e-9 for _, y in over_roller)
        below = [p for p in fp if p[1] < r_top]
        assert all(abs(x) >= length / 2.0 + handles.AXIAL_CLEARANCE - 1e-9 for x, _ in below)
    # the end plate starts 1 mm beyond the end face ...
    assert dims.s == pytest.approx(length / 2.0 + handles.AXIAL_CLEARANCE)
    assert dims.plate_outer == pytest.approx(dims.s + handles.PLATE_THICKNESS)
    # ... and its tip stays at least 1.8 mm above the lowest point of the roller
    tongue = handles.tongue_outline(dims)
    assert all(y >= dims.tip_y for y, _ in tongue)
    assert -dims.tip_y <= r_top - 1.8
    # tenons and crush ribs sit on the riser level or above
    for piece in handles.pieces(handles.MALE, dims, contracts.HandleSpec()):
        is_tenon = piece.op == "add" and piece.axis == "z" and piece.lo > -handles.WIDTH / 2.0
        is_rib = piece.op == "add" and piece.axis == "y"
        if is_tenon or is_rib:
            assert all(y >= dims.riser_y - 1e-9 for _, y, _ in _corners(piece)), piece


# ------------------------------------------------------------------- the eye


def test_eye_is_a_teardrop_on_the_roller_axis() -> None:
    eye = handles.eye_outline()
    assert len(eye) == 29
    # 27 arc segments of radius EYE_RADIUS centred on the axis: phi runs from
    # 45 degrees (between +z and +y) through +y, -z and -y to 315 degrees;
    # 27 segments have 28 end points, then the roof tip makes 29
    assert len(eye) - 2 == 27 == round(270.0 / handles.EYE_ARC_DEG)
    for k, (y, z) in enumerate(eye[:-1]):
        phi = math.radians(45.0 + handles.EYE_ARC_DEG * k)
        assert (y, z) == pytest.approx(
            (handles.EYE_RADIUS * math.sin(phi), handles.EYE_RADIUS * math.cos(phi))
        ), k
        assert math.hypot(y, z) == pytest.approx(handles.EYE_RADIUS)
    assert eye[0] == pytest.approx((3.5355339, 3.5355339))
    # the arc passes +y, the bottom (-z) and -y, and never climbs above the roof
    assert max(y for y, _ in eye[:-1]) > handles.EYE_RADIUS - 0.1
    assert min(z for _, z in eye) < -handles.EYE_RADIUS + 0.1
    assert min(y for y, _ in eye[:-1]) < -handles.EYE_RADIUS + 0.1
    assert max(z for _, z in eye[:-1]) == pytest.approx(3.5355339)
    # ... closed by a 45-degree roof whose tip points to +z (up in the printer)
    assert eye[-1] == pytest.approx((0.0, handles.EYE_RADIUS * math.sqrt(2.0)))
    assert eye[-1][1] > handles.EYE_RADIUS
    # symmetric about the z axis: every (y, z) has its (-y, z)
    for y, z in eye:
        assert any((yy, zz) == pytest.approx((-y, z)) for yy, zz in eye), (y, z)
    assert _is_simple(eye)


def test_simple_polygon_helper_catches_a_bow_tie() -> None:
    """The self-intersection helper really looks: a bow-tie is not simple, a
    square is, and a loop that touches itself at a vertex is not either."""
    assert not _is_simple([(0.0, 0.0), (2.0, 2.0), (2.0, 0.0), (0.0, 2.0)])
    assert _is_simple([(0.0, 0.0), (2.0, 0.0), (2.0, 2.0), (0.0, 2.0)])
    assert not _is_simple([(0.0, 0.0), (2.0, 0.0), (1.0, 1.0), (2.0, 2.0), (0.0, 2.0), (1.0, 1.0)])


# -------------------------------------------------------- tenons fit the mortises


@pytest.mark.parametrize(("radius", "length"), [(24.485, 78.0), (10.0, 20.0)])
def test_tenons_fit_the_mortises(radius: float, length: float) -> None:
    """Each mortise is wider, longer and deeper than its tenon by the clearances."""
    dims = handles.dimensions(_body(radius, length))
    spec = contracts.HandleSpec()
    tenons = _tenons(handles.pieces(handles.MALE, dims, spec))
    mortises = _mortises(handles.pieces(handles.FEMALE, dims, spec))
    assert len(mortises) == 2
    for tenon, mortise in zip(tenons, mortises):
        # wider on both flanks
        assert mortise.lo == pytest.approx(tenon.lo - handles.MORTISE_CLEARANCE / 2.0)
        assert mortise.hi == pytest.approx(tenon.hi + handles.MORTISE_CLEARANCE / 2.0)
        # longer at both ends
        t_lo, t_hi = min(y for _, y in tenon.poly), max(y for _, y in tenon.poly)
        m_lo, m_hi = min(y for _, y in mortise.poly), max(y for _, y in mortise.poly)
        assert t_lo == pytest.approx(dims.tenon_y[0]) and t_hi == pytest.approx(dims.tenon_y[1])
        assert m_lo == pytest.approx(t_lo - handles.MORTISE_END)
        assert m_hi == pytest.approx(t_hi + handles.MORTISE_END)
        # covers the whole protruding part [-tenon_depth, 0] and goes MORTISE_DEEP deeper
        m_x0, m_x1 = min(x for x, _ in mortise.poly), max(x for x, _ in mortise.poly)
        assert m_x0 == pytest.approx(-dims.tenon_depth - handles.MORTISE_DEEP)
        assert m_x1 >= 0.0
        # at least 3 mm of material stay behind the mortise (2.5 after its depth)
        assert dims.grip_half - dims.tenon_depth - handles.MORTISE_DEEP >= 2.5
        assert dims.grip_half - dims.tenon_depth >= 3.0


def test_crush_ribs_press_into_the_mortise_walls() -> None:
    """Each rib lies on one tenon flank, stands ``rib_height`` proud of it
    (so ``rib_height - MORTISE_CLEARANCE / 2`` into the mortise wall) and
    stays clear of both mortise ends."""
    dims = handles.dimensions(contracts.BodySpec())
    spec = contracts.HandleSpec()
    ribs = _ribs(handles.pieces(handles.MALE, dims, spec))
    tenons = _tenons(handles.pieces(handles.MALE, dims, spec))
    mortises = _mortises(handles.pieces(handles.FEMALE, dims, spec))
    for rib in ribs:
        zs = [z for _, z in rib.poly]
        idx = 0 if (min(zs) + max(zs)) / 2.0 < 0.0 else 1
        tenon, mortise = tenons[idx], mortises[idx]
        straddled = [f for f in (tenon.lo, tenon.hi) if min(zs) <= f <= max(zs)]
        assert len(straddled) == 1
        flank = straddled[0]
        crest = min(zs) if flank == tenon.lo else max(zs)
        root = max(zs) if flank == tenon.lo else min(zs)
        assert abs(crest - flank) == pytest.approx(spec.rib_height)
        assert root == pytest.approx(flank)  # lies flat on the flank: no sink
        wall = mortise.lo if flank == tenon.lo else mortise.hi
        assert abs(crest - wall) == pytest.approx(spec.rib_height - handles.MORTISE_CLEARANCE / 2.0)
        # the rib runs from RIB_END after the tenon start to RIB_END before its end
        assert rib.lo == pytest.approx(dims.tenon_y[0] + handles.RIB_END)
        assert rib.hi == pytest.approx(dims.tenon_y[1] - handles.RIB_END)
        assert rib.lo > min(y for _, y in mortise.poly) and rib.hi < max(y for _, y in mortise.poly)


@pytest.mark.parametrize(("radius", "length"), SIZES)
def test_rib_ends_stay_off_the_tenon_chamfer(radius: float, length: float) -> None:
    """Every rib stops ``RIB_END`` short of both tenon ends, and ``RIB_END``
    exceeds ``tenon_chamfer`` (also on the small rollers, where the chamfer
    is ``tenon_depth - 0.1``): the whole rib lies on the straight part of the
    tenon's end face.  The old 1.5 mm stop reached into the 2 mm chamfer and
    left paper-thin triangles in the boolean."""
    dims = _dims(radius, length)
    assert handles.RIB_END > dims.tenon_chamfer, (radius, length, dims.tenon_chamfer)
    assert handles.RIB_END > handles.TENON_CHAMFER
    lo, hi = dims.tenon_y
    for rib in _ribs(handles.pieces(handles.MALE, dims, contracts.HandleSpec())):
        assert rib.lo == pytest.approx(lo + handles.RIB_END)
        assert rib.hi == pytest.approx(hi - handles.RIB_END)
        assert rib.lo >= lo + dims.tenon_chamfer - 1e-9
        assert rib.hi <= hi - dims.tenon_chamfer + 1e-9


@pytest.mark.parametrize("rib_height", [0.25, 0.03, 0.6])
def test_rib_cross_section(rib_height: float) -> None:
    """A rib's cross-section (x, height above the flank): flat on the flank
    (minimum 0, no sink), ``rib_height`` high at most, ``min(RIB_LEAD,
    rib_height)`` high where it meets the tenon end face at x = -tenon_depth,
    ramping to full height at ``RIB_RAMP * tenon_depth`` and staying there to
    ``TENON_SINK``.  A rib already at full height at the end face
    (``rib_height <= RIB_LEAD``) has no ramp point: 4 corners, none collinear."""
    dims = handles.dimensions(contracts.BodySpec())
    spec = contracts.HandleSpec(rib_height=rib_height)
    ribs = _ribs(handles.pieces(handles.MALE, dims, spec))
    tenons = _tenons(handles.pieces(handles.MALE, dims, spec))
    lead = min(handles.RIB_LEAD, rib_height)
    dt = dims.tenon_depth
    ramp = lead < rib_height
    want = {(-dt, 0.0), (-dt, lead), (handles.TENON_SINK, rib_height), (handles.TENON_SINK, 0.0)}
    if ramp:
        want.add((-handles.RIB_RAMP * dt, rib_height))
    rounded = lambda pts: {(round(x, 9), round(off, 9)) for x, off in pts}  # noqa: E731
    for rib in ribs:
        idx = 0 if sum(z for _, z in rib.poly) < 0.0 else 1
        offsets, flank = _rib_offsets(rib, tenons[idx])
        assert flank in (tenons[idx].lo, tenons[idx].hi)
        heights = [off for _, off in offsets]
        assert min(heights) == pytest.approx(0.0), rib  # flat on the flank, no sink
        assert max(heights) == pytest.approx(rib_height), rib
        assert rounded(offsets) == rounded(want), rib
        at_tip = sorted(off for x, off in offsets if abs(x + dt) < 1e-9)
        assert at_tip == pytest.approx([0.0, lead]), rib
        assert len(rib.poly) == (5 if ramp else 4), rib
        n = len(rib.poly)
        for i in range(n):  # no collinear neighbour (the dropped ramp point)
            (x0, y0), (x1, y1), (x2, y2) = rib.poly[i], rib.poly[(i + 1) % n], rib.poly[(i + 2) % n]
            assert abs((x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)) > 1e-12, rib
        assert _is_simple(rib.poly)


# -------------------------------------------------------------- piece list shape


def test_piece_lists_have_the_documented_shape() -> None:
    dims = handles.dimensions(contracts.BodySpec())
    male = handles.pieces(handles.MALE, dims, contracts.HandleSpec())
    female = handles.pieces(handles.FEMALE, dims, contracts.HandleSpec())
    assert len(male) == 9
    assert [p.op for p in male] == ["add"] * 8 + ["sub"]
    assert len(female) == 5
    assert [p.op for p in female] == ["add"] * 2 + ["sub"] * 3
    bare = handles.pieces(handles.MALE, dims, contracts.HandleSpec(rib_height=0.0))
    assert len(bare) == 5
    assert [p.op for p in bare] == ["add"] * 4 + ["sub"]
    assert [p for p in bare if p.axis == "y"] == []
    for piece in (*male, *female, *bare):
        assert piece.op in ("add", "sub")
        assert piece.axis in ("x", "y", "z")
        assert len(piece.poly) >= 3
        assert piece.lo < piece.hi
        assert math.isfinite(piece.lo) and math.isfinite(piece.hi)
        assert all(math.isfinite(c) for pt in piece.poly for c in pt)
        assert all(type(c) is float for pt in piece.poly for c in pt)
        n = len(piece.poly)
        assert len(set(piece.poly)) == n  # no repeated vertex, so no repeated neighbour either
        assert all(piece.poly[i] != piece.poly[(i + 1) % n] for i in range(n))
        assert _is_simple(piece.poly)


def test_female_half_mirrors_the_male_half() -> None:
    """The shared pieces are the male ones mirrored at x = 0."""
    dims = handles.dimensions(contracts.BodySpec())
    male = handles.pieces(handles.MALE, dims, contracts.HandleSpec())
    female = handles.pieces(handles.FEMALE, dims, contracts.HandleSpec())
    m_body, m_plate, m_eye = male[0], male[1], male[-1]
    f_body, f_plate, f_eye = female[0], female[1], female[-1]
    # footprint: same points with x negated (as a set; the loop runs the other way)
    assert len(f_body.poly) == len(m_body.poly) == 6
    assert set(f_body.poly) == {(-x, y) for x, y in m_body.poly}
    assert set(f_body.poly) != set(m_body.poly)
    assert (f_body.lo, f_body.hi) == (m_body.lo, m_body.hi)
    assert handles.footprint(handles.FEMALE, dims) == [
        (-x, y) for x, y in handles.footprint(handles.MALE, dims)
    ][::-1]
    # end plate: the same tongue outline (no side to it), reversed to keep its sense
    tongue = handles.tongue_outline(dims)
    assert m_plate.poly == tuple(tongue)
    assert f_plate.poly == tuple(tongue[::-1])
    assert (m_plate.lo, m_plate.hi) == pytest.approx((dims.s, dims.plate_outer))
    assert (f_plate.lo, f_plate.hi) == pytest.approx((-dims.plate_outer, -dims.s))
    # eye: same outline, mirrored slice range
    assert m_eye.poly == tuple(handles.eye_outline())
    assert f_eye.poly == tuple(handles.eye_outline()[::-1])
    assert (m_eye.lo, m_eye.hi) == pytest.approx((dims.s - 1.0, dims.plate_outer + 1.0))
    assert (f_eye.lo, f_eye.hi) == pytest.approx((-dims.plate_outer - 1.0, -dims.s + 1.0))


def test_tenon_outline_is_a_chamfered_hexagon() -> None:
    dims = handles.dimensions(contracts.BodySpec())
    pts = handles.tenon_outline(dims)
    assert pts == [
        (-2.0, dims.tenon_y[0]), (0.5, dims.tenon_y[0]), (0.5, dims.tenon_y[1]),
        (-2.0, dims.tenon_y[1]), (-4.0, dims.tenon_y[1] - 2.0), (-4.0, dims.tenon_y[0] + 2.0),
    ]
    for radius, length in SIZES:
        d = _dims(radius, length)
        outline = handles.tenon_outline(d)
        assert len(outline) == 6 and len(set(outline)) == 6
        assert _is_simple(outline)
        assert min(x for x, _ in outline) == pytest.approx(-d.tenon_depth)
        assert max(x for x, _ in outline) == pytest.approx(handles.TENON_SINK)
        assert min(y for _, y in outline) == pytest.approx(d.tenon_y[0])
        assert max(y for _, y in outline) == pytest.approx(d.tenon_y[1])


def test_tongue_flanks_are_45_degrees() -> None:
    """From (0, +-WIDTH/2) down to the tip the outline drops exactly as much
    in y as it narrows in z, whatever the roller."""
    half = handles.WIDTH / 2.0
    for radius, length in SIZES:
        dims = _dims(radius, length)
        pts = handles.tongue_outline(dims)
        assert pts[0] == (dims.riser_top, -half) and pts[1] == (dims.riser_top, half)
        assert pts[2] == (0.0, half) and pts[-1] == (0.0, -half)
        y0, z0 = pts[3]  # first point on the tip
        assert y0 == pytest.approx(dims.tip_y)
        assert half - z0 == pytest.approx(-y0)
        assert abs(z0) == pytest.approx(dims.tip_half)
        if dims.tip_half > 1e-9:
            assert pts[4] == pytest.approx((dims.tip_y, -dims.tip_half))
            assert len(pts) == 6
        else:
            assert pts[3] == (dims.tip_y, 0.0) and len(pts) == 5
        assert _is_simple(pts)


# ----------------------------------------------------------------- print pose


@pytest.mark.parametrize(("radius", "length"), SIZES)
def test_print_pose_puts_the_handle_on_the_bed(radius: float, length: float) -> None:
    """print_bbox matches the probe, every solid corner lies inside it, and
    the solid touches all six faces of the box."""
    dims = handles.dimensions(_body(radius, length))
    for side, top in zip(handles.SIDES, PRINT_BBOX[(radius, length)]):
        lo, hi = handles.print_bbox(side, dims)
        assert lo == (0.0, 0.0, 0.0)
        assert hi == pytest.approx(top)
        assert hi[2] == pytest.approx(handles.WIDTH)
        assert hi[1] == pytest.approx(dims.grip_top - dims.tip_y)
        sx, sy, sz = handles.print_shift(side, dims)
        assert sx == pytest.approx(-(dims.tenon_depth if side == handles.MALE else dims.plate_outer))
        assert (sy, sz) == pytest.approx((dims.tip_y, -handles.WIDTH / 2.0))
        solid: list[tuple[float, float, float]] = []
        for piece in handles.pieces(side, dims, contracts.HandleSpec()):
            pts = [(x - sx, y - sy, z - sz) for x, y, z in _corners(piece)]
            if piece.op == "add":
                solid += pts
                for x, y, z in pts:
                    assert -1e-9 <= x <= hi[0] + 1e-9, (side, piece, x)
                    assert -1e-9 <= y <= hi[1] + 1e-9, (side, piece, y)
                    assert -1e-9 <= z <= hi[2] + 1e-9, (side, piece, z)
            else:
                # a cutting prism may stick out of the solid so the boolean
                # leaves no sliver, but never by more than CUT_OVERSHOOT
                for x, y, z in pts:
                    assert -CUT_OVERSHOOT - 1e-9 <= x <= hi[0] + CUT_OVERSHOOT + 1e-9, (side, piece, x)
                    assert -CUT_OVERSHOOT - 1e-9 <= y <= hi[1] + CUT_OVERSHOOT + 1e-9, (side, piece, y)
                    assert -CUT_OVERSHOOT - 1e-9 <= z <= hi[2] + CUT_OVERSHOOT + 1e-9, (side, piece, z)
        assert solid
        for axis in range(3):
            assert any(abs(p[axis]) <= 1e-9 for p in solid), (side, axis)  # on the bed / at 0
            assert any(abs(p[axis] - hi[axis]) <= 1e-9 for p in solid), (side, axis)  # far face


# ------------------------------------------------------------- invalid input


def test_unknown_side_is_rejected() -> None:
    dims = handles.dimensions(contracts.BodySpec())
    with pytest.raises(ValueError, match="side"):
        handles.footprint("left", dims)
    with pytest.raises(ValueError, match="side"):
        handles.pieces("left", dims, contracts.HandleSpec())
    with pytest.raises(ValueError, match="side"):
        handles.print_shift("left", dims)
    with pytest.raises(ValueError, match="side"):
        handles.print_bbox("left", dims)


@pytest.mark.parametrize(
    "body",
    [
        contracts.BodySpec(relief_height=24.485),  # >= radius
        contracts.BodySpec(relief_height=float("nan")),
        contracts.BodySpec(length=16.0),  # <= 2 * lip_end
    ],
)
def test_invalid_body_is_rejected(body: contracts.BodySpec) -> None:
    with pytest.raises(ValueError):
        handles.dimensions(body)


def test_handle_constants_are_what_the_design_says() -> None:
    """The constants the geometry silently relies on."""
    assert handles.SIDES == (handles.MALE, handles.FEMALE) == ("male", "female")
    assert handles.WIDTH == 24.0 and handles.GRIP_LENGTH == 64.0
    assert handles.EYE_RADIUS == contracts.BodySpec().bore_radius == 5.0
    assert handles.EYE_ARC_DEG == 10.0
    assert handles.TENON_Z == (-7.0, 7.0) and handles.TENON_Y == (9.0, 55.0)
    assert handles.HANDLE_FILE_NAMES == {"male": "打印滚筒把1.stl", "female": "打印滚筒把2.stl"}


@pytest.mark.parametrize("rib_height", ["nan", "inf", "-0.1", "0.61", "1.0"])
def test_pieces_rejects_invalid_rib_height(rib_height: str) -> None:
    """``pieces()`` validates the spec before building anything: a rib height
    that is not finite or outside 0 .. RIB_HEIGHT_MAX is a ValueError for both
    halves (a NaN used to slip through every comparison and hand back the
    rib-less 5-piece male list); ``rib_height = 0`` stays legal."""
    dims = handles.dimensions(contracts.BodySpec())
    spec = contracts.HandleSpec(rib_height=float(rib_height))
    with pytest.raises(ValueError, match="rib_height"):
        handles.pieces(handles.MALE, dims, spec)
    with pytest.raises(ValueError, match="rib_height"):
        handles.pieces(handles.FEMALE, dims, spec)
    bare = handles.pieces(handles.MALE, dims, contracts.HandleSpec(rib_height=0.0))
    assert len(bare) == 5
