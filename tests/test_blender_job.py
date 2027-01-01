"""End-to-end tests for img2roller.blender_job (spawns Blender in background mode).

Each test builds a job JSON, runs

    blender -b --factory-startup --disable-autoexec -P src/img2roller/blender_job.py -- <job>

as a subprocess and checks the mesh through the OK-line protocol and by
inspecting the exported STL with plain numpy (see tests/stl_utils.py).
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Sequence

import numpy as np
import pytest
from PIL import Image

from img2roller import contracts, handles
from tests.stl_utils import (
    cell_center_a,
    cell_center_theta,
    edge_face_counts,
    outer_ink_mask,
    read_stl,
    unique_edges,
    weld,
    weld_points,
)

ROOT = Path(__file__).resolve().parents[1]
JOB_SCRIPT = ROOT / "src" / "img2roller" / "blender_job.py"

BODY = contracts.BodySpec()
RELIEF = contracts.ReliefSpec()
TOP = BODY.top_radius
CIRC = BODY.circumference
LENGTH = BODY.length

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _find_blender() -> str | None:
    for candidate in (
        os.environ.get("IMG2ROLLER_BLENDER"),
        shutil.which("blender"),
        r"D:\Software\Blender\blender.exe",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


BLENDER = _find_blender()

pytestmark = pytest.mark.skipif(BLENDER is None, reason="Blender executable not found")


# --------------------------------------------------------------- job helpers


def rect(s0: float, s1: float, a0: float, a1: float) -> contracts.Loop:
    return [(s0, a0), (s1, a0), (s1, a1), (s0, a1)]


def scene_components(include_seam_pair: bool = True) -> list[contracts.Component]:
    """The hand-written components the whole suite reasons about."""
    comps = [
        contracts.Component(outer=rect(10.0, 40.0, -3.0, 3.0)),  # strip A
        contracts.Component(  # framed square
            outer=rect(-20.0, 0.0, 5.0, 25.0),
            holes=[rect(-15.0, -5.0, 10.0, 20.0)],
        ),
        contracts.Component(outer=rect(-13.0, -7.0, 12.0, 18.0)),  # island in that hole
        contracts.Component(outer=rect(0.0, CIRC, 20.0, 24.0)),  # ring around the roller
    ]
    if include_seam_pair:
        comps.append(contracts.Component(outer=rect(-2.0, 6.0, -10.0, -4.0)))
        comps.append(contracts.Component(outer=rect(CIRC - 6.0, CIRC + 2.0, -10.0, -4.0)))
    return comps


def write_job(tmp_path, name, components, orientation="upright", previews=(), blend=False,
              relief_mesh=None, ink_rgb=None, body=BODY, handles=False, assembled_preview=False,
              handle=None, pin_stl=None):
    """Write a job JSON for ``components``; returns (path, spec).

    ``handles=True`` asks for the two handle halves (``<name>_male.stl``,
    ``<name>_female.stl``; ``handle`` defaults to the default HandleSpec),
    ``assembled_preview=True`` additionally for ``preview_assembled.png``.
    """
    spec = contracts.JobSpec(
        name=name,
        body=body,
        relief=contracts.ReliefSpec(),
        components=components,
        pattern_center=(0.0, 0.0),
        outputs=contracts.Outputs(
            stl=str(tmp_path / f"{name}.stl"),
            blend=str(tmp_path / f"{name}.blend") if blend else None,
            previews=[str(tmp_path / p) for p in previews],
            orientation=orientation,
            handles=[str(tmp_path / f"{name}_{side}.stl") for side in HANDLE_SIDES] if handles else [],
            assembled_preview=str(tmp_path / "preview_assembled.png") if assembled_preview else None,
        ),
        relief_mesh=relief_mesh,
        ink_rgb=ink_rgb,
        handle=handle if handle is not None else (contracts.HandleSpec() if handles else None),
        pin_stl=pin_stl,
    )
    path = tmp_path / f"{name}.json"
    spec.write_json(path)
    return path, spec


def run_job(job_path: Path) -> tuple[subprocess.CompletedProcess, float]:
    cmd = [
        BLENDER,
        "-b",
        "--factory-startup",
        "--disable-autoexec",
        "--gpu-backend",
        "opengl",
        "-P",
        str(JOB_SCRIPT),
        "--",
        str(job_path),
    ]
    t0 = time.time()
    proc = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600
    )
    return proc, time.time() - t0


def run_blender_code(code: str, args: Sequence[str] | None = None) -> str:
    """Run ``code`` as a ``-P`` script in background Blender and return stdout.

    Launches ``blender -b --factory-startup --disable-autoexec --gpu-backend
    opengl -P <script> [-- <args ...>]``.  A non-zero exit code raises
    AssertionError with the captured output tails.
    """
    fd, script_path = tempfile.mkstemp(suffix=".py", prefix="img2roller_test_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(code)
        cmd = [
            BLENDER,
            "-b",
            "--factory-startup",
            "--disable-autoexec",
            "--gpu-backend",
            "opengl",
            "-P",
            script_path,
        ]
        if args:
            cmd.extend(["--", *[str(a) for a in args]])
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600
        )
    finally:
        os.unlink(script_path)
    if proc.returncode != 0:
        raise AssertionError(
            f"Blender exited {proc.returncode}\n"
            f"stdout tail:\n{proc.stdout[-2000:]}\nstderr tail:\n{proc.stderr[-2000:]}"
        )
    return proc.stdout


def _import_blender_job_code() -> str:
    """Preamble for wrapper scripts: import blender_job by path (it lives next to contracts.py)."""
    return (
        "import importlib.util, pathlib, sys\n"
        f"ROOT = pathlib.Path({str(ROOT)!r})\n"
        'sys.path.insert(0, str(ROOT / "src"))\n'
        '_spec = importlib.util.spec_from_file_location("bj", ROOT / "src" / "img2roller" / "blender_job.py")\n'
        "bj = importlib.util.module_from_spec(_spec)\n"
        "_spec.loader.exec_module(bj)\n"
    )


def _json_line(stdout: str, marker: str) -> dict:
    """Parse the last ``<marker> {json}`` line of a Blender stdout."""
    payload = None
    for line in stdout.splitlines():
        if line.startswith(marker):
            payload = json.loads(line[len(marker):].strip())
    assert payload is not None, f"no {marker!r} line in stdout:\n{stdout[-2000:]}"
    return payload


def _assert_valid_preview(path: Path, resolution: list[int]) -> None:
    """Decode a rendered preview with Pillow and re-check it like frame_ok does.

    Same corner-median background definition as blender_job.frame_report.
    """
    img = np.asarray(Image.open(path).convert("RGB"))
    assert img.shape[:2] == (resolution[1], resolution[0]), (
        f"{path.name}: pixels {img.shape[:2]} != stats resolution {resolution}"
    )
    rgb = img.astype(np.float32) / 255.0
    k = 16
    corners = np.concatenate([
        rgb[:k, :k].reshape(-1, 3),
        rgb[:k, -k:].reshape(-1, 3),
        rgb[-k:, :k].reshape(-1, 3),
        rgb[-k:, -k:].reshape(-1, 3),
    ])
    background = np.median(corners, axis=0)
    foreground = float((np.abs(rgb - background).max(axis=2) > 0.04).mean())
    assert foreground >= 0.02, f"{path.name}: non-background fraction {foreground:.4f}"
    black_rows = (rgb.max(axis=2) < 0.01).all(axis=1)
    assert not black_rows.any(), f"{path.name}: {int(black_rows.sum())} fully black rows"


def ok_payload(proc: subprocess.CompletedProcess) -> dict:
    assert "IMG2ROLLER_JOB_OK" in proc.stdout, (
        f"job did not succeed\nstdout tail:\n{proc.stdout[-3000:]}\n"
        f"stderr tail:\n{proc.stderr[-2000:]}"
    )
    for line in proc.stdout.splitlines():
        if line.startswith("IMG2ROLLER_JOB_OK"):
            return json.loads(line.split(" ", 1)[1])
    raise AssertionError("IMG2ROLLER_JOB_OK line could not be parsed")


# --------------------------------------------------- ink-mask raster helpers


A_LO, A_HI, WIDTH = -16.0, 30.0, 2048
Z_SHIFT = LENGTH / 2.0  # upright STL: axis z = sheet a + length/2 (end face at z = 0)


def raster(tri: np.ndarray) -> np.ndarray:
    return outer_ink_mask(tri, 24.0, A_LO + Z_SHIFT, A_HI + Z_SHIFT, WIDTH)


def rows_within(mask: np.ndarray, a0: float, a1: float) -> np.ndarray:
    """Rows whose cell centre falls in the sheet-coordinate window [a0, a1]."""
    iv = np.arange(mask.shape[0])
    zc = cell_center_a(iv, A_LO + Z_SHIFT, A_HI + Z_SHIFT, mask.shape[0])
    centers = zc - Z_SHIFT
    return iv[(centers >= a0) & (centers <= a1)]


def cols_within(mask: np.ndarray, theta0: float, theta1: float) -> np.ndarray:
    iu = np.arange(mask.shape[1])
    centers = cell_center_theta(iu, mask.shape[1])
    return iu[(centers >= theta0) & (centers <= theta1)]


def block(mask: np.ndarray, s0: float, s1: float, a0: float, a1: float) -> np.ndarray:
    """Mask cells whose centre falls inside the sheet window [s0, s1] x [a0, a1]."""
    return mask[np.ix_(rows_within(mask, a0, a1), cols_within(mask, s0 / TOP, s1 / TOP))]


# ------------------------------------------------------------------- tests


def test_zero_length_loop_skipped_as_empty_fill(tmp_path):
    """A zero-length outer loop (three identical points) makes Blender's 2D
    curve fill produce a mesh with no shell at all (2 loose verts, 0 faces):
    the component must be skipped with its area, not counted as built.

    (A merely collinear loop is NOT empty: Blender builds a degenerate 5-face
    tube from it, which the subdivision breaker rejects - a different skip.)
    """
    comp = contracts.Component(
        outer=[(10.0, 0.0), (10.0, 0.0), (10.0, 0.0)], area_mm2=42.0
    )
    job, _ = write_job(tmp_path, "emptyfill", [comp])
    proc, _ = run_job(job)
    payload = ok_payload(proc)

    assert payload["components_built"] == 0
    assert payload["components_skipped"] == 1
    assert any(
        "component 0" in w and "skipped" in w for w in payload["warnings"]
    ), f"no skip warning: {payload['warnings']}"
    assert any(
        "curve fill produced an empty mesh" in w for w in payload["warnings"]
    ), f"no empty-mesh reason: {payload['warnings']}"
    assert any("area_mm2=42.00" in w for w in payload["warnings"])
    # the body alone is still exported
    assert payload["triangles"] == 2 * BODY.segments * len(BODY.profile())


def test_empty_fill_raises_and_leaves_no_datablocks(tmp_path):
    """make_relief_bm on the zero-length loop raises ReliefNotClosed with the
    empty-mesh message and leaves no object/curve/mesh named like the
    component behind.

    (The planned monkeypatch of bpy.data.meshes.new_from_object is impossible
    in this Blender: it is an unpatchable bpy_prop_collection attribute, so
    the guard is exercised through the real degenerate input instead.)
    """
    code = (
        _import_blender_job_code()
        + "import bpy, json\n"
        + "comp = bj.contracts.Component(outer=[(10.0, 0.0), (10.0, 0.0), (10.0, 0.0)])\n"
        + "res = {}\n"
        + "try:\n"
        + "    bm = bj.make_relief_bm(comp, 'relief_0', bj.contracts.BodySpec(), bj.contracts.ReliefSpec())\n"
        + "    res['raised'] = False\n"
        + "    bm.free()\n"
        + "except bj.ReliefNotClosed as exc:\n"
        + "    res['raised'] = True\n"
        + "    res['msg'] = str(exc)\n"
        + "res['leftovers'] = [d.name for coll in (bpy.data.objects, bpy.data.curves, bpy.data.meshes)\n"
        + "                    for d in coll if 'relief_0' in d.name]\n"
        + "print('EMPTYFILL ' + json.dumps(res))\n"
    )
    payload = _json_line(run_blender_code(code), "EMPTYFILL ")

    assert payload["raised"] is True, payload
    assert payload["msg"] == "curve fill produced an empty mesh"
    assert payload["leftovers"] == [], f"leftover datablocks: {payload['leftovers']}"


def test_subdivision_teardown_leaves_no_open_edge(tmp_path):
    """A stray face injected after every real subdivide_edges call leaves edges
    without two faces: make_relief_bm must catch that AFTER the subdivision
    loop with an 'after subdivision' ReliefNotClosed (the pre-subdivision
    check sees a healthy fill and passes)."""
    code = (
        _import_blender_job_code()
        + "import bmesh, bpy, json\n"
        + "real_subdiv = bmesh.ops.subdivide_edges\n"
        + "def fake_subdiv(bm, *args, **kwargs):\n"
        + "    real_subdiv(bm, *args, **kwargs)\n"
        + "    v1 = bm.verts.new((0.0, 0.0, 0.0))\n"
        + "    v2 = bm.verts.new((0.5, 0.0, 0.0))\n"
        + "    v3 = bm.verts.new((0.0, 0.5, 0.0))\n"
        + "    bm.faces.new((v1, v2, v3))\n"
        + "bmesh.ops.subdivide_edges = fake_subdiv\n"
        + "comp = bj.contracts.Component(outer=[(10.0, -3.0), (40.0, -3.0), (40.0, 3.0), (10.0, 3.0)])\n"
        + "res = {}\n"
        + "try:\n"
        + "    bm = bj.make_relief_bm(comp, 'stray', bj.contracts.BodySpec(), bj.contracts.ReliefSpec())\n"
        + "    bm.free()\n"
        + "    res['raised'] = False\n"
        + "except bj.ReliefNotClosed as exc:\n"
        + "    res['raised'] = True\n"
        + "    res['msg'] = str(exc)\n"
        + "res['leftovers'] = [d.name for coll in (bpy.data.objects, bpy.data.curves, bpy.data.meshes)\n"
        + "                    for d in coll if 'stray' in d.name]\n"
        + "print('STRAY ' + json.dumps(res))\n"
    )
    payload = _json_line(run_blender_code(code), "STRAY ")

    assert payload["raised"] is True, payload
    assert "edges without exactly 2 faces after subdivision" in payload["msg"], (
        f"wrong reason: {payload['msg']}"
    )
    assert payload["leftovers"] == [], f"leftover datablocks: {payload['leftovers']}"


def test_ensure_nonempty_guard(tmp_path):
    """ensure_nonempty raises ValueError('empty mesh: nothing was built') on an
    empty bmesh and passes on a non-empty one; run() wires it in before the
    bounds (a simulated body-less build fails the job with exactly that error
    instead of writing +/-inf bbox stats)."""
    job, _ = write_job(tmp_path, "emptyrun", [])
    code = (
        _import_blender_job_code()
        + "import bmesh, json\n"
        + "res = {}\n"
        + "bm = bmesh.new()\n"
        + "try:\n"
        + "    bj.ensure_nonempty(bm)\n"
        + "    res['guard_raises'] = False\n"
        + "except ValueError as exc:\n"
        + "    res['guard_raises'] = True\n"
        + "    res['guard_msg'] = str(exc)\n"
        + "bm.verts.new((0.0, 0.0, 0.0))\n"
        + "bj.ensure_nonempty(bm)\n"
        + "res['nonempty_ok'] = True\n"
        + "bm.free()\n"
        + "bj.build_body_bm = lambda body: bmesh.new()\n"
        + "try:\n"
        + f"    bj.run(['--', {str(job)!r}])\n"
        + "    res['run_raises'] = False\n"
        + "except ValueError as exc:\n"
        + "    res['run_raises'] = True\n"
        + "    res['run_msg'] = str(exc)\n"
        + "print('NONEMPTY ' + json.dumps(res))\n"
    )
    payload = _json_line(run_blender_code(code), "NONEMPTY ")

    assert payload["guard_raises"] is True, payload
    assert payload["guard_msg"] == "empty mesh: nothing was built"
    assert payload["nonempty_ok"] is True
    assert payload["run_raises"] is True, payload
    assert payload["run_msg"] == "empty mesh: nothing was built"


def _assert_blend_header(path: Path) -> None:
    """Blender >= 4.2 saves zstd-compressed .blend by default; accept both."""
    head = path.read_bytes()[:8]
    assert head[:4] == b"\x28\xb5\x2f\xfd" or head[:7] == b"BLENDER", f"not a .blend: {head!r}"


def _edge_view(tri: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Welded edges with face counts plus the theta of each edge midpoint."""
    edges, counts = unique_edges(weld(tri))
    pts = weld_points(tri)[edges.reshape(-1)].reshape(-1, 2, 3).mean(axis=1)
    return edges, counts, np.arctan2(pts[:, 1], pts[:, 0])


