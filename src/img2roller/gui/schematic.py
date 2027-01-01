"""Pure geometry for the roller side-view schematic (no GUI imports).

Turns the lathe profile of a :class:`img2roller.contracts.BodySpec` roller into
millimetre coordinates for a side view (axis horizontal) and maps millimetres
to canvas pixels with one uniform scale.  The window code (tkinter) only draws
the coordinates returned here; this module never imports tkinter.  The two
handle halves that are built to fit this roller come from
:mod:`img2roller.handles` (pure geometry as well).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from img2roller import contracts, handles


@dataclass(frozen=True)
class View:
    """Uniform millimetre -> canvas pixel mapping (y grows downwards on a canvas)."""

    scale: float      # pixels per mm
    cx: float         # canvas x of the axial origin
    cy: float         # canvas y of the roller axis

    def pt(self, x: float, y: float) -> tuple[float, float]:
        return (self.cx + x * self.scale, self.cy - y * self.scale)


def side_view(
    radius: float,
    length: float,
    relief_height: float = 0.42,
    print_height_mm: float | None = None,
) -> dict:
    """Geometry of the roller seen from the side, axis horizontal, in millimetres.

    The body is built exactly like the CLI builds it (``BodySpec.with_radius``
    plus ``relief_height``), so ``validate()`` errors propagate as
    ``ValueError``.  ``x`` is the axial position with the roller centred on 0
    (``x = d - length / 2``), ``y`` the radial position (+ up).

    Returns a dict with:
      outline     closed polygon ``[(x, y), ...]``: the upper half of
                  ``profile()``, traversed from the ``+length / 2`` end back
                  to the ``-length / 2`` end, then the same points mirrored
                  to ``-y`` and traversed forward, so the first and the last
                  point share ``x = +length / 2``
      band        ``(x0, x1, r)``: printable barrel between the two lips,
                  ``r = top_radius``
      print       ``(x0, x1, r)`` or None: axial extent of the picture copies
                  (centred on 0, ``print_height_mm`` tall) when
                  ``print_height_mm`` is a positive finite number
      bore        ``(x0, x1, r)``: the through bore, ``r = bore_radius``
      handles     ``{"male": [(x, y), ...], "female": [(x, y), ...]}``: the
                  grip block + riser outline of the two handle halves that
                  are built for this roller (``handles.footprint``), six
                  points each in the same coordinate system: the male half
                  on ``x >= 0`` (带榫), the female half mirrored on
                  ``x <= 0`` (带槽); both sit ``handles.RADIAL_CLEARANCE``
                  above the ink surface
      length, diameter (``2 * top_radius``), ``band_length``
    """
    body = contracts.BodySpec.with_radius(radius, length)
    body.relief_height = relief_height
    body.validate()
    half = body.length / 2.0
    upper = [(d - half, r) for r, d in body.profile()]
    outline = upper[::-1] + [(x, -y) for x, y in upper]
    top = body.top_radius
    band_half = body.band_length / 2.0
    dims = handles.dimensions(body)
    view: dict = {
        "outline": outline,
        "band": (-band_half, band_half, top),
        "print": None,
        "bore": (-half, half, body.bore_radius),
        "handles": {
            handles.MALE: list(handles.footprint(handles.MALE, dims)),
            handles.FEMALE: list(handles.footprint(handles.FEMALE, dims)),
        },
        "length": body.length,
        "diameter": 2.0 * top,
        "band_length": body.band_length,
    }
    if print_height_mm is not None and math.isfinite(print_height_mm) and print_height_mm > 0:
        view["print"] = (-print_height_mm / 2.0, print_height_mm / 2.0, top)
    return view


def fit_view(
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
    width_px: float,
    height_px: float,
    margin_px: float,
) -> View:
    """Largest uniform scale at which the millimetre box fits the canvas.

    ``margin_px`` of free space is kept on every side and the box is centred in
    the canvas::

        scale = min((width - 2m) / (x_max - x_min), (height - 2m) / (y_max - y_min))

    Raises ``ValueError`` when the box is degenerate (``x_max <= x_min`` or
    ``y_max <= y_min``) or the margins leave no usable room.
    """
    if x_max <= x_min or y_max <= y_min:
        raise ValueError("degenerate box: need x_min < x_max and y_min < y_max")
    room_x = width_px - 2.0 * margin_px
    room_y = height_px - 2.0 * margin_px
    if room_x <= 0 or room_y <= 0:
        raise ValueError(
            f"canvas too small: {width_px!r} x {height_px!r} leaves no room for margin {margin_px!r}"
        )
    scale = min(room_x / (x_max - x_min), room_y / (y_max - y_min))
    cx = width_px / 2.0 - (x_min + x_max) / 2.0 * scale
    cy = height_px / 2.0 + (y_min + y_max) / 2.0 * scale
    return View(scale=scale, cx=cx, cy=cy)
