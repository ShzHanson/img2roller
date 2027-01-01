"""Build the roller-stamp mesh from a job JSON inside Blender (background mode).

Usage::

    blender -b --factory-startup --disable-autoexec -P src/img2roller/blender_job.py -- <job.json>

Reads an :class:`img2roller.contracts.JobSpec`, models the lathe body plus every
traced component as independent closed shells (the relief prisms are extruded on
the flat sheet and then wrapped onto the ink cylinder; no booleans), optionally
merges a pre-wrapped raster relief mesh (``JobSpec.relief_mesh``, .npy of shape
(N, 3, 3)), and writes the requested outputs: binary STL, optional .blend,
optional Workbench previews.

Handles (``JobSpec.handle`` set): the two matching handle halves are derived
from the roller's size (:mod:`img2roller.handles`, pure geometry) and built here
with exact booleans -- every prism of ``handles.pieces`` is unioned onto or cut
out of the first one (:func:`build_handle`).  The result must be one closed
shell with positive volume, otherwise the job fails (:class:`HandleBuildError`).
Each half is exported in its print pose (:func:`export_handle_print_pose`) to
``Outputs.handles`` (male first, then female).  With ``Outputs.assembled_preview``
an orthographic Workbench render of roller + handles + reference pin
(:func:`render_assembled_preview`) is added; it is a nicety and never fails the
job.  The handles are built after the three roller previews and never enter the
.blend.

Handle coordinates (assembly pose, "H"): roller axis along x through the
origin, y up (away from the paper), z across the width; the male half sits at
``x >= 0``.  :func:`assembly_matrix` maps H onto the roller's output pose.

stdout protocol, one line each::

    [job] ...                      progress
    IMG2ROLLER_JOB_OK {json}       success
    IMG2ROLLER_JOB_FAILED <reason> failure (process exits non-zero)
"""
from __future__ import annotations

import json
import math
import sys
import time
import traceback
from pathlib import Path
from typing import Sequence

try:  # the Windows pipe encoding defaults to GBK; everything we print is UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bmesh  # noqa: E402
import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Matrix, Vector  # noqa: E402

from img2roller import contracts, handles  # noqa: E402


def log(msg: str) -> None:
    print(f"[job] {msg}", flush=True)


class ReliefNotClosed(RuntimeError):
    """The filled curve did not give a watertight shell (bad input polygon)."""


class HandleBuildError(RuntimeError):
    """The boolean build of a handle half did not give one closed shell."""


#: object colours of the assembled preview (Workbench, colour_type OBJECT)
HANDLE_RGBA = {
    handles.MALE: (0.93, 0.62, 0.20, 1.0),
    handles.FEMALE: (0.25, 0.62, 0.93, 1.0),
}
PIN_RGBA = (0.85, 0.15, 0.15, 1.0)


# ------------------------------------------------------- raster relief mesh


def load_relief_mesh(raw: str | None) -> np.ndarray | None:
    """Load and validate the optional pre-wrapped raster relief mesh (.npy)."""
    if not raw:
        return None
    path = Path(raw)
    if not path.is_file():
        raise ValueError(f"relief_mesh file not found: {path}")
    data = np.load(path, allow_pickle=False)
    if data.ndim != 3 or tuple(data.shape[1:]) != (3, 3):
        raise ValueError(f"relief_mesh must be a (N, 3, 3) array, got shape {data.shape}")
    if not np.isfinite(data).all():
        raise ValueError("relief_mesh contains non-finite vertices")
    return np.asarray(data, dtype=np.float64)


def merge_raster_mesh(master: bmesh.types.BMesh, tris: np.ndarray, name: str) -> None:
    """Append the pre-wrapped raster triangles to the master bmesh."""
    me = bpy.data.meshes.new(name)
    me.from_pydata(
        [tuple(v) for v in tris.reshape(-1, 3)],
        [],
        [(i, i + 1, i + 2) for i in range(0, 3 * len(tris), 3)],
    )
    master.from_mesh(me)
    bpy.data.meshes.remove(me)


# --------------------------------------------------------------------- body