def test_upright_scene_outputs_and_ink(tmp_path):
    """Full scene: bbox pose, .blend + previews written, ink mask correct."""
    previews = ("preview_low.png", "preview_mid.png", "preview_back.png")
    job, _ = write_job(tmp_path, "scene", scene_components(), previews=previews, blend=True)
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    assert payload["components_built"] == 6
    assert payload["components_skipped"] == 0
    assert payload["warnings"] == []

    # 1. upright pose: axis +Z, end face on z = 0
    (mnx, mny, mnz), (mxx, mxy, mxz) = payload["bbox"]
    assert mnx >= -TOP - 0.01 and mxx <= TOP + 0.01
    assert mny >= -TOP - 0.01 and mxy <= TOP + 0.01
    assert mnz >= -0.01 and mxz <= LENGTH + 0.01

    # 6. requested files exist and have the right headers
    assert (tmp_path / "scene.stl").is_file()
    blend = tmp_path / "scene.blend"
    assert blend.is_file()
    _assert_blend_header(blend)
    for name in previews:
        f = tmp_path / name
        assert f.is_file() and f.read_bytes()[:8] == PNG_MAGIC, f"bad PNG: {name}"

    # 7. each preview is a validated complete frame (checked again with Pillow
    #    here, independently of the in-Blender frame_ok verdict)
    assert len(payload["previews"]) == len(previews)
    for i, name in enumerate(previews):
        entry = payload["previews"][i]
        assert entry["ok"] is True, f"{name}: {entry.get('reason')}"
        assert entry["path"] == str(tmp_path / name)
        _assert_valid_preview(tmp_path / name, entry["resolution"])

    tri = read_stl(tmp_path / "scene.stl")
    assert payload["triangles"] == len(tri)

    # 2. every shell is closed.  The given footprints make some surfaces coincide
    #    on purpose (the scarf-joint seam pair; the ring's s=0 and s=circ walls;
    #    ring wall vs framed-square wall at s=0), so those welded edges are shared
    #    by 4/6 faces - but only inside the seam zone around theta = 0, and
    #    nowhere may an edge be open (< 2 faces).
    edges, counts, theta = _edge_view(tri)
    assert counts.min() >= 2, f"{(counts < 2).sum()} open edges"
    assert set(np.unique(counts).tolist()) <= {2, 4, 6}
    non2 = counts != 2
    assert non2.sum() < 1500, f"{non2.sum()} coincident-surface edges, too many"
    assert np.abs(theta[non2]).max() <= 2.5 / TOP + 1e-9, (
        f"coincident-surface edges outside the seam zone: "
        f"max |theta| = {np.abs(theta[non2]).max():.4f}"
    )
    assert (counts == 4).sum() > 500, "seam pair did not actually overlap"

    # 3. ink mask: strip A / hole / island / ring / seam pair
    mask = raster(tri)

    assert block(mask, 10.6, 39.4, -2.4, 2.4).all(), "strip A not fully raised"

    hole_strip = block(mask, -14.4, -13.6, 10.6, 19.4)  # in the hole, left of the island
    assert not hole_strip.any(), "framed square hole is not open"

    island = block(mask, -12.4, -7.6, 12.6, 17.4)
    assert island.all(), "island inside the hole not raised"

    ring_rows = mask[rows_within(mask, 20.2, 23.8)]
    assert ring_rows.any(axis=0).all(), "ring is not raised around the full circle"

    seam_true = block(mask, -5.4, 5.4, -9.4, -4.6)  # inset 0.6 -> both pieces joined
    assert seam_true.all(), "seam pair is not continuous across theta = 0"
    iu = np.arange(mask.shape[1])
    outside = (cell_center_theta(iu, WIDTH) < -6.6 / TOP) | (
        cell_center_theta(iu, WIDTH) > 6.6 / TOP
    )
    seam_out = mask[np.ix_(rows_within(mask, -10.6, -3.4), iu[outside])]
    assert not seam_out.any(), "unexpected ink next to the seam pair"


