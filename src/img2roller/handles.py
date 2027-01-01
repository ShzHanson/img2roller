"""Parametric handles for the roller: pure geometry, no Blender needed.

The roller sits with its axis along ``x``, centred on the origin; ``y`` points
up (away from the paper), ``z`` runs across the width.  Every handle is built
from the roller's size and consists of

* a grip block (``GRIP_LENGTH`` x ``WIDTH``: a hand size, never changes with
  the roller) standing on a riser that clears the ink surface by
  ``RADIAL_CLEARANCE``,
* an end plate (``PLATE_THICKNESS``) that starts ``AXIAL_CLEARANCE`` beyond
  the roller's end face and carries the pin in a teardrop-shaped eye centred
  on the roller axis (``y = 0, z = 0``).

The male half (``x >= 0``) protrudes two tenons through the mating plane
``x = 0``; the female half is its mirror image (``x -> -x``) with the matching
mortises.  Crush ribs on the tenon flanks make the joint hold by friction;
the two halves are pressed together and stay put.

Everything is described as a list of :class:`Piece` prisms -- a 2-D
cross-section extruded along one axis from ``lo`` to ``hi``.  The Blender
stage turns each piece into a boolean union (``add``) or difference (``sub``);
:func:`pieces` lists all ``add`` pieces first, then all ``sub`` pieces.

Print pose: a handle lies on its side, the ``z = -WIDTH / 2`` face on the
bed and ``z`` up, so the STL only has to be translated by
``-print_shift(side, dims)`` to sit on the bed (see :func:`print_bbox`).

The design was checked with a Blender boolean probe (manifold result, one
shell, no contact with the roller envelope, the two halves fit); the
measured reference values live in ``analysis/handles/reference/REFERENCE.md``
and are not part of the repository.

This module is imported inside Blender's own Python, so it may only depend on
the standard library and :mod:`img2roller.contracts`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import contracts

__all__ = [
    "MALE",
    "FEMALE",
    "SIDES",
    "WIDTH",
    "GRIP_LENGTH",
    "GRIP_THICKNESS",
    "PLATE_THICKNESS",
    "AXIAL_CLEARANCE",
    "RADIAL_CLEARANCE",
    "EYE_RADIUS",
    "EYE_ARC_DEG",
    "TENON_WIDTH",
    "TENON_Z",
    "TENON_Y",
    "TENON_SINK",
    "TENON_CHAMFER",
    "RIB_LEAD",
    "RIB_END",
    "RIB_RAMP",
    "MORTISE_CLEARANCE",
    "MORTISE_END",
    "MORTISE_DEEP",
    "HANDLE_FILE_NAMES",
    "Dimensions",
    "Piece",
    "dimensions",
    "footprint",
    "tongue_outline",
    "tenon_outline",
    "eye_outline",
    "pieces",
    "print_shift",
    "print_bbox",
]

Pt = tuple[float, float]

#: half with the protruding tenons -> file 打印滚筒把1.stl
MALE = "male"
#: half with the mortises -> file 打印滚筒把2.stl
FEMALE = "female"
SIDES = (MALE, FEMALE)
#: grip / end plate width along z
WIDTH = 24.0
#: grip length along y (hand size, does not depend on the roller)
GRIP_LENGTH = 64.0
#: nominal thickness of ONE grip half along x
GRIP_THICKNESS = 10.0
#: end plate thickness along x (the reference pin needs exactly this)
PLATE_THICKNESS = 6.0
#: roller end face -> inner face of the end plate
AXIAL_CLEARANCE = 1.0
#: roller ink surface -> underside of the riser and of the grip
RADIAL_CLEARANCE = 2.0
#: half of the roller bore (the reference pin's shaft is r = 4.9)
EYE_RADIUS = 5.0
#: degrees per eye arc segment; the roof closes at 45 degrees
EYE_ARC_DEG = 10.0
#: along z
TENON_WIDTH = 6.0
#: tenon centres along z
TENON_Z = (-7.0, 7.0)
#: tenon ends along y, measured from the grip's bottom end
TENON_Y = (9.0, 55.0)
#: how far a tenon is buried in the grip (overlap, keeps the union clean)
TENON_SINK = 0.5
#: 45-degree chamfer of both tenon tip corners (limited by tenon_depth)
TENON_CHAMFER = 2.0
#: height of a crush rib where it meets the tenon's end face (it ramps from
#: there to its full height): a rib starting at zero height would sit on the
#: "end face x flank" edge and leave paper-thin triangles in the boolean
RIB_LEAD = 0.05
#: a crush rib stops this far short of both tenon ends; must exceed
#: TENON_CHAMFER so the whole rib sits on the straight part of the end face
RIB_END = 3.0
#: a crush rib reaches full height this fraction of the depth from the tip
RIB_RAMP = 0.5
#: mortise wider than the tenon
MORTISE_CLEARANCE = 0.10
#: mortise longer than the tenon at both ends
MORTISE_END = 0.50
#: mortise deeper than the tenon
MORTISE_DEEP = 0.50
#: output file names of the two halves
HANDLE_FILE_NAMES = {MALE: "打印滚筒把1.stl", FEMALE: "打印滚筒把2.stl"}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


@dataclass(frozen=True)
class Dimensions:
    """All numbers that follow from the roller; see :func:`dimensions` for the rules."""

    #: body.radius + body.relief_height (ink surface radius)
    r_top: float
    #: x of the end plate's inner face = length / 2 + AXIAL_CLEARANCE
    s: float
    #: thickness of ONE grip half along x
    grip_half: float
    #: how far a tenon protrudes beyond the mating plane
    tenon_depth: float
    #: along y
    riser_thickness: float
    #: end plate reaches this far below the roller axis
    tip_depth: float
    #: half width of the end plate's flat tip
    tip_half: float
    #: underside of the riser and of the grip = r_top + RADIAL_CLEARANCE
    riser_y: float
    #: = -tip_depth
    tip_y: float
    #: = riser_y + riser_thickness
    riser_top: float
    #: = riser_y + GRIP_LENGTH
    grip_top: float
    #: x of the end plate's outer face = s + PLATE_THICKNESS
    plate_outer: float
    #: = min(TENON_CHAMFER, tenon_depth - 0.1)
    tenon_chamfer: float
    #: (riser_y + TENON_Y[0], riser_y + TENON_Y[1])
    tenon_y: tuple[float, float]
    #: TENON_Z
    tenon_z: tuple[float, float]


def dimensions(body: contracts.BodySpec) -> Dimensions:
    """Derive the handle dimensions from the roller ``body``.

    Raises ``ValueError`` for a body that does not validate (``body.validate()``
    runs first).

    Why the rules look like this:

    * ``s`` keeps the end plate ``AXIAL_CLEARANCE`` (1 mm) beyond the roller's
      end face, so the plate never touches the lathe body whatever its
      end features look like.
    * ``riser_y`` keeps the riser and the grip ``RADIAL_CLEARANCE`` (2 mm)
      above the ink surface: the relief never rubs on the handle, and the
      grip block simply moves up with a bigger roller.
    * The grip block itself is ``GRIP_LENGTH`` x ``WIDTH`` (64 x 24 mm, a
      hand size) for every roller; only the riser height changes with
      ``r_top``.
    * A short roller squeezes the handle: ``grip_half`` is at most half of
      ``s`` so the two halves still meet at ``x = 0`` without reaching the
      roller, and the tenon gets shallower with it so that at least 3 mm of
      material stay behind the mortise (``grip_half - tenon_depth >= 3``).
    * A big roller gets a thicker riser (6 mm at the reference size, growing
      to 10 mm with ``r_top``): the taller the grip sits above the roller,
      the more bending moment the riser has to take.
    * ``tip_depth``: the end plate reaches below the roller axis so it can
      carry the pin, but its tip must stay above the lowest point of the
      roller (the roller has to touch the paper first); on a small roller
      the plate is shortened to ``r_top - 3`` but never below 8 mm, on a
      large one ``tip_depth`` is capped at 12 mm (which makes the tip a
      single point, ``tip_half = 0``).
    """
    body.validate()
    r_top = body.radius + body.relief_height
    s = body.length / 2.0 + AXIAL_CLEARANCE
    grip_half = min(GRIP_THICKNESS, s / 2.0)
    tenon_depth = _clamp(grip_half - 3.0, 1.5, 4.0)
    riser_thickness = _clamp(6.0 + (r_top - 24.905) * 0.06, 6.0, 10.0)
    tip_depth = min(12.0, max(8.0, r_top - 3.0))
    riser_y = r_top + RADIAL_CLEARANCE
    return Dimensions(
        r_top=r_top,
        s=s,
        grip_half=grip_half,
        tenon_depth=tenon_depth,
        riser_thickness=riser_thickness,
        tip_depth=tip_depth,
        tip_half=WIDTH / 2.0 - tip_depth,
        riser_y=riser_y,
        tip_y=-tip_depth,
        riser_top=riser_y + riser_thickness,
        grip_top=riser_y + GRIP_LENGTH,
        plate_outer=s + PLATE_THICKNESS,
        tenon_chamfer=min(TENON_CHAMFER, tenon_depth - 0.1),
        tenon_y=(riser_y + TENON_Y[0], riser_y + TENON_Y[1]),
        tenon_z=TENON_Z,
    )


def _check_side(side: str) -> None:
    if side not in SIDES:
        raise ValueError(f"side must be one of {SIDES}, got {side!r}")


# ------------------------------------------------------------------- outlines
# Every outline is a closed polygon in a plane, listed as (a, b) pairs.


def footprint(side: str, dims: Dimensions) -> list[Pt]:
    """Outline of grip block + riser in the x-y plane (no end plate), as ``(x, y)``.

    The male half runs from the mating plane ``x = 0`` outwards; the female
    half is the same outline mirrored at ``x = 0`` (x negated, points listed
    in reverse so the loop keeps its sense).
    """
    _check_side(side)
    fp = [
        (0.0, dims.riser_y),
        (dims.plate_outer, dims.riser_y),
        (dims.plate_outer, dims.riser_top),
        (dims.grip_half, dims.riser_top),
        (dims.grip_half, dims.grip_top),
        (0.0, dims.grip_top),
    ]
    if side == MALE:
        return fp
    return [(-x, y) for x, y in fp][::-1]


def tongue_outline(dims: Dimensions) -> list[Pt]:
    """Outline of the end plate in the y-z plane, as ``(y, z)``; same on both halves.

    A rectangle from ``y = 0`` up to ``riser_top`` that narrows below the
    roller axis with two 45-degree flanks down to the flat tip at ``tip_y``.
    A large roller caps ``tip_depth`` at 12 mm (= ``WIDTH / 2``), which leaves
    no flat tip at all: the flanks meet in a single point.
    """
    half = WIDTH / 2.0
    pts = [(dims.riser_top, -half), (dims.riser_top, half), (0.0, half)]
    if dims.tip_half > 1e-9:
        pts += [(dims.tip_y, dims.tip_half), (dims.tip_y, -dims.tip_half)]
    else:
        pts.append((dims.tip_y, 0.0))
    pts.append((0.0, -half))
    return pts


def tenon_outline(dims: Dimensions) -> list[Pt]:
    """Outline of one tenon in the x-y plane, as ``(x, y)``: a hexagon.

    It spans ``x`` from ``-tenon_depth`` (the tip, beyond the mating plane)
    to ``TENON_SINK`` (buried in the grip so the union has no coplanar face)
    and ``y`` from ``tenon_y[0]`` to ``tenon_y[1]``; both tip corners are
    chamfered at 45 degrees by ``tenon_chamfer``.
    """
    dt, ch = dims.tenon_depth, dims.tenon_chamfer
    lo, hi = dims.tenon_y
    return [
        (-dt + ch, lo),
        (TENON_SINK, lo),
        (TENON_SINK, hi),
        (-dt + ch, hi),
        (-dt, hi - ch),
        (-dt, lo + ch),
    ]


def eye_outline() -> list[Pt]:
    """Outline of the pin eye in the y-z plane, as ``(y, z)``: a teardrop.

    A 270-degree arc of ``EYE_RADIUS`` (the roller bore; the pin shaft is
    slightly smaller) centred on the roller axis, closed by a 45-degree roof
    that points to ``+z`` -- upwards while the handle lies on its side in the
    printer.  Returns ``29`` points: the ``28`` end points of ``27`` arc
    segments plus the roof tip.
    """
    n = int(round(270.0 / EYE_ARC_DEG))
    pts: list[Pt] = []
    for k in range(n + 1):
        phi = math.radians(45.0 + EYE_ARC_DEG * k)
        pts.append((EYE_RADIUS * math.sin(phi), EYE_RADIUS * math.cos(phi)))
    pts.append((0.0, EYE_RADIUS * math.sqrt(2.0)))
    return pts


# --------------------------------------------------------------------- pieces


@dataclass(frozen=True)
class Piece:
    """One prism of a handle: ``poly`` extruded along ``axis`` from ``lo`` to ``hi``.

    The two coordinates of every ``poly`` point are the other two axes in
    their natural order: axis ``"z"`` -> ``(x, y)``, axis ``"x"`` ->
    ``(y, z)``, axis ``"y"`` -> ``(x, z)``.
    """

    #: ``"add"`` unions the prism onto the handle, ``"sub"`` cuts it out
    op: str
    #: ``"x"`` | ``"y"`` | ``"z"``: the prism is extruded along this axis from lo to hi
    axis: str
    #: cross-section in the plane perpendicular to axis
    poly: tuple[tuple[float, float], ...]
    lo: float
    hi: float


def _pts(poly) -> tuple[tuple[float, float], ...]:
    return tuple((float(x), float(y)) for x, y in poly)


def pieces(side: str, dims: Dimensions, spec: contracts.HandleSpec) -> tuple[Piece, ...]:
    """Prisms that build one handle half: all ``add`` pieces first, then all ``sub``.

    With the default ``HandleSpec`` (crush ribs 0.25 mm) the male half is
    9 pieces (8 add + 1 sub) and the female half 5 (2 add + 3 sub); without
    ribs (``rib_height = 0``) the male half is 5.  Raises ``ValueError`` for
    an unknown ``side`` or for a ``spec`` that does not validate (``rib_height``
    outside 0 .. ``RIB_HEIGHT_MAX`` or not finite).

    A crush rib is a prism along y that lies flat on one tenon flank: its
    cross-section (x, height above the flank) runs from the tenon's end face
    at ``RIB_LEAD`` (or ``rib_height`` when that is smaller) up a ramp to the
    full ``rib_height`` at ``RIB_RAMP * tenon_depth``, stays there to
    ``TENON_SINK`` and drops back to the flank; it spans y from ``lo +
    RIB_END`` to ``hi - RIB_END``.
    """
    _check_side(side)
    spec.validate()
    half = WIDTH / 2.0
    hw = TENON_WIDTH / 2.0
    dt = dims.tenon_depth
    lo, hi = dims.tenon_y

    # 1. grip block + riser
    out: list[Piece] = [Piece("add", "z", _pts(footprint(side, dims)), -half, half)]
    # 2. end plate (mirrored on the female half, loop reversed to keep its sense)
    tongue = _pts(tongue_outline(dims))
    if side == MALE:
        out.append(Piece("add", "x", tongue, dims.s, dims.plate_outer))
    else:
        out.append(Piece("add", "x", tongue[::-1], -dims.plate_outer, -dims.s))
    if side == MALE:
        # 3. tenons, each with a crush rib on both flanks
        tenon = _pts(tenon_outline(dims))
        rib_height = spec.rib_height
        for zc in dims.tenon_z:
            out.append(Piece("add", "z", tenon, zc - hw, zc + hw))
            if rib_height > 0:
                # the rib starts RIB_LEAD high at the end face (never at zero:
                # a zero-height start sits on the end-face edge and leaves
                # slivers in the boolean); no ramp point when it is already
                # at full height there
                lead = min(RIB_LEAD, rib_height)
                for sz in (-1.0, 1.0):
                    flank = zc + sz * hw
                    # (x, offset from the flank): flat on the flank, lead ->
                    # ramp -> full height, flat top, back down to the flank
                    rib = [(-dt, 0.0), (-dt, lead)]
                    if lead < rib_height:
                        rib.append((-RIB_RAMP * dt, rib_height))
                    rib += [(TENON_SINK, rib_height), (TENON_SINK, 0.0)]
                    poly = [(x, flank + sz * off) for x, off in rib]
                    if sz < 0:
                        poly = poly[::-1]
                    out.append(Piece("add", "y", _pts(poly), lo + RIB_END, hi - RIB_END))
    else:
        # 4. mortises: wider, longer and deeper than the tenon by the clearances
        for zc in dims.tenon_z:
            poly = [
                (-(dt + MORTISE_DEEP), lo - MORTISE_END),
                (1.0, lo - MORTISE_END),
                (1.0, hi + MORTISE_END),
                (-(dt + MORTISE_DEEP), hi + MORTISE_END),
            ]
            out.append(
                Piece(
                    "sub",
                    "z",
                    _pts(poly),
                    zc - (hw + MORTISE_CLEARANCE / 2.0),
                    zc + (hw + MORTISE_CLEARANCE / 2.0),
                )
            )
    # 5. the pin eye, cut 1 mm past both faces of the end plate
    eye = _pts(eye_outline())
    if side == MALE:
        out.append(Piece("sub", "x", eye, dims.s - 1.0, dims.plate_outer + 1.0))
    else:
        out.append(Piece("sub", "x", eye[::-1], -dims.plate_outer - 1.0, -dims.s + 1.0))
    return tuple(out)


# ----------------------------------------------------------------- print pose


def print_shift(side: str, dims: Dimensions) -> tuple[float, float, float]:
    """Translation from assembly to print pose: ``print = assembly - shift``.

    The handle lies on its side with the ``z = -WIDTH / 2`` face on the bed;
    the lowest point in ``x`` (tenon tip on the male half, outer plate face on
    the female half) and the plate tip in ``y`` move to ``0``.
    """
    _check_side(side)
    x_min = dims.tenon_depth if side == MALE else dims.plate_outer
    return (-x_min, dims.tip_y, -WIDTH / 2.0)


def print_bbox(side: str, dims: Dimensions) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Axis-aligned bounding box of the finished handle in the print pose.

    Returns ``(min corner, max corner)``; the min corner is the bed origin.
    """
    _check_side(side)
    top_x = dims.plate_outer + (dims.tenon_depth if side == MALE else 0.0)
    return (0.0, 0.0, 0.0), (top_x, dims.grip_top - dims.tip_y, WIDTH)
