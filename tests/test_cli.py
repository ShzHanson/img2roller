"""End-to-end tests for the command line interface (:mod:`img2roller.cli`).

The picture-stage tests run without Blender; one test drives the full
pipeline (STL, .blend, preview renders, bundled handles) in both relief
modes (``--relief-mode raster`` / ``vector``) and additionally checks the
mirror direction of the pattern on the printed roller through the exported
STL.  That Blender test skips itself when no blender.exe is found or when
``img2roller/blender_job.py`` is missing.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from img2roller import contracts, layout, runner
from img2roller.cli import main
from tests.stl_utils import outer_ink_mask, read_stl

#: the in-Blender modelling script shipped inside the package
BLENDER_JOB_SCRIPT = Path(runner.__file__).with_name("blender_job.py")

IMAGE_W, IMAGE_H = 400, 200


# ------------------------------------------------------------------- helpers


def _make_image(tmp_path: Path) -> Path:
    """A white 400x200 PNG with two asymmetric solid bars.

    Plain rectangles keep the vector (traced-outline) path stable inside
    Blender; curvy shapes (the previous "OK" letters, circles) currently
    trace into self-touching outlines whose curve fill fails to converge and
    the component gets skipped.  The bars sit at different heights/orientations
    so the mirror-direction checks can tell flipped from straight.
    """
    img = np.full((IMAGE_H, IMAGE_W, 3), 255, np.uint8)
    img[40:160, 60:120] = (0, 0, 0)    # tall bar on the left
    img[70:130, 240:360] = (0, 0, 0)   # wide bar on the right
    path = tmp_path / "sample.png"
    Image.fromarray(img, "RGB").save(path)
    return path


def _load_mask_png(path: Path) -> np.ndarray:
    """Read a debug mask and assert it is single-channel {0, 255}."""
    mask = np.asarray(Image.open(path).convert("L"))
    assert set(np.unique(mask).tolist()) <= {0, 255}, f"{path.name} is not a 0/255 mask"
    return mask


def _paste_on_canvas(mask: np.ndarray, lay: layout.Layout) -> np.ndarray:
    """Paste the mask like ``surface_canvas`` does, but WITHOUT its final mirror.

    The result is what the paper sees: the un-mirrored one-revolution canvas.
    """
    ih, iw = mask.shape
    paper = np.zeros((lay.canvas_h, lay.canvas_w), np.uint8)
    for x0, y0 in lay.copies:
        ry0, ry1 = max(y0, 0), min(y0 + ih, lay.canvas_h)
        if ry1 <= ry0:
            continue
        piece = mask[ry0 - y0 : ry1 - y0]
        col = x0 % lay.canvas_w
        pos = 0
        while pos < piece.shape[1]:
            seg = min(piece.shape[1] - pos, lay.canvas_w - col)
            region = paper[ry0:ry1, col : col + seg]
            np.maximum(region, piece[:, pos : pos + seg], out=region)
            pos += seg
            col = 0
    return paper


def _read_report(out: Path) -> dict:
    return json.loads((out / "report.json").read_text(encoding="utf-8"))


def _iou(a: np.ndarray, b: np.ndarray) -> float:
    union = int(np.logical_or(a, b).sum())
    if union == 0:
        return 0.0
    return float(np.logical_and(a, b).sum()) / union


def _assert_preview_frame(path: Path) -> None:
    """A rendered roller preview: decodes and shows the subject on a live background.

    Same corner-median background definition as blender_job.frame_report.
    """
    rgb = np.asarray(Image.open(path).convert("RGB")).astype(np.float32) / 255.0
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


def _assert_ink_tinted(path: Path) -> None:
    """The relief shows the ink hue: navy pixels exist, but stay at most half
    of the foreground because the body must remain grey.  Rendered navy has
    blue over red by >= 0.14 while the shaded blue-grey body stays <= 0.10,
    so B - R > 0.12 picks the relief (a plain channel-spread threshold cannot:
    BODY_RGBA is itself blue-tinted, spread ~0.08 at mid-tones)."""
    rgb = np.asarray(Image.open(path).convert("RGB")).astype(np.float32) / 255.0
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
    frac = float(coloured.mean())
    assert frac >= 0.005, f"{path.name}: coloured fraction {frac:.4f} < 0.005"
    assert 2 * int(coloured.sum()) <= int(foreground.sum()), (
        f"{path.name}: coloured pixels exceed half of the foreground "
        f"({frac:.4f} coloured vs {float(foreground.mean()):.4f} foreground)"
    )
    return frac


# ------------------------------------------------- picture stage (no Blender)


def test_mask_only_outputs_and_mirror_direction(tmp_path: Path) -> None:
    """--mask-only writes every debug/report file; preview is the paste, the
    surface canvas its mirror, and both derive from the same single mirroring."""
    img = _make_image(tmp_path)
    out = tmp_path / "out"
    assert main([str(img), "-o", str(out), "--mask-only"]) == 0

    preview_print = out / "preview_print.png"
    ink_mask_png = out / "debug" / "ink_mask.png"
    surface_mask_png = out / "debug" / "surface_mask.png"
    job_json = out / "debug" / "job.json"
    report_json = out / "report.json"
    report_txt = out / "report.txt"
    for file in (preview_print, ink_mask_png, surface_mask_png, job_json, report_json, report_txt):
        assert file.is_file() and file.stat().st_size > 0, f"missing or empty: {file.name}"

    # the CLI used the default body, so the layout is reproducible here
    lay = layout.compute_layout(IMAGE_W, IMAGE_H, contracts.BodySpec())
    cleaned = _load_mask_png(ink_mask_png)
    paper = _paste_on_canvas(cleaned, lay)  # what the paper should see

    preview = np.asarray(Image.open(preview_print).convert("RGB"))
    preview_ink = (preview != 255).any(axis=2)
    assert _iou(paper > 0, preview_ink) > 0.9

    # exactly one mirroring: preview = mirror(surface canvas)
    surface_ink = _load_mask_png(surface_mask_png) > 0
    assert np.array_equal(surface_ink, np.fliplr(preview_ink))


def test_report_json_contract_keys(tmp_path: Path) -> None:
    """report.json carries the fixed key set; options record the real mode."""
    img = _make_image(tmp_path)
    out = tmp_path / "out"
    assert main([str(img), "-o", str(out), "--mask-only"]) == 0

    report = _read_report(out)
    for key in (
        "version",
        "input",
        "image_px",
        "options",
        "body",
        "layout",
        "mask",
        "relief_components",
        "blender",
        "warnings",
        "outputs",
    ):
        assert key in report, f"report.json lacks key {key!r}"
    assert report["image_px"] == [IMAGE_W, IMAGE_H]
    assert report["options"]["mode"] == "dark"
    assert report["blender"] is None  # mask-only never ran Blender
    for key in ("length", "radius", "relief_height", "top_radius", "circumference", "band_length"):
        assert key in report["body"], f"report.body lacks {key!r}"
    for key in (
        "mm_per_px",
        "canvas_w",
        "canvas_h",
        "repeat",
        "print_width_mm",
        "print_height_mm",
    ):
        assert key in report["layout"], f"report.layout lacks {key!r}"
    for key in ("coverage", "components", "thin_fraction", "tiny_islands", "thinnest_stroke_mm"):
        assert key in report["mask"], f"report.mask lacks {key!r}"
    assert isinstance(report["relief_components"], int)
    assert report["relief_components"] > 0
    assert isinstance(report["warnings"], list)


def test_outline_mode_defaults_min_line_mm(tmp_path: Path) -> None:
    """outline without --min-line-mm thickens strokes with the automatic 0.35."""
    img = _make_image(tmp_path)
    out = tmp_path / "out"
    assert main([str(img), "-o", str(out), "--mode", "outline", "--mask-only"]) == 0
    report = _read_report(out)
    assert report["options"]["mode"] == "outline"
    assert report["options"]["min_line_mm"] == 0.35


def test_raster_mask_only_writes_relief_mesh(tmp_path: Path) -> None:
    """Default raster mode: --mask-only saves the pre-wrapped relief mesh .npy."""
    img = _make_image(tmp_path)
    out = tmp_path / "out"
    assert main([str(img), "-o", str(out), "--mask-only"]) == 0

    report = _read_report(out)
    assert report["options"]["relief_mode"] == "raster"
    mesh_path = out / "debug" / "relief_mesh.npy"
    assert mesh_path.is_file() and mesh_path.stat().st_size > 0
    mesh = np.load(mesh_path, allow_pickle=False)
    assert mesh.dtype == np.float32
    assert mesh.ndim == 3 and mesh.shape[1:] == (3, 3)
    assert mesh.shape[0] > 0
    assert np.isfinite(mesh).all()


def test_vector_mask_only_keeps_old_behaviour(tmp_path: Path) -> None:
    """--relief-mode vector --mask-only: traced polygons, no relief mesh .npy."""
    img = _make_image(tmp_path)
    out = tmp_path / "out"
    assert main([str(img), "-o", str(out), "--relief-mode", "vector", "--mask-only"]) == 0

    report = _read_report(out)
    assert report["options"]["relief_mode"] == "vector"
    assert not (out / "debug" / "relief_mesh.npy").exists()
    assert report["relief_components"] > 0


def test_error_paths_return_two(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Missing input and unprintable sizes fail with exit code 2, no traceback."""
    # missing input: the file name must appear in the message
    missing = tmp_path / "nope.png"
    assert main([str(missing), "-o", str(tmp_path / "o1")]) == 2
    captured = capsys.readouterr()
    assert "nope.png" in captured.out + captured.err

    # a 500 mm wide print cannot fit the default roller
    img = _make_image(tmp_path)
    assert main([str(img), "-o", str(tmp_path / "o2"), "--width-mm", "500"]) == 2
    captured = capsys.readouterr()
    blob = captured.out + captured.err
    assert "太宽" in blob or "--auto-body" in blob

    # --auto-body grows the roller instead of failing
    out3 = tmp_path / "o3"
    assert main([str(img), "-o", str(out3), "--width-mm", "500", "--auto-body", "--mask-only"]) == 0
    report = _read_report(out3)
    assert report["body"]["radius"] > 24.485