def test_rerun_leaves_no_blend_backup(tmp_path):
    """Re-running the same job into the same folder overwrites the .blend in
    place: no "<name>.blend1" backup copy is left in the output folder."""
    job, _ = write_job(tmp_path, "rerun", scene_components(), blend=True)
    proc, _ = run_job(job)
    ok_payload(proc)
    blend = tmp_path / "rerun.blend"
    assert blend.is_file() and blend.stat().st_size > 0

    proc, _ = run_job(job)
    ok_payload(proc)
    assert blend.is_file() and blend.stat().st_size > 0
    _assert_blend_header(blend)
    assert list(tmp_path.glob("*.blend1")) == []


def test_shells_are_closed(tmp_path):
    """Strip + framed square + island: every welded edge has exactly 2 faces.

    These three shells never touch each other, so this is the strict
    "each shell is a closed manifold" check (hole and nested-island fill
    included).  The ring and the seam pair are excluded because their
    *given* footprints coincide with themselves or each other after wrapping
    (see the seam-zone check in the full-scene test).
    """
    comps = [
        contracts.Component(outer=rect(10.0, 40.0, -3.0, 3.0)),
        contracts.Component(
            outer=rect(-20.0, 0.0, 5.0, 25.0), holes=[rect(-15.0, -5.0, 10.0, 20.0)]
        ),
        contracts.Component(outer=rect(-13.0, -7.0, 12.0, 18.0)),
    ]
    job, _ = write_job(tmp_path, "manifold", comps)
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    assert payload["components_built"] == 3 and payload["components_skipped"] == 0

    tri = read_stl(tmp_path / "manifold.stl")
    counts = edge_face_counts(weld(tri))
    vals, cnts = np.unique(counts, return_counts=True)
    hist = dict(zip(vals.tolist(), cnts.tolist()))
    assert hist == {2: len(counts)}, f"non-manifold edge counts: {hist}"


