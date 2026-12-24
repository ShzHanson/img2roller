"""Build the roller-stamp mesh from a job JSON inside Blender (background mode).

Usage::

    blender -b --factory-startup --disable-autoexec -P src/img2roller/blender_job.py -- <job.json>

Reads an :class:`img2roller.contracts.JobSpec`, models the lathe body plus every
traced component as independent closed shells (the relief prisms are extruded on
the flat sheet and then wrapped onto the ink cylinder; no booleans), optionally
merges a pre-wrapped raster relief mesh (``JobSpec.relief_mesh``, .npy of shape
(N, 3, 3)), and writes the requested outputs: binary STL, optional .blend,
optional Workbench previews.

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

try:  # the Windows pipe encoding defaults to GBK; everything we print is UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bmesh  # noqa: E402
import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Vector  # noqa: E402

from img2roller import contracts  # noqa: E402


def log(msg: str) -> None:
    print(f"[job] {msg}", flush=True)


class ReliefNotClosed(RuntimeError):
    """The filled curve did not give a watertight shell (bad input polygon)."""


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
        entry: dict = {"path": str(path), "ok": False, "resolution": None, "attempts": 0}
        reason = "not attempted"
        for width, height in _PREVIEW_SIZES:
            entry["attempts"] += 1
            log(f"render {i + 1}/{total} azimuth={az:.1f} elev={el:.1f} {width}x{height}")
            try:
                report = render_frame(scene, path, width, height)
            except Exception as exc:  # a preview is a nicety; never fail the job for it
                report = {"error": f"{type(exc).__name__}: {exc}"}
            ok, reason = frame_ok(report)
            if ok:
                entry.update(ok=True, resolution=[width, height])
                break
            log(f"render {i + 1}/{total} rejected: {reason}")
        if not entry["ok"]:
            path.unlink(missing_ok=True)
            entry["reason"] = reason
        results.append(entry)
    return results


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
    if job.relief_mesh:
        job.relief_mesh = str(Path(job.relief_mesh).resolve())
    raster_tris = load_relief_mesh(job.relief_mesh)  # fails fast on bad input
    if raster_tris is not None:
        log(f"relief_mesh: {len(raster_tris)} wrapped triangles from {job.relief_mesh}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    for raw in (outputs.stl, outputs.blend or "", *outputs.previews):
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

    seconds = time.time() - t0
    return {
        "triangles": triangles,
        "vertices": vertices,
        "components_built": built,
        "components_skipped": skipped,
        "raster_triangles": 0 if raster_tris is None else int(len(raster_tris)),
        "warnings": warnings,
        "previews": previews,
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