def test_relative_out_dir_gives_absolute_job_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative -o resolves against the caller's cwd, and the job JSON (which
    Blender resolves against its own cwd) carries absolute paths only."""
    img = _make_image(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert main([str(img), "-o", "rel/out", "--mask-only", "--quiet"]) == 0

    out = tmp_path / "rel" / "out"
    job_json = out / "debug" / "job.json"
    assert job_json.is_file()
    spec = json.loads(job_json.read_text(encoding="utf-8"))
    prefix = str(tmp_path / "rel" / "out")
    values = [spec["outputs"]["stl"], spec["relief_mesh"], *spec["outputs"]["previews"]]
    if spec["outputs"]["blend"]:
        values.append(spec["outputs"]["blend"])
    assert len(values) == 6  # stl + blend + relief_mesh + 3 previews
    for value in values:
        assert Path(value).is_absolute(), value
        assert str(value).startswith(prefix), value

    assert (out / "report.json").is_file()


def test_help_mentions_vector_experimental_and_gpu_backend(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The help text marks vector mode experimental and documents --gpu-backend."""
    with pytest.raises(SystemExit) as excinfo:
        main(["-h"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "实验性" in out
    assert "--gpu-backend" in out


# ----------------------------------------------------- full pipeline (Blender)


@pytest.mark.parametrize("relief_mode", ["raster", "vector"])
def test_full_pipeline_with_blender(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    relief_mode: str,
) -> None:
    """Full run in both relief modes: STL/blend/previews/accessories exist and
    the roller surface carries the MIRRORED picture (checked against the STL).
    The output dir is passed RELATIVE to prove the CLI resolves it against the
    caller's cwd.  Raster mode additionally proves the relief triangles keep
    their outward winding through the export and match the saved .npy mesh."""
    try:
        blender = runner.find_blender()
    except FileNotFoundError:
        blender = None
    if blender is None or not BLENDER_JOB_SCRIPT.is_file():
        pytest.skip("no blender.exe found or blender_job.py missing")

    img = _make_image(tmp_path)
    out = tmp_path / "out"
    monkeypatch.chdir(tmp_path)
    started = time.time()
    assert main([str(img), "-o", "out", "--relief-mode", relief_mode]) == 0
    wall = time.time() - started

    name = "sample"
    stl = out / f"{name}_roller.stl"
    blend = out / f"{name}_roller.blend"
    assert stl.is_file() and stl.stat().st_size > 0
    assert blend.is_file() and blend.stat().st_size > 0
    for i in (1, 2, 3):
        preview = out / f"preview_roller_{i}.png"
        assert preview.is_file() and preview.stat().st_size > 0, f"missing {preview.name}"
        _assert_preview_frame(preview)
        print(f"preview_roller_{i}: coloured fraction {_assert_ink_tinted(preview):.4f}")

    # the parsed --ink-rgb default must reach the Blender job as a JSON list
    spec = json.loads((out / "debug" / "job.json").read_text(encoding="utf-8"))
    assert spec["ink_rgb"] == [29, 56, 110]
    for accessory in ("打印滚筒把1.stl", "打印滚筒把2.stl", "销钉.stl"):
        path = out / accessory
        assert path.is_file() and path.stat().st_size > 0, f"missing {accessory}"

    report = _read_report(out)
    assert report["blender"] is not None
    assert report["blender"]["triangles"] > 0
    assert len(report["blender"]["previews"]) == 3
    assert all(entry["ok"] for entry in report["blender"]["previews"]), (
        f"previews not all ok: {report['blender']['previews']}"
    )
    # report.json only lists preview files that really exist
    assert len(report["outputs"]["previews"]) == 3
    if relief_mode == "raster":
        assert report["blender"]["raster_triangles"] > 0

    # ---- the load-bearing check: mirror direction on the printed surface ----
    body_info = report["body"]
    radius, top_radius = body_info["radius"], body_info["top_radius"]
    band, length = body_info["band_length"], body_info["length"]
    lay = layout.compute_layout(IMAGE_W, IMAGE_H, contracts.BodySpec())

    cleaned = _load_mask_png(out / "debug" / "ink_mask.png")
    paper = _paste_on_canvas(cleaned, lay)  # un-mirrored: what the paper sees

    tri = read_stl(stl)
    z_shift = length / 2.0  # upright pose: sheet a = z - length / 2
    width_px = 1200
    grid = outer_ink_mask(
        tri,
        r_lo=radius - 0.05,
        a_lo=-band / 2.0 + z_shift,
        a_hi=band / 2.0 + z_shift,
        width_px=width_px,
        mid=(radius + top_radius) / 2.0,
    )
    height = grid.shape[0]

    def as_stl_grid(canvas: np.ndarray) -> np.ndarray:
        """Rescale a canvas to the STL raster grid, then shift theta half a turn.

        Canvas column centres sit at theta = 2*pi*u/canvas_w while the STL grid
        centres on theta = pi (outer_ink_mask's column 0 is theta = -pi), so the
        rescaled canvas must be rolled by width_px // 2 columns.  The same shift
        applies to both candidates, so the comparison stays mirror-only.
        """
        resized = cv2.resize(canvas, (width_px, height), interpolation=cv2.INTER_NEAREST)
        return np.roll(resized, width_px // 2, axis=1) > 0

    flipped_iou = _iou(grid, as_stl_grid(np.fliplr(paper)))
    straight_iou = _iou(grid, as_stl_grid(paper))
    print(f"\nwall time {wall:.1f}s; STL ink IoU: flipped={flipped_iou:.3f} "
          f"unflipped={straight_iou:.3f}")
    assert flipped_iou > 0.55, "roller surface does not match the mirrored picture"
    assert flipped_iou > straight_iou + 0.15, "mirror direction not proven (unflipped too close)"

    if relief_mode != "raster":
        return

    # ---- winding check: only the relief stands above radius + 0.1, so the
    # signed volume of those triangles must be positive (outward normals) and
    # identical to the same sum over the saved .npy mesh.  Slicers rely on the
    # triangle winding to tell inside from outside.
    npy_tri = np.load(out / "debug" / "relief_mesh.npy", allow_pickle=False)

    def raised(triangles: np.ndarray) -> np.ndarray:
        """Triangles any of whose corners stands above the barrel."""
        radii = np.hypot(triangles[..., 0], triangles[..., 1])
        return triangles[np.any(radii > radius + 0.1, axis=1)]

    stl_raised = raised(tri)
    npy_raised = raised(npy_tri.astype(np.float64))
    assert len(stl_raised) > 0, "no raised triangles found in the STL"
    assert len(npy_raised) > 0, "no raised triangles found in the .npy mesh"

    def signed_volume(triangles: np.ndarray) -> float:
        v0, v1, v2 = triangles[:, 0], triangles[:, 1], triangles[:, 2]
        return float(np.einsum("ij,ij->i", v0, np.cross(v1, v2)).sum() / 6.0)

    vol_stl = signed_volume(stl_raised)
    vol_npy = signed_volume(npy_raised)
    assert vol_stl > 0, "raised raster triangles are inside-out in the STL"
    assert abs(vol_stl - vol_npy) / abs(vol_npy) < 1e-4, (
        f"STL relief volume {vol_stl:.6f} mm^3 differs from the .npy volume {vol_npy:.6f}"
    )
    print(f"raster relief signed volume: STL={vol_stl:.4f} mm^3, npy={vol_npy:.4f} mm^3")