def test_ring_wraps_around_itself(tmp_path):
    """Ring s in [0, circumference]: closed everywhere; its doubled seam walls
    (which coincide at theta = 0) are the only non-2 edges."""
    job, _ = write_job(tmp_path, "ring", [contracts.Component(outer=rect(0.0, CIRC, 20.0, 24.0))])
    proc, _ = run_job(job)
    ok_payload(proc)

    edges, counts, theta = _edge_view(read_stl(tmp_path / "ring.stl"))
    assert counts.min() >= 2
    assert set(np.unique(counts).tolist()) <= {2, 4}
    non2 = counts != 2
    assert 0 < non2.sum() <= 200, f"{non2.sum()} seam edges"
    assert np.abs(theta[non2]).max() <= 2.5 / TOP + 1e-9


def test_flat_orientation(tmp_path):
    """flat: axis +Y, y span == length, nothing below the bed."""
    job, _ = write_job(
        tmp_path, "flat", scene_components(include_seam_pair=False), orientation="flat"
    )
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    (mnx, mny, mnz), (mxx, mxy, mxz) = payload["bbox"]
    assert abs((mxy - mny) - LENGTH) < 1e-3, f"y span {mxy - mny} != {LENGTH}"
    assert -1e-3 <= mnz <= 1e-3, f"lowest point {mnz} not on the bed"
    assert mxx - mnx <= 2 * TOP + 0.01 and mxz - mnz <= 2 * TOP + 0.01


def test_body_only_volume(tmp_path):
    """Empty component list: volume within 0.5% of the profile's revolve volume."""
    job, _ = write_job(tmp_path, "bare", [])
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    assert payload["components_built"] == 0 and payload["components_skipped"] == 0
    assert payload["warnings"] == []

    prof = BODY.profile()
    theoretical = 0.0
    for k in range(len(prof)):
        r1, d1 = prof[k]
        r2, d2 = prof[(k + 1) % len(prof)]
        theoretical += math.pi * (d2 - d1) / 3.0 * (r1 * r1 + r1 * r2 + r2 * r2)

    tri = read_stl(tmp_path / "bare.stl")
    a, b, c = tri[:, 0, :], tri[:, 1, :], tri[:, 2, :]
    volume = float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)
    rel = abs(volume - theoretical) / theoretical
    assert rel < 0.005, f"volume {volume:.2f} vs theoretical {theoretical:.2f} ({rel:.4%})"


def _wrapped_box_tris() -> np.ndarray:
    """12 triangles forming a box on the cylinder: s in [10, 20], a in [-3, 3].

    Radial extent matches the vector reliefs: bottom sunk into the body
    (radius - sink), top at the ink radius.
    """
    r_top = TOP
    r_bot = BODY.radius - RELIEF.sink
    th0, th1 = 10.0 / TOP, 20.0 / TOP
    a0, a1 = -3.0, 3.0
    c = {}
    for name, th, a, r in (
        ("bl", th0, a0, r_bot), ("br", th1, a0, r_bot),
        ("tl", th0, a1, r_bot), ("tr", th1, a1, r_bot),
        ("Bl", th0, a0, r_top), ("Br", th1, a0, r_top),
        ("Tl", th0, a1, r_top), ("Tr", th1, a1, r_top),
    ):
        c[name] = (r * math.cos(th), r * math.sin(th), a)
    quads = (
        ("Bl", "Br", "Tr", "Tl"),  # ink face
        ("bl", "tl", "tr", "br"),  # sunk bottom
        ("bl", "tl", "Tl", "Bl"),  # s = 10 wall
        ("br", "Br", "Tr", "tr"),  # s = 20 wall
        ("bl", "br", "Br", "Bl"),  # a = -3 wall
        ("tl", "Tl", "Tr", "tr"),  # a = +3 wall
    )
    tris = []
    for q in quads:
        p = [c[n] for n in q]
        tris.append((p[0], p[1], p[2]))
        tris.append((p[0], p[2], p[3]))
    return np.array(tris, dtype=np.float32)


def signed_volume(tris: np.ndarray) -> float:
    """Signed volume of a closed triangle soup: sum(dot(v0, v1 x v2)) / 6."""
    t = np.asarray(tris, dtype=np.float64)
    v0, v1, v2 = t[:, 0], t[:, 1], t[:, 2]
    return float(np.einsum("ij,ij->i", v0, np.cross(v1, v2)).sum() / 6.0)


def test_raster_relief_mesh_box(tmp_path):
    """A pre-wrapped raster mesh builds alongside the bare body."""
    npy_tris = _wrapped_box_tris()
    assert signed_volume(npy_tris) > 0, "box winding in the .npy is not outward"
    npy = tmp_path / "relief_box.npy"
    np.save(npy, npy_tris)
    job, _ = write_job(tmp_path, "raster", [], relief_mesh=str(npy))
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    assert payload["raster_triangles"] == 12
    assert payload["components_built"] == 0 and payload["components_skipped"] == 0

    tri = read_stl(tmp_path / "raster.stl")
    assert len(tri) == 2 * BODY.segments * len(BODY.profile()) + 12

    # body shell and box shell both closed (the box bottom is sunk into the
    # barrel but shares no vertices with it)
    counts = edge_face_counts(weld(tri))
    assert (counts == 2).all(), f"open/non-manifold edges: {(counts != 2).sum()}"

    # winding: the raster triangles bypass recalc_face_normals (they are
    # un-welded islands and recalc flips them), so their orientation must reach
    # the STL untouched.  Filter = any vertex above radius + 0.1: the body
    # tops out at `radius`, so only box faces qualify (10 of the 12: the two
    # sunk bottom triangles stay below).  Same filter on both sides.
    hi = BODY.radius + 0.1
    select = lambda t: t[np.hypot(t[:, :, 0], t[:, :, 1]).max(axis=1) > hi]
    tri_hi, npy_hi = select(tri), select(npy_tris.astype(np.float64))
    assert len(tri_hi) == len(npy_hi) == 10
    vol_stl, vol_npy = signed_volume(tri_hi), signed_volume(npy_hi)
    assert vol_stl > 0, f"raster triangles in the STL are inverted ({vol_stl:.3f})"
    assert abs(vol_stl - vol_npy) < 1e-3, f"STL {vol_stl:.4f} != npy {vol_npy:.4f}"

    # ink mask: box raised, nothing raised around it
    mask = raster(tri)
    assert block(mask, 10.6, 19.4, -2.4, 2.4).all(), "raster box not raised"
    iu = np.arange(mask.shape[1])
    tc = cell_center_theta(iu, mask.shape[1])
    outside = (tc < 9.4 / TOP) | (tc > 20.6 / TOP)
    assert not mask[np.ix_(rows_within(mask, -3.6, 3.6), iu[outside])].any(), (
        "unexpected ink around the raster box"
    )


