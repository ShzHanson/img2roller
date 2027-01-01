"""Shared data contract between the image stage (plain Python) and the Blender job.

All lengths are millimetres.

Sheet coordinates (the flat picture that gets wrapped around the roller):

    s  arc length along the circumference, measured at the *ink* radius
       (``BodySpec.top_radius``), increasing with the angle theta;
    a  axial position, 0 at the middle of the roller.

A sheet point is put on the cylinder by::

    theta = s / top_radius
    (x, y, z) = (r * cos(theta), r * sin(theta), a)      # roller axis = +Z

``s`` is periodic with period ``BodySpec.circumference``.  A shape that crosses
the seam is traced as two pieces; each piece may extend a little beyond ``0`` /
``circumference`` (by a few pixels) and the two overlap there.  Values must never
be clamped to the period.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

Pt = tuple[float, float]
Loop = list[Pt]

#: barrel radius of the sample roller that came with the two handles and the pin
REFERENCE_RADIUS = 24.485
#: total length of that sample roller
DEFAULT_LENGTH = 78.0


def signed_area(loop: Iterable[Pt]) -> float:
    """Shoelace area; positive when the loop runs counter-clockwise."""
    pts = list(loop)
    return 0.5 * sum(
        pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
        for i in range(len(pts))
    )


def wrap_point(s: float, a: float, r: float, top_radius: float) -> tuple[float, float, float]:
    """Map a sheet point at radius ``r`` onto the cylinder (axis +Z, see module doc)."""
    theta = s / top_radius
    return (r * math.cos(theta), r * math.sin(theta), a)


@dataclass
class BodySpec:
    """Lathe profile of the roller body, mirrored at both ends (see :meth:`profile`).

    Defaults are the dimensions measured on the sample roller.  From each end
    face inwards: flat annulus, 45-degree chamfer up to ``neck_radius``, a neck
    of ``neck_radius`` ending at ``neck_end``, a small step to
    ``neck_step_radius``, then a 45-degree lip that reaches ``radius`` at
    ``lip_end``.  The barrel between the two lips is the printable band.
    """

    length: float = DEFAULT_LENGTH
    radius: float = REFERENCE_RADIUS
    relief_height: float = 0.42
    bore_radius: float = 5.0
    end_face_radius: float = 20.485
    neck_radius: float = 23.344
    neck_step_radius: float = 23.485
    neck_end: float = 7.0
    lip_end: float = 8.0
    segments: int = 720

    @classmethod
    def with_radius(cls, radius: float, length: float | None = None) -> "BodySpec":
        """Reference body with another barrel radius: the end features keep their offsets."""
        delta = radius - REFERENCE_RADIUS
        return cls(
            length=DEFAULT_LENGTH if length is None else length,
            radius=radius,
            end_face_radius=20.485 + delta,
            neck_radius=23.344 + delta,
            neck_step_radius=23.485 + delta,
        )

    @property
    def chamfer_end(self) -> float:
        """Axial position where the 45-degree end chamfer reaches ``neck_radius``."""
        return self.neck_radius - self.end_face_radius

    @property
    def top_radius(self) -> float:
        """Radius of the ink surface (barrel + relief)."""
        return self.radius + self.relief_height

    @property
    def band_length(self) -> float:
        """Axial length of the printable barrel between the two lips."""
        return self.length - 2.0 * self.lip_end

    @property
    def circumference(self) -> float:
        """Paper length covered by one full revolution (measured at the ink surface)."""
        return 2.0 * math.pi * self.top_radius

    def profile(self) -> list[Pt]:
        """Closed ``(r, d)`` loop of the lathe profile, ``d`` = distance from the bottom end face."""
        length, chamfer_end, neck_end, lip_end = (
            self.length,
            self.chamfer_end,
            self.neck_end,
            self.lip_end,
        )
        return [
            (self.bore_radius, 0.0),
            (self.end_face_radius, 0.0),
            (self.neck_radius, chamfer_end),
            (self.neck_radius, neck_end),
            (self.neck_step_radius, neck_end),
            (self.radius, lip_end),
            (self.radius, length - lip_end),
            (self.neck_step_radius, length - neck_end),
            (self.neck_radius, length - neck_end),
            (self.neck_radius, length - chamfer_end),
            (self.end_face_radius, length),
            (self.bore_radius, length),
        ]

    def validate(self) -> None:
        values = {
            "length": self.length,
            "bore_radius": self.bore_radius,
            "end_face_radius": self.end_face_radius,
            "neck_radius": self.neck_radius,
            "neck_step_radius": self.neck_step_radius,
            "radius": self.radius,
            "relief_height": self.relief_height,
            "chamfer_end": self.chamfer_end,
            "neck_end": self.neck_end,
            "lip_end": self.lip_end,
            "segments": self.segments,
        }
        # a hand-edited job.json can carry NaN / Infinity (Python's json accepts
        # them) and every comparison below is False for NaN
        bad = [f"{k}={v!r}" for k, v in values.items() if not math.isfinite(v)]
        if bad:
            raise ValueError(f"body dimensions must be finite numbers, got {', '.join(bad)}")
        if self.length <= 2 * self.lip_end:
            raise ValueError(f"body length {self.length} must exceed 2 * lip_end")
        radii = [
            self.bore_radius,
            self.end_face_radius,
            self.neck_radius,
            self.neck_step_radius,
            self.radius,
        ]
        if any(r <= 0 for r in radii) or radii != sorted(radii) or len(set(radii)) != len(radii):
            raise ValueError(
                "need 0 < bore_radius < end_face_radius < neck_radius < "
                f"neck_step_radius < radius, got {radii}"
            )
        if not 0 < self.chamfer_end < self.neck_end < self.lip_end:
            raise ValueError(
                f"need 0 < chamfer_end ({self.chamfer_end:.3f}) < neck_end ({self.neck_end}) "
                f"< lip_end ({self.lip_end})"
            )
        if self.relief_height <= 0:
            raise ValueError("relief_height must be positive")
        if self.relief_height >= self.radius:
            # taller than that and the sunk shells would reach the axis
            raise ValueError(
                f"relief_height {self.relief_height} must be smaller than the barrel radius {self.radius}"
            )
        if not 64 <= self.segments <= 20_000:
            raise ValueError(f"segments must be between 64 and 20000, got {self.segments!r}")


@dataclass
class ReliefSpec:
    """How the traced shapes are extruded onto the barrel."""

    sink: float = 0.10
    #: longest triangle edge allowed before the flat sheet is wrapped (mm)
    max_edge: float = 0.8

    def validate(self) -> None:
        if not (math.isfinite(self.sink) and math.isfinite(self.max_edge)):
            raise ValueError(f"relief values must be finite numbers, got sink={self.sink!r}, max_edge={self.max_edge!r}")
        if self.sink < 0:
            raise ValueError("relief sink must not be negative")
        if self.max_edge <= 0.05:
            raise ValueError("relief max_edge must be greater than 0.05 mm")


#: crush rib height of the handle joint that fits most printers (mm)
DEFAULT_RIB_HEIGHT = 0.25
#: largest crush rib height the joint accepts (mm)
RIB_HEIGHT_MAX = 0.6


@dataclass
class HandleSpec:
    """How the two matching handles are built (the geometry lives in ``img2roller.handles``).

    ``rib_height`` is how far the crush ribs on the tenons stand proud of the
    tenon flanks: 0 = the joint only locates, the halves slide freely; the
    default makes them hold by friction.
    """

    rib_height: float = DEFAULT_RIB_HEIGHT

    def validate(self) -> None:
        if not (math.isfinite(self.rib_height) and 0 <= self.rib_height <= RIB_HEIGHT_MAX):
            raise ValueError(f"handle rib_height must be between 0 and {RIB_HEIGHT_MAX}, got {self.rib_height!r}")


@dataclass
class Component:
    """One raised island: its outline plus the holes inside it (sheet coordinates, mm)."""

    outer: Loop
    holes: list[Loop] = field(default_factory=list)
    area_mm2: float = 0.0


@dataclass
class Outputs:
    """Files the Blender job has to write.  ``previews`` gets one render per path.

    ``handles`` (male first, then female) and ``assembled_preview`` are only
    filled when the job builds the handles (``JobSpec.handle``); they stay
    empty / ``None`` otherwise.
    """

    stl: str
    blend: str | None = None
    previews: list[str] = field(default_factory=list)
    #: ``upright`` = axis +Z standing on an end face; ``flat`` = axis +Y lying on the bed
    orientation: str = "upright"
    #: absolute paths of the two handle STL files, in the order male, female
    handles: list[str] = field(default_factory=list)
    #: absolute path of the assembled-preview PNG (roller + handles + pin)
    assembled_preview: str | None = None


@dataclass
class JobSpec:
    """Everything the Blender job needs, as plain data.

    ``handle`` turns on the two matching handles (``None`` = no handles); the
    handle STL paths then go to ``outputs.handles`` and both must be set
    together.  ``pin_stl`` is the reference pin, used only for the assembled
    preview.
    """

    name: str
    body: BodySpec
    relief: ReliefSpec
    components: list[Component]
    #: (s, a) of the picture centre, tells the preview camera where to look
    pattern_center: Pt = (0.0, 0.0)
    outputs: Outputs = field(default_factory=lambda: Outputs(stl=""))
    #: optional ``.npy`` file holding a float32 array of shape (N, 3, 3): relief
    #: triangles already wrapped onto the cylinder (axis +Z, ``a`` centred on 0),
    #: as produced by :func:`img2roller.relief.raster_relief_mesh`.  Built in
    #: addition to ``components``.
    relief_mesh: str | None = None
    #: sRGB ink colour (0-255 per channel) that tints the relief in the preview
    #: renders only; ``None`` renders the whole roller in one grey.
    ink_rgb: tuple[int, int, int] | None = None
    #: how the two matching handles are built; ``None`` = the job builds no handles
    handle: HandleSpec | None = None
    #: absolute path of the reference pin STL, shown in the assembled preview only
    pin_stl: str | None = None

    def validate(self) -> None:
        if not self.name:
            raise ValueError("job name must not be empty")
        if self.ink_rgb is not None and not (
            isinstance(self.ink_rgb, (tuple, list))
            and len(self.ink_rgb) == 3
            and all(type(v) is int and 0 <= v <= 255 for v in self.ink_rgb)
        ):
            raise ValueError(f"ink_rgb must be three ints in 0..255 or None, got {self.ink_rgb!r}")
        self.body.validate()
        self.relief.validate()
        if self.handle is not None:
            self.handle.validate()
        if bool(self.outputs.handles) != (self.handle is not None):
            raise ValueError("outputs.handles and handle must be set together")
        if self.body.relief_height + self.relief.sink >= self.body.top_radius:
            # the shells span [radius - sink, radius + relief_height]: kept inside the barrel
            raise ValueError(
                f"relief_height + sink ({self.body.relief_height} + {self.relief.sink}) must be smaller "
                f"than the ink surface radius {self.body.top_radius}"
            )
        if self.relief_mesh is not None and not self.relief_mesh:
            raise ValueError("relief_mesh must be None or a file path")
        # The job runs inside Blender, which has its own working directory: a
        # relative path would be resolved against that (here even against the
        # drive root), so the files would land where nobody looks for them.
        paths = [("outputs.stl", self.outputs.stl)]
        if self.outputs.blend:
            paths.append(("outputs.blend", self.outputs.blend))
        paths.extend((f"outputs.previews[{i}]", p) for i, p in enumerate(self.outputs.previews))
        paths.extend((f"outputs.handles[{i}]", p) for i, p in enumerate(self.outputs.handles))
        if self.outputs.assembled_preview:
            paths.append(("outputs.assembled_preview", self.outputs.assembled_preview))
        if self.relief_mesh:
            paths.append(("relief_mesh", self.relief_mesh))
        if self.pin_stl:
            paths.append(("pin_stl", self.pin_stl))
        for label, value in paths:
            if not Path(value).is_absolute():
                raise ValueError(f"{label} must be an absolute path, got {value!r}")
        if self.outputs.orientation not in ("upright", "flat"):
            raise ValueError("outputs.orientation must be 'upright' or 'flat'")
        if not self.outputs.stl:
            raise ValueError("outputs.stl must be set")
        for n, comp in enumerate(self.components):
            for kind, loops in (("outer", [comp.outer]), ("hole", comp.holes)):
                for loop in loops:
                    if len(loop) < 3:
                        raise ValueError(f"component {n} {kind} loop has fewer than 3 points")
                    if not all(math.isfinite(c) for pt in loop for c in pt):
                        raise ValueError(f"component {n} {kind} loop has non-finite points")
        if not all(math.isfinite(c) for c in self.pattern_center):
            raise ValueError("pattern_center must be finite")

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["pattern_center"] = list(self.pattern_center)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobSpec":
        def loops(raw: Any) -> list[Loop]:
            return [(float(x), float(y)) for x, y in raw]

        comps = [
            Component(
                outer=loops(c["outer"]),
                holes=[loops(h) for h in c.get("holes", [])],
                area_mm2=float(c.get("area_mm2", 0.0)),
            )
            for c in data["components"]
        ]
        out = data["outputs"]
        outputs = Outputs(
            stl=str(out["stl"]),
            blend=str(out["blend"]) if out.get("blend") else None,
            previews=[str(p) for p in out.get("previews", [])],
            orientation=str(out.get("orientation", "upright")),
            handles=[str(p) for p in out.get("handles", [])],
            assembled_preview=str(out["assembled_preview"]) if out.get("assembled_preview") else None,
        )
        job = cls(
            name=str(data["name"]),
            body=BodySpec(**data["body"]),
            relief=ReliefSpec(**data["relief"]),
            components=comps,
            pattern_center=(float(data["pattern_center"][0]), float(data["pattern_center"][1])),
            outputs=outputs,
            relief_mesh=str(data["relief_mesh"]) if data.get("relief_mesh") else None,
            ink_rgb=tuple(int(v) for v in data["ink_rgb"]) if data.get("ink_rgb") else None,
            handle=HandleSpec(**data["handle"]) if data.get("handle") else None,
            pin_stl=str(data["pin_stl"]) if data.get("pin_stl") else None,
        )
        job.validate()
        return job

    def write_json(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False), encoding="utf-8")

    @classmethod
    def read_json(cls, path: str | Path) -> "JobSpec":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