def build_body_bm(body: contracts.BodySpec) -> bmesh.types.BMesh:
    """Lathe ``body.profile()`` around +Z: one quad per (segment, profile edge).

    Vertex z is ``d - length / 2`` so the roller is centred on the origin and
    the axis runs along +Z.
    """
    prof = body.profile()
    segs = int(body.segments)
    half = body.length / 2.0
    bm = bmesh.new()
    rings = []
    for r, d in prof:
        z = d - half
        ring = []
        for j in range(segs):
            t = 2.0 * math.pi * j / segs
            ring.append(bm.verts.new((r * math.cos(t), r * math.sin(t), z)))
        rings.append(ring)
    n = len(prof)
    for k in range(n):
        kn = (k + 1) % n
        for j in range(segs):
            jn = (j + 1) % segs
            bm.faces.new((rings[k][j], rings[k][jn], rings[kn][jn], rings[kn][j]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    return bm


# ------------------------------------------------------------------- reliefs


def make_relief_bm(
    comp: contracts.Component,
    name: str,
    body: contracts.BodySpec,
    relief: contracts.ReliefSpec,
) -> bmesh.types.BMesh:
    """Extrude one component on the flat sheet, then wrap it onto the cylinder.

    Raises :class:`ReliefNotClosed` when the curve fill does not produce a
    watertight shell (e.g. self-intersecting input polygon) or nothing at all
    (degenerate outline such as a collinear loop).
    """
    extrude = (body.relief_height + relief.sink) / 2.0
    top_radius = body.top_radius

    cu = bpy.data.curves.new(name, "CURVE")
    cu.dimensions = "2D"
    cu.fill_mode = "BOTH"
    cu.extrude = extrude
    cu.resolution_u = 1
    for loop in [comp.outer, *comp.holes]:
        sp = cu.splines.new("POLY")
        sp.points.add(len(loop) - 1)
        sp.points.foreach_set("co", [c for (s, a) in loop for c in (s, a, 0.0, 1.0)])
        sp.use_cyclic_u = True
    ob = bpy.data.objects.new(name, cu)
    bpy.context.scene.collection.objects.link(ob)
    bm = bmesh.new()
    me = None
    try:
        dg = bpy.context.evaluated_depsgraph_get()
        me = bpy.data.meshes.new_from_object(ob.evaluated_get(dg))
        bm.from_mesh(me)
        # a degenerate outline (e.g. a zero-length loop of identical points)
        # yields no shell at all: either 0 verts, or only loose verts without a
        # single face (Blender's fill never returns a truly 0-vert mesh here).
        # Refuse both, so run() records the skip instead of merging stray
        # vertices into the master mesh.
        if not len(bm.verts) or not len(bm.faces):
            raise ReliefNotClosed("curve fill produced an empty mesh")
    except Exception:
        bm.free()
        raise
    finally:
        # temporary object / curve / mesh must never leak, on any path
        if me is not None:
            bpy.data.meshes.remove(me)
        bpy.data.objects.remove(ob)
        bpy.data.curves.remove(cu)

    # cap and wall vertices come out duplicated; without the merge the prism
    # is not a closed shell
    bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-5)
    bmesh.ops.triangulate(
        bm, faces=bm.faces[:], quad_method="BEAUTY", ngon_method="BEAUTY"
    )
    # watertight check BEFORE subdividing: a broken fill (pinched outlines from
    # raster tracing, self-intersections) otherwise explodes the loop below
    bad = [e for e in bm.edges if len(e.link_faces) != 2]
    if bad:
        bm.free()
        raise ReliefNotClosed(f"{len(bad)} edges without exactly 2 faces")
    # long straight sheet edges would wrap into chords: split them in place
    #: circuit breaker - healthy runs halve the longest long-edge every round
    #: (their count grows until the last round), so a stuck maximum means the
    #: fill will never converge
    max_faces = 400_000
    prev_max: float | None = None
    stall = 0
    for _ in range(24):
        long_edges = [e for e in bm.edges if e.calc_length() > relief.max_edge]
        if not long_edges:
            break
        longest = max(e.calc_length() for e in long_edges)
        if prev_max is not None and not longest < prev_max:
            stall += 1
            if stall >= 3:  # not shrinking: the fill will never converge
                bm.free()
                raise ReliefNotClosed("subdivision did not converge")
        else:
            stall = 0
        prev_max = longest
        bmesh.ops.subdivide_edges(bm, edges=long_edges, cuts=1, use_grid_fill=True)
        bmesh.ops.triangulate(
            bm,
            faces=[f for f in bm.faces if len(f.verts) > 3],
            quad_method="BEAUTY",
            ngon_method="BEAUTY",
        )
        if len(bm.faces) > max_faces:
            bm.free()
            raise ReliefNotClosed("subdivision did not converge")

    # same watertight check again AFTER subdividing: degenerate slivers from a
    # bad fill can tear open under the splits, and the wrap would bake that
    # hole into the print
    bad = [e for e in bm.edges if len(e.link_faces) != 2]
    if bad:
        bm.free()
        raise ReliefNotClosed(f"{len(bad)} edges without exactly 2 faces after subdivision")

    # wrap: z in [-extrude, extrude] -> radius in [radius - sink, top_radius]
    base_r = top_radius - extrude
    for v in bm.verts:
        s, a, z = v.co.x, v.co.y, v.co.z
        rad = base_r + z
        theta = s / top_radius
        v.co = (rad * math.cos(theta), rad * math.sin(theta), a)
    return bm


def merge_relief(master: bmesh.types.BMesh, relief_bm: bmesh.types.BMesh, name: str) -> None:
    """Append one wrapped relief into the master bmesh, then free it."""
    tmp = bpy.data.meshes.new(name)
    relief_bm.to_mesh(tmp)
    master.from_mesh(tmp)
    bpy.data.meshes.remove(tmp)
    relief_bm.free()


def orient_master(bm: bmesh.types.BMesh, body: contracts.BodySpec, orientation: str) -> None:
    """Bake the print pose into the vertices (mesh stays at the origin)."""
    if orientation == "upright":  # axis +Z, bottom end face on z = 0
        shift = body.length / 2.0
        for v in bm.verts:
            v.co.z += shift
    else:  # flat: axis +Y, lying on the bed (lowest point of the barrel at z = 0)
        top = body.top_radius
        for v in bm.verts:
            x, y, z = v.co
            v.co = (x, z, -y + top)


def ensure_nonempty(bm: bmesh.types.BMesh) -> None:
    """Refuse an empty master mesh: its bounds would be +/-inf and the STL empty."""
    if not len(bm.verts):
        raise ValueError("empty mesh: nothing was built")


def bm_bounds(bm: bmesh.types.BMesh) -> tuple[list[float], list[float]]:
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for v in bm.verts:
        co = v.co
        for i in range(3):
            c = co[i]
            if c < lo[i]:
                lo[i] = c
            if c > hi[i]:
                hi[i] = c
    return lo, hi


# ------------------------------------------------------------------- handles
# Coordinates of the handles ("H", assembly pose): roller axis along x through
# the origin, y up, z across the width (see img2roller.handles).


def piece_object(piece: handles.Piece, name: str) -> bpy.types.Object:
    """One prism of :func:`img2roller.handles.pieces` as a linked mesh object.

    ``piece.axis`` is the extrusion axis and ``piece.poly`` the cross-section
    perpendicular to it; the two coordinates of a polygon point are the other
    two axes in their natural order ("z" -> (x, y), "x" -> (y, z), "y" -> (x,
    z)).  Vertices = the polygon once on the ``lo`` and once on the ``hi``
    plane; faces = the two end caps (n-gons) plus one quad per polygon edge,
    with the normals recalculated to point outwards.
    """
    ax = "xyz".index(piece.axis)
    others = [i for i in range(3) if i != ax]
    n = len(piece.poly)
    verts = []
    for a in (piece.lo, piece.hi):
        for p in piece.poly:
            v = [0.0, 0.0, 0.0]
            v[ax] = a
            v[others[0]] = p[0]
            v[others[1]] = p[1]
            verts.append(tuple(v))
    faces = [list(range(n))[::-1], list(range(n, 2 * n))]
    for i in range(n):
        j = (i + 1) % n
        faces.append([i, j, n + j, n + i])
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(me)
    bm.free()
    return ob


def boolean_apply(target: bpy.types.Object, tool: bpy.types.Object, operation: str) -> None:
    """Apply one exact boolean (``"UNION"``, ``"DIFFERENCE"``, ...) to ``target`` in place.

    Runs through a modifier plus a depsgraph evaluation, not bpy.ops: the
    evaluated mesh replaces ``target``'s data and the ``tool`` object is removed.
    """
    mod = target.modifiers.new(name="bool", type="BOOLEAN")
    mod.operation = operation
    mod.object = tool
    mod.solver = "EXACT"
    dg = bpy.context.evaluated_depsgraph_get()
    me = bpy.data.meshes.new_from_object(target.evaluated_get(dg))
    old = target.data
    target.modifiers.remove(mod)
    target.data = me
    bpy.data.meshes.remove(old)
    tool_mesh = tool.data
    bpy.data.objects.remove(tool, do_unlink=True)
    if tool_mesh.users == 0:  # the cutting prism is spent: no orphan mesh
        bpy.data.meshes.remove(tool_mesh)


def _count_shells(bm: bmesh.types.BMesh) -> int:
    """Connected components of a bmesh (vertices joined by edges)."""
    seen: set[bmesh.types.BMVert] = set()
    shells = 0
    for v in bm.verts:
        if v in seen:
            continue
        shells += 1
        seen.add(v)
        stack = [v]
        while stack:
            cur = stack.pop()
            for e in cur.link_edges:
                other = e.other_vert(cur)
                if other not in seen:
                    seen.add(other)
                    stack.append(other)
    return shells


def build_handle(side: str, dims: handles.Dimensions, spec: contracts.HandleSpec) -> bpy.types.Object:
    """One handle half in the assembly pose, named ``handle_<side>``.

    The first piece of :func:`img2roller.handles.pieces` becomes the object,
    every following piece is unioned onto it ("add" -> UNION) or cut out ("sub"
    -> DIFFERENCE).  The result must have exactly two faces on every edge, one
    connected shell and a positive signed volume; otherwise the object is
    removed again and :class:`HandleBuildError` is raised.
    """
    pieces = handles.pieces(side, dims, spec)
    it = iter(pieces)
    ob = piece_object(next(it), f"handle_{side}")
    for k, piece in enumerate(it):
        boolean_apply(
            ob, piece_object(piece, f"handle_{side}_piece{k}"),
            "UNION" if piece.op == "add" else "DIFFERENCE",
        )
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    try:
        n_bad = sum(1 for e in bm.edges if len(e.link_faces) != 2)
        n_shell = _count_shells(bm)
        vol = bm.calc_volume(signed=True)
    finally:
        bm.free()
    if n_bad or n_shell != 1 or not vol > 0:
        bpy.data.objects.remove(ob, do_unlink=True)
        raise HandleBuildError(
            f"{side} handle is not one closed shell: "
            f"{n_bad} bad edges, {n_shell} shells, volume {vol:.1f} mm3"
        )
    ob.name = f"handle_{side}"
    ob.data.name = f"handle_{side}"
    return ob


def export_handle_print_pose(ob: bpy.types.Object, side: str, dims: handles.Dimensions, path: Path) -> dict:
    """Write one built handle half as a binary STL lying on its side (print pose).

    The object and its mesh are copied; every vertex of the copy is moved by
    ``-handles.print_shift(side, dims)`` (vertex coordinates only, the object
    stays untransformed), so the handle rests on the bed with the minimum
    corner of its bounding box at the origin.  The copy is triangulated
    (BEAUTY) before exporting: the n-gons the exact boolean leaves behind
    (the eye's chord vertices) would otherwise be split by the exporter's
    default triangulation, which makes paper-thin triangles on some rollers.
    Only the copy is selected for the same ``wm.stl_export`` call the roller
    uses; afterwards the copy is removed.  Returns ``{"side", "path",
    "triangles", "volume_mm3", "bbox_mm"}`` (``bbox_mm`` = min / max corner in
    print pose, 4 decimals).
    """
    path = Path(path)
    sx, sy, sz = handles.print_shift(side, dims)
    me = ob.data.copy()
    for v in me.vertices:
        v.co.x -= sx
        v.co.y -= sy
        v.co.z -= sz
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.triangulate(bm, faces=bm.faces[:], quad_method="BEAUTY", ngon_method="BEAUTY")
    vol = bm.calc_volume(signed=True)  # the same before and after triangulating
    bm.to_mesh(me)
    bm.free()
    me.update()
    copy = bpy.data.objects.new(f"handle_{side}_print", me)
    bpy.context.scene.collection.objects.link(copy)
    try:
        for o in bpy.data.objects:
            o.select_set(False)
        copy.select_set(True)
        bpy.context.view_layer.objects.active = copy
        bpy.ops.wm.stl_export(
            filepath=str(path), export_selected_objects=True, ascii_format=False
        )
        triangles = len(me.polygons)  # triangulated above: every face is a triangle
        co = np.empty(len(me.vertices) * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3).astype(np.float64)
        lo, hi = co.min(axis=0), co.max(axis=0)
    finally:
        bpy.data.objects.remove(copy, do_unlink=True)
        bpy.data.meshes.remove(me)
    # "+ 0.0" turns a rounded negative zero (a vertex at -1e-9) into 0.0
    corner = lambda cs: [round(float(c), 4) + 0.0 for c in cs]  # noqa: E731
    return {
        "side": side,
        "path": str(path),
        "triangles": int(triangles),
        "volume_mm3": round(float(vol), 3),
        "bbox_mm": [corner(lo), corner(hi)],
    }


# ------------------------------------------------------- blend and rendering


def add_camera(
    scene, target: Vector, distance: float, azimuth_deg: float, elevation_deg: float, name: str
) -> bpy.types.Object:
    cam_data = bpy.data.cameras.new(name)
    cam_data.lens = 50
    cam = bpy.data.objects.new(name, cam_data)
    scene.collection.objects.link(cam)
    d = math.radians(azimuth_deg)
    e = math.radians(elevation_deg)
    offset = Vector(
        (math.cos(e) * math.cos(d), math.cos(e) * math.sin(d), math.sin(e))
    ) * distance
    cam.location = target + offset
    cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
    return cam


BODY_RGBA = (0.75, 0.78, 0.85, 1.0)


def setup_workbench(scene, *, vertex_colours: bool = False) -> None:
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.color_type = "VERTEX" if vertex_colours else "SINGLE"
    scene.display.shading.single_color = (0.75, 0.78, 0.85)
    scene.display.shading.show_cavity = True
    scene.display.shading.cavity_type = "BOTH"
    scene.display.shading.show_shadows = True
    scene.render.film_transparent = False
    scene.world = bpy.data.worlds.new("W")
    scene.world.color = (0.12, 0.12, 0.13)
    scene.view_settings.view_transform = "Standard"


def relief_face_mask(me, body: contracts.BodySpec, orientation: str) -> np.ndarray:
    """True for every polygon that belongs to a raised island.

    Decided by geometry, not by polygon order (triangulation moves half of
    the body triangles to the end of the list): only relief polygons have a
    vertex above the base radius, where their top sits.
    """
    co = np.empty(len(me.vertices) * 3, dtype=np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    if orientation == "flat":  # axis +Y after orient_master()
        radial = np.hypot(co[:, 0], co[:, 2] - body.top_radius)
    else:  # upright: axis +Z
        radial = np.hypot(co[:, 0], co[:, 1])
    above = radial > body.radius + 0.2 * body.relief_height
    loop_vi = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", loop_vi)
    starts = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_start", starts)
    return np.maximum.reduceat(above[loop_vi], starts)


def set_ink_colours(me, is_relief: np.ndarray, ink_rgb) -> None:
    """Grey body, ink-coloured relief.

    Workbench shows a corner colour attribute when ``color_type`` is VERTEX.
    The attribute does not reach the STL (binary STL has no colours).
    """
    totals = np.empty(len(me.polygons), dtype=np.int32)
    me.polygons.foreach_get("loop_total", totals)
    body = np.array(BODY_RGBA, dtype=np.float32)
    ink = np.array([v / 255.0 for v in ink_rgb] + [1.0], dtype=np.float32)
    rgba = np.where(np.repeat(is_relief, totals)[:, None], ink, body).astype(np.float32)
    attr = me.color_attributes.new(name="Col", type="BYTE_COLOR", domain="CORNER")
    attr.data.foreach_set("color_srgb", rgba.ravel())  # sRGB in = what the render shows
    me.color_attributes.active_color_index = 0
    me.color_attributes.render_color_index = 0


def preview_views(job: contracts.JobSpec) -> list[tuple[float, float, float]]:
    """(azimuth deg, elevation deg, zoom) of the three previews:
    overview, pattern close-up, overview of the back."""
    theta_c = math.degrees(job.pattern_center[0] / job.body.top_radius)
    return ((theta_c - 35.0, 28.0, 1.0), (theta_c, 8.0, 0.70), (theta_c + 150.0, 28.0, 1.0))


#: Preview camera: 50 mm lens on a 36 mm sensor, 4:3 frame.
_LENS_MM, _SENSOR_W_MM, _SENSOR_H_MM = 50.0, 36.0, 27.0


def fit_distance(body: contracts.BodySpec, orientation: str, azimuth_deg: float, elevation_deg: float) -> float:
    """Camera distance at which the whole roller fits the frame with 12 % margin.

    Perspective included: the rim nearer the camera looms larger, so a flat
    projection would crop it.  The silhouette is bounded by four rims (both
    ends and both edges of the print band).  A rim point ``p`` relative to the
    roller centre is inside the frame when ``distance >= p.d + f * |p.x| / hx``
    (and the same with ``y`` and ``hy``), so the maximum over all points is
    the smallest distance that fits everything.
    """
    az, el = math.radians(azimuth_deg), math.radians(elevation_deg)
    d = Vector((math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)))  # centre -> camera
    right = Vector((-math.sin(az), math.cos(az), 0.0))
    up = d.cross(right)
    axis = Vector((0.0, 1.0, 0.0)) if orientation == "flat" else Vector((0.0, 0.0, 1.0))
    u1 = axis.orthogonal().normalized()
    u2 = axis.cross(u1)
    hx = _SENSOR_W_MM / 2.0 / 1.12
    hy = _SENSOR_H_MM / 2.0 / 1.12
    half_band, half_len = body.band_length / 2.0, body.length / 2.0
    need = 0.0
    for axial, radius in ((-half_len, body.neck_step_radius), (-half_band, body.top_radius),
                          (half_band, body.top_radius), (half_len, body.neck_step_radius)):
        for k in range(24):
            t = 2.0 * math.pi * k / 24.0
            p = axis * axial + (u1 * math.cos(t) + u2 * math.sin(t)) * radius
            need = max(need, p.dot(d) + _LENS_MM * max(abs(p.dot(right)) / hx, abs(p.dot(up)) / hy))
    return need


#: Preview sizes tried in order: a frame that comes out empty or half-drawn
#: (integrated GPU losing the device on a big mesh) is retried smaller.
_PREVIEW_SIZES = ((1600, 1200), (1024, 768), (640, 480))


def frame_report(path, width: float, height: float) -> dict:
    """Load a rendered PNG and measure it (fractions of all pixels)."""
    img = bpy.data.images.load(str(path), check_existing=False)
    try:
        px = np.empty(len(img.pixels), dtype=np.float32)
        img.pixels.foreach_get(px)
    finally:
        bpy.data.images.remove(img)
    rgb = px.reshape(-1, 4)[:, :3]
    w, h = int(width), int(height)
    rows = rgb.reshape(h, w, 3)
    k = 16
    corners = np.concatenate([rows[:k, :k].reshape(-1, 3), rows[:k, -k:].reshape(-1, 3),
                              rows[-k:, :k].reshape(-1, 3), rows[-k:, -k:].reshape(-1, 3)])
    background = np.median(corners, axis=0)
    foreground = np.abs(rgb - background).max(axis=1) > 0.04
    black = rgb.max(axis=1) < 0.01          # never produced by a working render
    return {"foreground": float(foreground.mean()), "black": float(black.mean()),
            "background": [float(v) for v in background]}


def frame_ok(report: dict) -> tuple[bool, str]:
    """(ok, reason): is this frame a complete render with the roller in it?"""
    if "error" in report:
        return False, str(report["error"])
    if report["black"] > 0.005:
        return False, f"frame not fully drawn ({report['black']:.1%} black)"
    if report["foreground"] < 0.02:
        return False, f"no subject visible ({report['foreground']:.1%})"
    return True, ""


def render_frame(scene, path, width: int, height: int) -> dict:
    scene.render.resolution_x, scene.render.resolution_y = width, height
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    if not Path(path).is_file():
        return {"error": "no file written"}
    return frame_report(path, width, height)


def _render_ladder(scene, path: Path, label: str, sizes: Sequence[tuple[int, int]] = _PREVIEW_SIZES) -> dict:
    """Render one frame through the size ladder until :func:`frame_ok` accepts it.

    Returns the entry ``{"path", "ok", "resolution", "attempts"}`` plus
    ``reason`` when every size was rejected (the file is then removed).  Any
    exception from a render counts as a rejected attempt; nothing is raised.
    """
    entry: dict = {"path": str(path), "ok": False, "resolution": None, "attempts": 0}
    reason = "not attempted"
    for width, height in sizes:
        entry["attempts"] += 1
        log(f"render {label} {width}x{height}")
        try:
            report = render_frame(scene, path, width, height)
        except Exception as exc:  # a preview is a nicety; never fail the job for it
            report = {"error": f"{type(exc).__name__}: {exc}"}
        ok, reason = frame_ok(report)
        if ok:
            entry.update(ok=True, resolution=[width, height])
            break
        log(f"render {label} rejected: {reason}")
    if not entry["ok"]:
        path.unlink(missing_ok=True)
        entry["reason"] = reason
    return entry


def render_previews(scene, job: contracts.JobSpec, target: Vector, distance: float) -> list[dict]:
    views = preview_views(job)
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    results: list[dict] = []
    total = len(job.outputs.previews)
    for i, raw in enumerate(job.outputs.previews):
        az, el, zoom = views[i % len(views)]
        path = Path(raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        cam = add_camera(scene, target, distance * zoom, az, el, f"preview_cam_{i}")
        scene.camera = cam
        results.append(_render_ladder(scene, path, f"{i + 1}/{total} azimuth={az:.1f} elev={el:.1f}"))
    return results


# ----------------------------------------------------------- assembled preview


def assembly_matrix(orientation: str, body: contracts.BodySpec) -> Matrix:
    """4x4 matrix that maps handle coordinates ("H") onto the roller's output pose.

    H is the pose the handles are built and used in: roller axis along x
    through the origin, y up (away from the paper), z across the width.
    ``upright`` output has the axis along +Z standing on the bottom end face
    (centre at z = length / 2): ``W = (-h.z, h.y, h.x) + (0, 0, L / 2)``.
    ``flat`` output has the axis along +Y resting on the bed (axis line at
    x = 0, z = top_radius): ``W = (h.z, h.x, h.y) + (0, 0, top_radius)``.  In
    both the pin-eye centre ``(+-(s + PLATE_THICKNESS / 2), 0, 0)`` lands on
    the roller axis.
    """
    if orientation == "flat":
        rot = Matrix(((0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)))
        offset = Vector((0.0, 0.0, body.top_radius))
    else:
        rot = Matrix(((0.0, 0.0, -1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0)))
        offset = Vector((0.0, 0.0, body.length / 2.0))
    m = rot.to_4x4()
    m.translation = offset
    return m


#: reference pin: distance from the tip face to the Ø10 circle on its cone.
#: Measured on ``assets/pin.stl``: tip face z = -40, 1 mm chamfer to the r = 4.9
#: shaft, shaft to z = -50.333, cone r 4.9 -> 7 to z = -55 (the Ø10 circle sits
#: 0.222 mm into the cone, at z = -50.556), head to z = -58.
PIN_TIP_TO_EYE_CIRCLE = 10.556


def pin_matrix(side: str, dims: handles.Dimensions) -> Matrix:
    """Pose of the reference pin (``JobSpec.pin_stl``) in handle coordinates (H).

    The pin STL lies along z centred on (x = 0, y = 200): tip face at z = -40
    pointing to +z, head at z = -58.  It is turned tip-first towards the
    roller so that the Ø10 circle on its cone stops on the outer face of the
    end plate (x = ``plate_outer``) and the tip goes into the roller bore;
    with ``x_tip = plate_outer - PIN_TIP_TO_EYE_CIRCLE`` a pin vertex (a, b, c)
    lands at ``H = (x_tip - 40 - c, b - 200, a)``.  The female half is the
    same turned 180 degrees about H's y axis: ``(-x, y, -z)``.
    """
    if side not in handles.SIDES:
        raise ValueError(f"side must be one of {handles.SIDES}, got {side!r}")
    m = Matrix(((0.0, 0.0, -1.0), (0.0, 1.0, 0.0), (1.0, 0.0, 0.0))).to_4x4()
    m.translation = Vector((dims.plate_outer - PIN_TIP_TO_EYE_CIRCLE - 40.0, -200.0, 0.0))
    if side == handles.FEMALE:
        m = Matrix.Diagonal((-1.0, 1.0, -1.0, 1.0)) @ m
    return m


#: view direction of the assembled preview in handle coordinates (male side, above, front)
_ASSEMBLED_VIEW_H = Vector((1.0, 0.75, 0.95))


def _assembly_extent(
    objects: Sequence[bpy.types.Object], right: Vector, up: Vector
) -> tuple[Vector, Vector, float, float, float, float]:
    """World-space bounds of the mesh objects and their extent in the image plane.

    Returns ``(lo, hi, u_lo, u_hi, v_lo, v_hi)``: min / max corner of the union
    of the objects' world-space bounding boxes, and the smallest / largest
    projection of every transformed vertex onto ``right`` and ``up`` -- the
    actual silhouette, which for rotated objects is noticeably smaller than
    the projected boxes (the handles are turned by 90 degrees).
    """
    lo = np.full(3, math.inf)
    hi = np.full(3, -math.inf)
    u_lo = v_lo = math.inf
    u_hi = v_hi = -math.inf
    r = np.array(right, dtype=np.float64)
    u = np.array(up, dtype=np.float64)
    identity = np.eye(4)
    for ob in objects:
        me = ob.data
        co = np.empty(len(me.vertices) * 3, dtype=np.float32)
        me.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3).astype(np.float64)
        m = np.array(ob.matrix_world, dtype=np.float64)
        if not np.array_equal(m, identity):
            co = co @ m[:3, :3].T + m[:3, 3]
        lo = np.minimum(lo, co.min(axis=0))
        hi = np.maximum(hi, co.max(axis=0))
        pu, pv = co @ r, co @ u
        u_lo, u_hi = min(u_lo, float(pu.min())), max(u_hi, float(pu.max()))
        v_lo, v_hi = min(v_lo, float(pv.min())), max(v_hi, float(pv.max()))
    return Vector(lo), Vector(hi), u_lo, u_hi, v_lo, v_hi


def add_assembled_camera(
    scene, orientation: str, body: contracts.BodySpec, objects: Sequence[bpy.types.Object]
) -> bpy.types.Object:
    """Orthographic camera on the assembly; linked, made ``scene.camera`` and returned.

    The view direction is H's ``(1, 0.75, 0.95)`` turned into scene coordinates
    (seen from the male half, from above and from the front) with the handle's
    up direction as image up.  The extents are those of the actual vertices
    projected onto the image's right and up axes; ``ortho_scale`` = 1.12 x the
    larger of the two, the up extent scaled by the frame's aspect ratio (4:3
    for the preview sizes, so x 4/3: ``ortho_scale`` spans the frame's longer
    side and the other side is ``ortho_scale / aspect``); the frame is centred
    on the silhouette.  The camera sits ``2 * diagonal + 50 mm`` out with
    ``clip_end`` well beyond the assembly.  The aspect ratio is read from the
    scene's resolution (set by the caller to the first size of the ladder).
    """
    rot = assembly_matrix(orientation, body).to_3x3()
    d_w = (rot @ _ASSEMBLED_VIEW_H).normalized()  # subject -> camera
    up_h = (rot @ Vector((0.0, 1.0, 0.0))).normalized()
    f = -d_w
    right = f.cross(up_h).normalized()
    up = right.cross(f).normalized()
    lo, hi, u_lo, u_hi, v_lo, v_hi = _assembly_extent(objects, right, up)
    diag = (hi - lo).length
    span_right, span_up = u_hi - u_lo, v_hi - v_lo
    aspect = scene.render.resolution_x / scene.render.resolution_y
    if aspect >= 1.0:  # landscape: ortho_scale spans the width, the height is ortho_scale / aspect
        ortho = 1.12 * max(span_right, span_up * aspect)
    else:  # portrait: Blender's AUTO sensor fit spans the height with ortho_scale
        ortho = 1.12 * max(span_up, span_right / aspect)
    cam_data = bpy.data.cameras.new("assembled_cam")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = ortho
    cam_data.clip_end = max(2000.0, 4.0 * diag)
    cam = bpy.data.objects.new("assembled_cam", cam_data)
    scene.collection.objects.link(cam)
    # camera axes: local X = right, local Y = up, local Z = -forward (looks down -Z)
    axes = Matrix((right, up, -f)).transposed().to_4x4()
    # centred on the silhouette in the image plane; along the view direction
    # the assembly's bounding box stays where it was
    centre = (
        right * ((u_lo + u_hi) / 2.0)
        + up * ((v_lo + v_hi) / 2.0)
        + d_w * d_w.dot((lo + hi) / 2.0)
    )
    cam.matrix_world = Matrix.Translation(centre + d_w * (2.0 * diag + 50.0)) @ axes
    scene.camera = cam
    return cam


def _remove_objects(objects: Sequence[bpy.types.Object]) -> None:
    """Remove temporary objects together with their now-unused mesh / camera data."""
    for ob in list(objects):
        data = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        if data is not None and data.users == 0:
            if isinstance(data, bpy.types.Mesh):
                bpy.data.meshes.remove(data)
            elif isinstance(data, bpy.types.Camera):
                bpy.data.cameras.remove(data)


def render_assembled_preview(
    scene,
    job: contracts.JobSpec,
    roller_ob: bpy.types.Object,
    handle_objs: dict[str, bpy.types.Object],
    sizes: Sequence[tuple[int, int]] = _PREVIEW_SIZES,
) -> dict:
    """Workbench render of roller + handles (+ reference pin) to ``Outputs.assembled_preview``.

    ``handle_objs`` maps each side to its built handle (H coordinates); they
    are placed with :func:`assembly_matrix` and coloured per side, the roller
    gets ``BODY_RGBA``.  ``job.pin_stl`` is imported once per side and placed
    with :func:`pin_matrix` (file missing or import failing: skipped with a log
    line).  ``sizes`` is the size ladder of :func:`_render_ladder` (default:
    the preview sizes).  Never raises: returns the ladder entry (see
    :func:`_render_ladder`) with ``ok = False`` and a ``reason`` when anything
    went wrong.  The temporary camera and pin objects are removed before
    returning.
    """
    path = Path(job.outputs.assembled_preview)
    entry: dict = {"path": str(path), "ok": False, "resolution": None, "attempts": 0}
    body, orientation = job.body, job.outputs.orientation
    temp: list[bpy.types.Object] = []
    cam = None
    try:
        placement = assembly_matrix(orientation, body)
        setup_workbench(scene, vertex_colours=job.ink_rgb is not None)
        # setup_workbench leaves SINGLE colouring without vertex colours;
        # per-object colours only show with OBJECT
        scene.display.shading.color_type = "OBJECT"
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGB"
        scene.render.resolution_x, scene.render.resolution_y = sizes[0]  # framing follows this aspect
        roller_ob.color = BODY_RGBA
        for side, ob in handle_objs.items():
            ob.color = HANDLE_RGBA[side]
            ob.matrix_world = placement
        objects = [roller_ob, *handle_objs.values()]
        if job.pin_stl and Path(job.pin_stl).is_file():
            try:
                dims = handles.dimensions(body)
                for side in handles.SIDES:
                    before = set(bpy.data.objects)
                    bpy.ops.wm.stl_import(filepath=job.pin_stl)
                    fresh = [o for o in bpy.data.objects if o not in before]
                    for o in fresh:
                        o.color = PIN_RGBA
                        o.matrix_world = placement @ pin_matrix(side, dims)
                    temp.extend(fresh)
                    objects.extend(fresh)
            except Exception as exc:  # the pin is decoration: drop it, keep the render
                log(f"pin import skipped ({type(exc).__name__}: {exc})")
        cam = add_assembled_camera(scene, orientation, body, objects)
        entry = _render_ladder(scene, path, "assembled", sizes)
    except Exception as exc:  # a preview is a nicety; never fail the job for it
        path.unlink(missing_ok=True)
        entry["reason"] = f"{type(exc).__name__}: {exc}"
        log(f"render assembled rejected: {entry['reason']}")
    finally:
        if cam is not None and scene.camera == cam:
            scene.camera = None
        if cam is not None:
            temp.append(cam)
        try:
            _remove_objects(temp)
        except Exception as exc:  # noqa: BLE001 - cleanup must not mask the result
            log(f"assembled preview cleanup failed ({type(exc).__name__}: {exc})")
    return entry


# ----------------------------------------------------------------- main flow


def run(argv: list[str]) -> dict:
    t0 = time.time()
    if "--" not in argv:
        raise ValueError("usage: blender -b -P blender_job.py -- <job.json>")
    args = argv[argv.index("--") + 1:]
    if not args:
        raise ValueError("missing job.json path after '--'")
    job = contracts.JobSpec.read_json(Path(args[0]))
    body, relief, outputs = job.body, job.relief, job.outputs
    # second line of defence against relative paths (the contract already
    # demands absolute ones): Blender resolves a relative render/save path
    # against its own working directory or the .blend folder
    outputs.stl = str(Path(outputs.stl).resolve())
    if outputs.blend:
        outputs.blend = str(Path(outputs.blend).resolve())
    outputs.previews = [str(Path(p).resolve()) for p in outputs.previews]
    outputs.handles = [str(Path(p).resolve()) for p in outputs.handles]
    if outputs.assembled_preview:
        outputs.assembled_preview = str(Path(outputs.assembled_preview).resolve())
    if job.relief_mesh:
        job.relief_mesh = str(Path(job.relief_mesh).resolve())
    if job.pin_stl:
        job.pin_stl = str(Path(job.pin_stl).resolve())
    raster_tris = load_relief_mesh(job.relief_mesh)  # fails fast on bad input
    if raster_tris is not None:
        log(f"relief_mesh: {len(raster_tris)} wrapped triangles from {job.relief_mesh}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    for raw in (outputs.stl, outputs.blend or "", *outputs.previews, *outputs.handles,
                outputs.assembled_preview or ""):
        if raw:
            Path(raw).parent.mkdir(parents=True, exist_ok=True)

    master = build_body_bm(body)
    log(f"body: {len(master.faces)} quads ({body.segments} segments x {len(body.profile())} edges)")

    built = skipped = 0
    skipped_area = 0.0
    warnings: list[str] = []
    total = len(job.components)
    for idx, comp in enumerate(job.components):
        try:
            rbm = make_relief_bm(comp, f"relief_{idx}", body, relief)
        except ReliefNotClosed as exc:
            skipped += 1
            skipped_area += max(0.0, comp.area_mm2)
            msg = f"component {idx} skipped ({exc}); area_mm2={comp.area_mm2:.2f}"
            warnings.append(msg)
            log(msg)
            continue
        except Exception as exc:  # curve fill blew up - record and carry on
            skipped += 1
            skipped_area += max(0.0, comp.area_mm2)
            msg = f"component {idx} skipped ({type(exc).__name__}: {exc}); area_mm2={comp.area_mm2:.2f}"
            warnings.append(msg)
            log(msg)
            continue
        merge_relief(master, rbm, f"relief_{idx}")
        built += 1
        if built % 50 == 0:
            log(f"reliefs {built}/{total} merged")
    if skipped:
        warnings.append(
            f"{skipped} of {total} components skipped, {skipped_area:.2f} mm2 of pattern missing"
        )

    # normals are recalculated BEFORE the raster mesh goes in: from_pydata
    # triangles are un-welded single-face islands and Blender's recalc flips
    # them arbitrarily.  The raster mesh ships with consistent outward winding
    # (guaranteed by the relief module); the pose below is rigid motion only.
    bmesh.ops.recalc_face_normals(master, faces=master.faces[:])
    bmesh.ops.triangulate(
        master, faces=master.faces[:], quad_method="BEAUTY", ngon_method="BEAUTY"
    )
    if raster_tris is not None:
        merge_raster_mesh(master, raster_tris, "relief_raster")
        log(f"raster relief merged: +{len(raster_tris)} triangles")
    orient_master(master, body, outputs.orientation)
    ensure_nonempty(master)
    lo, hi = bm_bounds(master)
    triangles, vertices = len(master.faces), len(master.verts)
    log(f"mesh: {triangles} triangles, {vertices} vertices")

    me = bpy.data.meshes.new("Roller")
    master.to_mesh(me)
    master.free()
    if job.ink_rgb is not None:
        set_ink_colours(me, relief_face_mask(me, body, outputs.orientation), job.ink_rgb)
    ob = bpy.data.objects.new("Roller", me)
    scene.collection.objects.link(ob)

    for o in bpy.data.objects:
        o.select_set(False)
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    bpy.ops.wm.stl_export(
        filepath=str(outputs.stl), export_selected_objects=True, ascii_format=False
    )
    log(f"stl -> {outputs.stl}")

    # the pattern centre tells the camera where to look.  Upright pose: axis +Z
    # with the bottom end face on z = 0, so axial ``a`` (centred on 0) becomes
    # z = a + length / 2.  Flat pose: axis +Y with ``a`` unchanged along y,
    # resting on the bed, so the axis line sits at z = top_radius.
    if outputs.orientation == "flat":
        target = Vector((0.0, job.pattern_center[1], body.top_radius))
    else:
        target = Vector((0.0, 0.0, job.pattern_center[1] + body.length / 2.0))
    distance = fit_distance(body, outputs.orientation, *preview_views(job)[0][:2])

    if outputs.blend:
        scene.camera = add_camera(
            scene, target, distance, *preview_views(job)[0][:2], "Camera"
        )
        sun_data = bpy.data.lights.new("Sun", "SUN")
        sun_data.energy = 3.0
        sun = bpy.data.objects.new("Sun", sun_data)
        scene.collection.objects.link(sun)
        sun.rotation_euler = (math.radians(50.0), 0.0, math.radians(30.0))
        # no "<name>.blend1" leftovers when an older .blend is overwritten
        bpy.context.preferences.filepaths.save_version = 0
        bpy.ops.wm.save_as_mainfile(filepath=str(outputs.blend))
        log(f"blend -> {outputs.blend}")

    previews: list[dict] = []
    if outputs.previews:
        setup_workbench(scene, vertex_colours=job.ink_rgb is not None)
        previews = render_previews(scene, job, target, distance)
        for entry in previews:
            if not entry["ok"]:
                warnings.append(
                    f"preview {Path(entry['path']).name} could not be rendered "
                    f"({entry.get('reason', 'unknown')}); file skipped"
                )

    # The two matching handles go after the roller previews (so they show in
    # none of them) and after the .blend (so they are not saved in it).  A
    # handle that does not build or export fails the job; the assembled
    # preview is a nicety and only warns.
    handles_info: list[dict] = []
    assembled: dict | None = None
    if outputs.handles:
        dims = handles.dimensions(body)
        handle_objs: dict[str, bpy.types.Object] = {}
        for side, raw in zip(handles.SIDES, outputs.handles):
            ob_h = build_handle(side, dims, job.handle)
            info = export_handle_print_pose(ob_h, side, dims, Path(raw))
            log(
                f"handle {side} -> {info['path']} ({info['triangles']} triangles, "
                f"{info['volume_mm3']:.1f} mm3)"
            )
            handles_info.append(info)
            handle_objs[side] = ob_h
        if outputs.assembled_preview:
            assembled = render_assembled_preview(scene, job, ob, handle_objs)
            if not assembled["ok"]:
                warnings.append(
                    f"assembled preview could not be rendered "
                    f"({assembled.get('reason')}); file skipped"
                )
        for o in handle_objs.values():
            bpy.data.objects.remove(o, do_unlink=True)

    seconds = time.time() - t0
    return {
        "triangles": triangles,
        "vertices": vertices,
        "components_built": built,
        "components_skipped": skipped,
        "raster_triangles": 0 if raster_tris is None else int(len(raster_tris)),
        "warnings": warnings,
        "previews": previews,
        "handles": handles_info,
        "assembled_preview": assembled,
        "seconds": round(seconds, 2),
        "bbox": [
            [round(lo[0], 4), round(lo[1], 4), round(lo[2], 4)],
            [round(hi[0], 4), round(hi[1], 4), round(hi[2], 4)],
        ],
    }


def main() -> int:
    try:
        payload = run(sys.argv)
    except Exception as exc:  # noqa: BLE001 - the protocol wants a traceback + one line
        traceback.print_exc()
        reason = " ".join(str(exc).split()) or type(exc).__name__
        print(f"IMG2ROLLER_JOB_FAILED {reason}", flush=True)
        return 1
    print("IMG2ROLLER_JOB_OK " + json.dumps(payload), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