def test_pinched_loop_is_skipped(tmp_path):
    """An outer loop that passes through the same corner twice is a broken
    raster trace: it must be skipped within seconds, not blow up the mesh."""
    eight = [
        (0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (20.0, 10.0),
        (20.0, 20.0), (10.0, 20.0), (10.0, 10.0), (0.0, 10.0),
    ]
    job, _ = write_job(tmp_path, "pinch", [contracts.Component(outer=eight, area_mm2=100.0)])
    proc, wall = run_job(job)
    payload = ok_payload(proc)
    assert wall < 30, f"job took {wall:.1f}s - circuit breaker not effective"
    assert payload["components_built"] == 0
    assert payload["components_skipped"] == 1
    assert any("component 0" in w and "skipped" in w for w in payload["warnings"]), (
        f"no skip warning: {payload['warnings']}"
    )
    assert any("area_mm2" in w for w in payload["warnings"])
    assert payload["triangles"] < 20000  # body only


def test_bad_relief_mesh_fails(tmp_path):
    """Missing file or wrong shape in relief_mesh must fail the job loudly."""
    bad_shape = tmp_path / "bad_shape.npy"
    np.save(bad_shape, np.zeros((5, 7), dtype=np.float32))
    for relief_mesh, tmp in ((str(tmp_path / "missing.npy"), "missing"), (str(bad_shape), "shape")):
        job, _ = write_job(tmp_path, f"raster_{tmp}", [], relief_mesh=relief_mesh)
        proc, _ = run_job(job)
        assert proc.returncode != 0, f"{tmp}: bad relief_mesh exited 0"
        assert "IMG2ROLLER_JOB_FAILED" in proc.stdout
        assert "IMG2ROLLER_JOB_OK" not in proc.stdout


def test_invalid_job_fails(tmp_path):
    """An outer loop with 2 points must fail loudly with a non-zero exit."""
    spec = contracts.JobSpec(
        name="bad",
        body=BODY,
        relief=contracts.ReliefSpec(),
        components=[contracts.Component(outer=[(0.0, 0.0), (10.0, 0.0)])],
        outputs=contracts.Outputs(stl=str(tmp_path / "bad.stl")),
    )
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(spec.to_dict()), encoding="utf-8")

    proc, _ = run_job(path)
    assert proc.returncode != 0, f"bad job exited 0:\n{proc.stdout[-2000:]}"
    assert "IMG2ROLLER_JOB_FAILED" in proc.stdout
    assert "IMG2ROLLER_JOB_OK" not in proc.stdout


def test_performance_smoke(tmp_path):
    """300 random rectangles + 60 sine blobs must build in well under a minute."""
    rng = np.random.default_rng(20260101)
    comps = []
    for _ in range(300):
        w, h = rng.uniform(1.5, 4.0), rng.uniform(1.5, 4.0)
        sc, ac = rng.uniform(0.0, CIRC), rng.uniform(-28.0, 28.0)
        comps.append(contracts.Component(outer=rect(sc - w / 2, sc + w / 2, ac - h / 2, ac + h / 2)))
    for _ in range(60):
        n = 200
        phi = np.linspace(0.0, 2.0 * np.pi, n, endpoint=False)
        rr = rng.uniform(1.0, 2.5) + rng.uniform(0.15, 0.5) * np.sin(int(rng.integers(5, 13)) * phi)
        sc, ac = rng.uniform(0.0, CIRC), rng.uniform(-27.0, 27.0)
        pts = [(float(sc + r * math.cos(p)), float(ac + r * math.sin(p))) for r, p in zip(rr, phi)]
        comps.append(contracts.Component(outer=pts))

    job, _ = write_job(tmp_path, "perf", comps)
    proc, wall = run_job(job)
    payload = ok_payload(proc)
    print(
        f"\nperf: {payload['seconds']}s in Blender ({wall:.1f}s wall), "
        f"{payload['triangles']} triangles, "
        f"{payload['components_built']} built / {payload['components_skipped']} skipped"
    )
    assert payload["components_built"] == 360
    assert payload["components_skipped"] == 0
    assert payload["seconds"] < 60.0


# ------------------------------------------------- preview validation helpers


def test_frame_report_and_frame_ok_in_blender(tmp_path):
    """frame_report + frame_ok judged inside Blender on four Pillow-made PNGs:
    all black / half-drawn / flat grey are rejected, grey + subject accepted."""
    w, h = 160, 120
    grey = 97  # sRGB bytes, about 0.38: what the workbench background decodes to
    red = (200, 30, 30)

    def save(name: str, pixels: np.ndarray) -> str:
        path = tmp_path / name
        Image.fromarray(pixels, "RGB").save(path)
        return str(path)

    all_black = save("black.png", np.zeros((h, w, 3), np.uint8))
    half = np.full((h, w, 3), grey, np.uint8)
    half[: h // 2] = 0  # top half pure black: an unrendered region
    half[h // 2 :, 20:60] = red  # ...but the drawn half has a subject
    half_drawn = save("half.png", half)
    flat = save("flat.png", np.full((h, w, 3), grey, np.uint8))
    with_subject = np.full((h, w, 3), grey, np.uint8)
    with_subject[40:80, 20:60] = red
    subject = save("subject.png", with_subject)

    cases = {"black": all_black, "half": half_drawn, "flat": flat, "subject": subject}
    code = (
        _import_blender_job_code()
        + "import json\n"
        + f"cases = {cases!r}\n"
        + f"W, H = {w}, {h}\n"
        + "out = {}\n"
        + "for tag, p in cases.items():\n"
        + "    report = bj.frame_report(p, W, H)\n"
        + "    ok, reason = bj.frame_ok(report)\n"
        + "    out[tag] = {'ok': ok, 'reason': reason, 'report': report}\n"
        + 'print("RESULT " + json.dumps(out))\n'
    )
    payload = _json_line(run_blender_code(code), "RESULT ")

    assert payload["black"]["ok"] is False
    assert "not fully drawn" in payload["black"]["reason"]
    assert payload["half"]["ok"] is False
    assert "not fully drawn" in payload["half"]["reason"]
    assert payload["flat"]["ok"] is False
    assert "no subject visible" in payload["flat"]["reason"]
    assert payload["subject"]["ok"] is True
    assert payload["subject"]["reason"] == ""
    # the corner-median background of the flat case is the painted grey
    # (Blender hands the PNG pixels back as stored: 97/255 = about 0.38)
    bg = payload["flat"]["report"]["background"]
    assert len(bg) == 3 and 0.3 < bg[0] < 0.45
    assert abs(bg[0] - bg[1]) < 0.02


def test_render_previews_retries_smaller_on_failure(tmp_path):
    """Ladder: two simulated rejections push the render down to 640x480, which
    then passes the real frame_ok and keeps its file."""
    job, _ = write_job(tmp_path, "ladder", [], previews=("p1.png",))
    code = (
        _import_blender_job_code()
        + "import bpy, json\n"
        + "from mathutils import Vector\n"
        + "calls = {'n': 0}\n"
        + "real_frame_ok = bj.frame_ok\n"
        + "def fake(report):\n"
        + "    calls['n'] += 1\n"
        + "    if calls['n'] <= 2:\n"
        + "        return False, 'simulated empty frame'\n"
        + "    return real_frame_ok(report)\n"
        + "bj.frame_ok = fake\n"
        + f"job = bj.contracts.JobSpec.read_json({str(job)!r})\n"
        + "bpy.ops.wm.read_factory_settings(use_empty=True)\n"
        + "scene = bpy.context.scene\n"
        + "target = Vector((0.0, 0.0, job.body.length / 2.0))\n"
        + "distance = 1.7 * max(job.body.length, 2.0 * job.body.top_radius)\n"
        + "bj.setup_workbench(scene)\n"
        + "bpy.ops.mesh.primitive_cube_add(size=40, location=(0.0, 0.0, job.body.length / 2.0))\n"
        + "previews = bj.render_previews(scene, job, target, distance)\n"
        + "print('LADDER ' + json.dumps({'previews': previews, 'calls': calls['n']}))\n"
    )
    payload = _json_line(run_blender_code(code), "LADDER ")

    assert payload["calls"] == 3
    entry = payload["previews"][0]
    assert entry["attempts"] == 3
    assert entry["resolution"] == [640, 480]
    assert entry["ok"] is True
    f = tmp_path / "p1.png"
    assert f.is_file() and f.stat().st_size > 0
    assert np.asarray(Image.open(f)).shape[:2] == (480, 640)


def test_render_previews_all_fail_job_still_ok(tmp_path):
    """frame_ok always False: the job still succeeds (STL intact), the preview
    is dropped with a warning and its file removed."""
    job, _ = write_job(tmp_path, "allfail", scene_components(), previews=("p1.png",))
    code = (
        _import_blender_job_code()
        + "import sys\n"
        + "bj.frame_ok = lambda report: (False, 'simulated')\n"
        + "code = bj.main()\n"
        + "print('EXITCODE', code)\n"
        + "sys.exit(code)\n"
    )
    stdout = run_blender_code(code, args=[str(job)])

    assert "EXITCODE 0" in stdout
    assert "IMG2ROLLER_JOB_FAILED" not in stdout
    stats = _json_line(stdout, "IMG2ROLLER_JOB_OK")
    previews = stats["previews"]
    assert len(previews) == 1
    assert previews[0]["ok"] is False
    assert previews[0]["attempts"] == 3
    assert any("could not be rendered" in w for w in stats["warnings"])
    assert not (tmp_path / "p1.png").exists()
    stl = tmp_path / "allfail.stl"
    assert stl.is_file() and stl.stat().st_size > 0


# ------------------------------------------------------------ ink-tinted previews

INK_RGB = (29, 56, 110)


def _preview_ink_metrics(path: Path) -> dict:
    """Measure a rendered preview: size, foreground and ink-coloured fractions.

    Background is the median of the four 16x16 corners (as frame_report does).
    "Coloured" is the rendered navy ink: foreground pixels where blue exceeds
    red by more than 0.12.  (A plain channel-spread threshold does not work
    here: BODY_RGBA (0.75, 0.78, 0.85) is itself blue-tinted, so its shaded
    mid-tones reach a spread of ~0.08, while the shaded navy keeps B - R
    >= 0.14; B - R > 0.12 separates the two.)  Also reports the largest
    deviation from the background on the outermost 4-px border strips.
    """
    img = np.asarray(Image.open(path).convert("RGB"))
    rgb = img.astype(np.float32) / 255.0
    k = 16
    corners = np.concatenate([
        rgb[:k, :k].reshape(-1, 3),
        rgb[:k, -k:].reshape(-1, 3),
        rgb[-k:, :k].reshape(-1, 3),
        rgb[-k:, -k:].reshape(-1, 3),
    ])
    background = np.median(corners, axis=0)
    foreground = np.abs(rgb - background).max(axis=2) > 0.04
    coloured = foreground & (rgb[..., 2] - rgb[..., 0] > 0.12)
    border_sides = {
        "top": rgb[:4].reshape(-1, 3), "bottom": rgb[-4:].reshape(-1, 3),
        "left": rgb[:, :4].reshape(-1, 3), "right": rgb[:, -4:].reshape(-1, 3),
    }
    side_delta = {k: float(np.abs(v - background).max()) for k, v in border_sides.items()}
    return {
        "size": (img.shape[1], img.shape[0]),
        "foreground": float(foreground.mean()),
        "coloured": float(coloured.mean()),
        "coloured_of_foreground": float(coloured.sum() / max(int(foreground.sum()), 1)),
        "border_max_delta": max(side_delta.values()),
        "border_side_delta": side_delta,
    }


@pytest.mark.parametrize("orientation", ("upright", "flat"))
def test_ink_coloured_previews_and_framing(tmp_path, orientation):
    """ink_rgb tints the relief navy in all three previews while the body stays
    grey, and the exact perspective fit keeps the whole roller inside the two
    overview frames (checked for both poses: upright and flat)."""
    previews = ("ink_1.png", "ink_2.png", "ink_3.png")
    job, _ = write_job(
        tmp_path, "ink", scene_components(), orientation=orientation,
        previews=previews, ink_rgb=INK_RGB
    )
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    assert payload["warnings"] == []
    assert len(payload["previews"]) == 3
    for i, name in enumerate(previews):
        entry = payload["previews"][i]
        assert entry["ok"] is True, f"{name}: {entry.get('reason')}"
        assert entry["resolution"] == [1600, 1200], f"{name}: {entry['resolution']}"
        m = _preview_ink_metrics(tmp_path / name)
        sides = " ".join(f"{k}={v:.4f}" for k, v in m["border_side_delta"].items())
        print(
            f"\n{name}: coloured={m['coloured']:.4f} foreground={m['foreground']:.4f} "
            f"coloured/foreground={m['coloured_of_foreground']:.3f} "
            f"border_delta={m['border_max_delta']:.4f} ({sides})"
        )
        assert m["size"] == (1600, 1200)
        assert m["coloured"] >= 0.005, f"{name}: coloured fraction {m['coloured']:.4f}"
        assert m["coloured_of_foreground"] <= 0.5, (
            f"{name}: relief colouring dominates the foreground "
            f"({m['coloured_of_foreground']:.3f})"
        )
        if i in (0, 2):  # the two overviews must hold the whole roller on all
            # four 4-px border strips (top/bottom rows, left/right columns)
            assert m["border_max_delta"] <= 0.02, (
                f"{name}: roller reaches the frame border "
                f"(delta {m['border_max_delta']:.4f}, per side {m['border_side_delta']})"
            )


def _colour_split_code(job_path: str) -> str:
    """Wrapper that runs the job and reports the corner-colour split.

    The number of polygons with NO vertex above the tint threshold is
    re-derived here from raw vertex data, independently of Blender's
    polygon order and of bj's own mask code.
    """
    return (
        _import_blender_job_code()
        + "import bpy, json\n"
        + "import numpy as np\n"
        + f"bj.run(['--', {str(job_path)!r}])\n"
        + "me = bpy.data.objects['Roller'].data\n"
        + "attr = me.color_attributes['Col']\n"
        + "n = len(attr.data)\n"
        + "buf = np.empty(n * 4, dtype=np.float32)\n"
        + "attr.data.foreach_get('color_srgb', buf)\n"
        + "cols = buf.reshape(-1, 4)\n"
        + "grey = np.array([0.75, 0.78, 0.85, 1.0], dtype=np.float32)\n"
        + "ink = np.array([29 / 255.0, 56 / 255.0, 110 / 255.0, 1.0], dtype=np.float32)\n"
        + "grey_n = int((np.abs(cols - grey).max(axis=1) < 0.01).sum())\n"
        + "ink_n = int((np.abs(cols - ink).max(axis=1) < 0.01).sum())\n"
        + "body_r, relief_h, top_r = 24.485, 0.42, 24.905\n"
        + "orientation = 'ORIENTATION_PLACEHOLDER'\n"
        + "co = np.empty(len(me.vertices) * 3, dtype=np.float32)\n"
        + "me.vertices.foreach_get('co', co)\n"
        + "co = co.reshape(-1, 3)\n"
        + "if orientation == 'flat':\n"
        + "    radial = np.hypot(co[:, 0], co[:, 2] - top_r)\n"
        + "else:\n"
        + "    radial = np.hypot(co[:, 0], co[:, 1])\n"
        + "above = radial > body_r + 0.2 * relief_h\n"
        + "loop_vi = np.empty(len(me.loops), dtype=np.int32)\n"
        + "me.loops.foreach_get('vertex_index', loop_vi)\n"
        + "starts = np.empty(len(me.polygons), dtype=np.int32)\n"
        + "me.polygons.foreach_get('loop_start', starts)\n"
        + "per_poly = np.maximum.reduceat(above[loop_vi], starts)\n"
        + "below = int((~per_poly).sum())\n"
        + "print('SPLIT ' + json.dumps({\n"
        + "    'first': [float(v) for v in cols[0]],\n"
        + "    'last': [float(v) for v in cols[-1]],\n"
        + "    'grey': grey_n, 'ink': ink_n,\n"
        + "    'polygons': len(me.polygons), 'loops': n, 'below': below}))\n"
    )


@pytest.mark.parametrize("orientation", ["upright", "flat"])
def test_colour_split_by_geometry(tmp_path, orientation: str):
    """The corner colours split exactly along the geometric predicate: polygons
    with a vertex above the barrel + 20% relief height are ink, everything else
    grey - decided by geometry, not by the polygon order triangulation leaves
    behind.  Note the exact counts: grey = 3 * polygons-below-threshold, where
    besides the 17280 body triangles that set includes the relief shells' sunk
    bottom caps (inside the barrel, never visible)."""
    job, _ = write_job(
        tmp_path, f"split_{orientation}", scene_components(),
        orientation=orientation, ink_rgb=INK_RGB,
    )
    code = _colour_split_code(str(job)).replace(
        "'ORIENTATION_PLACEHOLDER'", repr(orientation)
    )
    payload = _json_line(run_blender_code(code), "SPLIT ")

    body_tris = 2 * BODY.segments * len(BODY.profile())  # 720 segments x 12 edges
    print(
        f"\n{orientation}: polygons={payload['polygons']} below={payload['below']} "
        f"grey={payload['grey']} ink={payload['ink']} "
        f"first={[round(v, 3) for v in payload['first']]} "
        f"last={[round(v, 3) for v in payload['last']]}"
    )
    assert len(payload["first"]) == 4
    for got, want in zip(payload["first"], (0.75, 0.78, 0.85, 1.0)):
        assert abs(got - want) < 0.01, f"loop 0 is not body grey: {payload['first']}"
    assert payload["loops"] == 3 * payload["polygons"]
    assert payload["below"] >= body_tris, (
        f"only {payload['below']} polygons below the threshold, body has {body_tris}"
    )
    assert payload["below"] < payload["polygons"], "no polygon counts as relief"
    assert payload["grey"] == 3 * payload["below"]
    assert payload["ink"] == 3 * (payload["polygons"] - payload["below"])
    assert payload["grey"] + payload["ink"] == payload["loops"]


# ------------------------------------------------------------------- handles


#: (radius, length) -> (male volume, female volume) in mm^3 with the default
#: HandleSpec, measured by the Blender design probe (REFERENCE.md, not in the
#: repository) after the crush-rib rework (ribs flat on the flanks, RIB_END 3)
HANDLE_VOLUMES = {
    (24.485, 78.0): (27068.680, 22200.382),
    (10.0, 20.0): (13570.842, 10438.642),
    (12.0, 30.0): (18990.904, 14122.604),
    (60.0, 200.0): (45927.589, 41059.289),
    (9.4, 16.2): (11356.413, 9300.973),
    (100.0, 78.0): (41398.842, 36530.542),
}
#: the two handle halves in job order (``Outputs.handles``: male first)
HANDLE_SIDES = handles.SIDES
#: smallest triangle area a handle STL may contain (mm^2): the exact boolean
#: and the exporter's default triangulation used to leave paper-thin slivers
#: (< 0.001 mm^2, down to exactly 0) that some slicers reject
MIN_TRIANGLE_AREA = 1e-3


def _triangle_areas(tri: np.ndarray) -> np.ndarray:
    """Area of every triangle of an (n, 3, 3) array."""
    return 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)


def _shell_count(faces: np.ndarray) -> int:
    """Connected components of a welded triangle mesh (union-find over its edges)."""
    parent = list(range(int(faces.max()) + 1))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b, c in faces:
        for u, v in ((a, b), (b, c), (c, a)):
            ru, rv = find(int(u)), find(int(v))
            if ru != rv:
                parent[ru] = rv
    return len({find(int(i)) for i in np.unique(faces)})


def _warm_fraction(path: Path) -> float:
    """Fraction of pixels that are clearly warm (red over blue by > 0.15).

    The assembled preview colours the male handle orange and the pin red;
    the roller (blue-grey body, navy ink) and the grey background never get
    there, so this count says whether a handle is in the frame.
    """
    rgb = np.asarray(Image.open(path).convert("RGB")).astype(np.float32) / 255.0
    return float(((rgb[..., 0] - rgb[..., 2] > 0.15) & (rgb[..., 0] > 0.3)).mean())


def _foreground_extent(path: Path) -> tuple[float, float, bool]:
    """(width fraction, height fraction, touches the border) of the subject.

    Foreground as in blender_job.frame_report: pixels differing from the
    corner-median background by more than 0.04; the bounding box of those
    pixels as fractions of the frame's width and height, and whether any of
    them lies on the outermost 2-px border strips (something cut off).
    """
    rgb = np.asarray(Image.open(path).convert("RGB")).astype(np.float32) / 255.0
    k = 16
    corners = np.concatenate([
        rgb[:k, :k].reshape(-1, 3), rgb[:k, -k:].reshape(-1, 3),
        rgb[-k:, :k].reshape(-1, 3), rgb[-k:, -k:].reshape(-1, 3),
    ])
    background = np.median(corners, axis=0)
    foreground = np.abs(rgb - background).max(axis=2) > 0.04
    rows = np.flatnonzero(foreground.any(axis=1))
    cols = np.flatnonzero(foreground.any(axis=0))
    border = foreground[:2].any() or foreground[-2:].any() or foreground[:, :2].any() or foreground[:, -2:].any()
    return (cols[-1] - cols[0] + 1) / rgb.shape[1], (rows[-1] - rows[0] + 1) / rgb.shape[0], bool(border)


def test_handle_assembly_matrix_puts_eye_on_axis(tmp_path):
    """assembly_matrix: in both output poses the pin-eye centre of either
    half, (+-(s + PLATE_THICKNESS / 2), 0, 0) in handle coordinates, lands on
    the roller's axis in the scene (upright: x = y = 0; flat: x = 0 and
    z = top_radius), at the right place along it; the rotation is proper.

    mathutils stores matrices as float32, so top_radius = 24.905 comes back
    as 24.90500069 (7e-7 off): the tolerance is float32 rounding, 1e-5."""
    code = (
        _import_blender_job_code()
        + "import json\n"
        + "from mathutils import Vector\n"
        + "body = bj.contracts.BodySpec()\n"
        + "dims = bj.handles.dimensions(body)\n"
        + "res = {}\n"
        + "for orientation in ('upright', 'flat'):\n"
        + "    M = bj.assembly_matrix(orientation, body)\n"
        + "    eyes = {}\n"
        + "    for side in bj.handles.SIDES:\n"
        + "        sign = 1.0 if side == 'male' else -1.0\n"
        + "        h = Vector((sign * (dims.s + bj.handles.PLATE_THICKNESS / 2.0), 0.0, 0.0))\n"
        + "        eyes[side] = [float(v) for v in (M @ h)]\n"
        + "    res[orientation] = {'eyes': eyes, 'det': M.to_3x3().determinant()}\n"
        + "print('EYE ' + json.dumps(res))\n"
    )
    payload = _json_line(run_blender_code(code), "EYE ")
    dims = handles.dimensions(BODY)
    along = dims.s + handles.PLATE_THICKNESS / 2.0
    atol = 1e-5  # float32 storage of mathutils.Matrix (see the docstring)
    for orientation in ("upright", "flat"):
        assert abs(payload[orientation]["det"] - 1.0) < 1e-12, orientation
        for side in handles.SIDES:
            sign = 1.0 if side == handles.MALE else -1.0
            x, y, z = payload[orientation]["eyes"][side]
            if orientation == "upright":
                assert abs(x) < 1e-9 and abs(y) < 1e-9, (orientation, side, x, y, z)
                assert abs(z - (BODY.length / 2.0 + sign * along)) < atol, (side, z)
            else:
                assert abs(x) < 1e-9 and abs(z - BODY.top_radius) < atol, (orientation, side, x, y, z)
                assert abs(y - sign * along) < atol, (side, y)


@pytest.mark.parametrize(("radius", "length"), sorted(HANDLE_VOLUMES))
def test_handles_are_closed_single_shells(tmp_path, radius, length):
    """``handles=True`` on the six reference rollers: the payload lists both
    halves (male, then female), each STL is one closed shell (every welded
    edge has exactly 2 faces, one connected component) without degenerate
    triangles (every triangle at least 0.001 mm^2), the volume is the probe's
    reference and the print bounding box is ``handles.print_bbox``.  No
    assembled preview was requested."""
    body = contracts.BodySpec.with_radius(radius, length)
    job, _ = write_job(tmp_path, "handles", [], body=body, handles=True)
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    entries = payload["handles"]
    assert [e["side"] for e in entries] == ["male", "female"]
    assert payload["assembled_preview"] is None
    assert payload["warnings"] == []
    assert not (tmp_path / "preview_assembled.png").exists()

    dims = handles.dimensions(body)
    for entry, side, ref_volume in zip(entries, handles.SIDES, HANDLE_VOLUMES[(radius, length)]):
        path = Path(entry["path"])
        assert entry["path"] == str(tmp_path / f"handles_{side}.stl")
        assert path.is_file() and path.stat().st_size > 0, f"{side}: no STL"
        tri = read_stl(path)
        assert len(tri) == entry["triangles"] > 0
        faces = weld(tri)
        counts = edge_face_counts(faces)
        assert (counts == 2).all(), f"{side}: {(counts != 2).sum()} edges without exactly 2 faces"
        assert _shell_count(faces) == 1, f"{side}: not one connected shell"
        areas = _triangle_areas(tri)
        assert areas.min() >= MIN_TRIANGLE_AREA, (
            f"{side}: {int((areas < MIN_TRIANGLE_AREA).sum())} triangles below "
            f"{MIN_TRIANGLE_AREA} mm^2, smallest {areas.min():.2e} mm^2"
        )
        volume = signed_volume(tri)
        assert abs(volume - ref_volume) < 1.0, f"{side}: volume {volume:.3f} vs {ref_volume}"
        assert abs(volume - entry["volume_mm3"]) < 0.05, side  # STL is float32
        lo, hi = handles.print_bbox(side, dims)
        points = tri.reshape(-1, 3)
        assert np.allclose(points.min(axis=0), lo, atol=1e-3), f"{side}: min {points.min(axis=0)}"
        assert np.allclose(points.max(axis=0), hi, atol=1e-3), f"{side}: max {points.max(axis=0)}"
        assert entry["bbox_mm"][0] == pytest.approx(lo, abs=1e-3), side
        assert entry["bbox_mm"][1] == pytest.approx(hi, abs=1e-3), side


def test_assembled_preview_renders(tmp_path):
    """handles + assembled_preview + reference pin on the default roller, with
    the three roller previews: the assembly renders at 1600x1200 (handles
    visible), the three roller previews of the same job are still valid and
    show no handle (the handles are built only after them)."""
    previews = ("preview_low.png", "preview_mid.png", "preview_back.png")
    job, _ = write_job(
        tmp_path, "assembly", scene_components(), previews=previews, handles=True,
        assembled_preview=True, pin_stl=str(ROOT / "assets" / "pin.stl"),
    )
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    assert payload["warnings"] == []
    assert len(payload["handles"]) == 2
    assembled = payload["assembled_preview"]
    assert assembled["ok"] is True, assembled
    assert assembled["resolution"] == [1600, 1200]
    assert assembled["attempts"] == 1
    assert assembled["path"] == str(tmp_path / "preview_assembled.png")
    _assert_valid_preview(tmp_path / "preview_assembled.png", assembled["resolution"])
    warm = _warm_fraction(tmp_path / "preview_assembled.png")
    print(f"\npreview_assembled.png: warm (handle / pin) fraction {warm:.4f}")
    assert warm > 0.02, f"no handle visible in the assembled preview ({warm:.4f} warm)"
    # the camera frames the actual vertices: the subject fills the frame on
    # its long side (1 / 1.12 = 89 %), not the seven tenths of the box corners,
    # and nothing of it is cut off at the border
    width_frac, height_frac, touches_border = _foreground_extent(tmp_path / "preview_assembled.png")
    print(f"preview_assembled.png: subject covers {width_frac:.1%} of the width, {height_frac:.1%} of the height")
    assert max(width_frac, height_frac) >= 0.85, (width_frac, height_frac)
    assert not touches_border, (width_frac, height_frac)

    assert len(payload["previews"]) == 3
    for i, name in enumerate(previews):
        entry = payload["previews"][i]
        assert entry["ok"] is True, f"{name}: {entry.get('reason')}"
        _assert_valid_preview(tmp_path / name, entry["resolution"])
        assert _warm_fraction(tmp_path / name) < 0.001, f"{name}: a handle shows in a roller preview"
    # the two overview frames keep their 12%-margin framing: nothing of the
    # assembly reaches the border (the handles would stick out above the roller)
    for name in (previews[0], previews[2]):
        m = _preview_ink_metrics(tmp_path / name)
        assert m["border_max_delta"] <= 0.02, f"{name}: something reaches the frame border"


def test_job_without_handles_adds_nothing(tmp_path):
    """A job without ``handle``: the payload carries an empty handle list and
    no assembled preview, and no handle file or assembly PNG is written."""
    job, _ = write_job(tmp_path, "plain", [])
    proc, _ = run_job(job)
    payload = ok_payload(proc)
    assert payload["handles"] == []
    assert payload["assembled_preview"] is None
    assert not (tmp_path / "preview_assembled.png").exists()
    assert sorted(p.name for p in tmp_path.glob("*.stl")) == ["plain.stl"]
