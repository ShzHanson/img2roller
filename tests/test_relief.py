"""Tests for the raster relief mesher (img2roller.relief)."""
import math
import time
from pathlib import Path

import numpy as np
import pytest

from img2roller import contracts, imaging, layout
from img2roller.relief import bridge_diagonals, raster_relief_mesh

BODY = contracts.BodySpec()
RELIEF = contracts.ReliefSpec(max_edge=5.0)  # L = 10 px at p ~ 0.5
W, H = 314, 124
P = BODY.circumference / W  # ~0.4983 mm per px


def _canvas() -> np.ndarray:
    return np.zeros((H, W), dtype=np.uint8)


def _radii(tris: np.ndarray) -> np.ndarray:
    """Radius of every triangle corner, (N, 3)."""
    xy = tris[..., :2].astype(np.float64)
    return np.hypot(xy[..., 0], xy[..., 1])


# ---------------------------------------------------------------- helpers


def _weld(tris: np.ndarray, decimals: int = 5):
    """Merge coincident vertices (tolerance 1e-5) -> (vertices, faces)."""
    uniq, inv = np.unique(np.round(tris, decimals).reshape(-1, 3), axis=0, return_inverse=True)
    return uniq, inv.reshape(-1, 3)


def _directed_edges(faces: np.ndarray) -> np.ndarray:
    return np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])


def edge_use_counts(tris: np.ndarray) -> np.ndarray:
    """Number of faces sharing each undirected edge, after welding."""
    _, faces = _weld(tris)
    _, keys = np.unique(np.sort(_directed_edges(faces), axis=1), axis=0, return_inverse=True)
    return np.bincount(keys)


def weld_and_check(tris: np.ndarray) -> None:
    """Assert the welded mesh is a closed manifold with consistent winding.

    Every undirected edge must be shared by exactly two faces, and those two
    faces must traverse the edge in opposite directions.
    """
    _, faces = _weld(tris)
    directed = _directed_edges(faces)
    keys = np.sort(directed, axis=1)
    _, inv_keys, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    assert counts.min() == 2 and counts.max() == 2, (
        f"mesh is not closed: edge use counts {np.unique(counts)} "
        f"(expected exactly 2 everywhere)"
    )
    order = np.argsort(inv_keys, kind="stable")
    forward, backward = directed[order][0::2], directed[order][1::2][:, ::-1]
    assert np.array_equal(forward, backward), "adjacent faces wind the shared edge the same way"


def signed_volume(tris: np.ndarray) -> float:
    v0, v1, v2 = (tris[:, i].astype(np.float64) for i in range(3))
    return float(np.sum(v0 * np.cross(v1, v2)) / 6.0)


def component_count(tris: np.ndarray) -> int:
    """Connected components of the welded mesh's vertex/edge graph."""
    _, faces = _weld(tris)
    if faces.size == 0:
        return 0
    edges = _directed_edges(faces)
    parent = np.arange(int(faces.max()) + 1)

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = int(parent[i])
        return i

    for a, b in edges:
        ra, rb = find(int(a)), find(int(b))
        if ra != rb:
            parent[ra] = rb
    return len({find(i) for i in range(len(parent))})


def _components4(mask: np.ndarray) -> int:
    """4-connected components of a boolean mask (no wrap-around)."""
    m = np.asarray(mask) > 0
    seen = np.zeros_like(m, dtype=bool)
    count = 0
    for y, x in zip(*np.nonzero(m)):
        if seen[y, x]:
            continue
        count += 1
        stack = [(int(y), int(x))]
        seen[y, x] = True
        while stack:
            cy, cx = stack.pop()
            for ny, nx in ((cy + 1, cx), (cy - 1, cx), (cy, cx + 1), (cy, cx - 1)):
                if 0 <= ny < m.shape[0] and 0 <= nx < m.shape[1] and m[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
    return count


def _has_diagonal_pinch(mask: np.ndarray) -> bool:
    """True if any 2x2 block is one of the two diagonal-only pinch patterns."""
    m = np.asarray(mask) > 0
    h, w = m.shape
    pad = np.zeros((h + 1, w + 1), dtype=bool)
    pad[:h, :w] = m
    tl, tr = pad[:-1, :-1], pad[:-1, 1:]
    bl, br = pad[1:, :-1], pad[1:, 1:]
    return bool(np.any(tl & br & ~tr & ~bl) or np.any(tr & bl & ~tl & ~br))


# ------------------------------------------------------------------ tests


def test_bridge_diagonals_removes_checkerboard():
    mask = np.zeros((10, 12), dtype=np.uint8)
    yy, xx = np.indices((8, 8))
    mask[:8, :8] = ((yy + xx) % 2) * 255  # pure checkerboard: every ink pixel pinches
    mask[9, 11] = 255  # an isolated pixel that must survive untouched
    out = bridge_diagonals(mask)
    assert out.shape == mask.shape and out.dtype == np.uint8
    assert set(np.unique(out).tolist()) <= {0, 255}
    assert out[9, 11] == 255
    assert not _has_diagonal_pinch(out)  # no checkerboard left
    assert _components4(out) <= _components4(mask)  # bridging only merges, never splits


def test_single_pixel_box():
    canvas = _canvas()
    canvas[60, 157] = 255
    tris = raster_relief_mesh(canvas, P, BODY, RELIEF)
    assert tris.shape == (12, 3, 3)  # 6 quads: top, bottom, 2 end walls, 2 side walls
    assert tris.dtype == np.float32
    weld_and_check(tris)
    r_top, r_bot = BODY.top_radius, BODY.radius - RELIEF.sink
    expected = P * P * (r_top - r_bot)
    assert abs(signed_volume(tris) - expected) <= 0.02 * expected


def test_single_row_strip():
    canvas = _canvas()
    canvas[60, 100:130] = 255  # one row, 30 px -> 3 blocks at L = 10
    tris = raster_relief_mesh(canvas, P, BODY, RELIEF)
    weld_and_check(tris)
    r = _radii(tris)
    r_top, r_bot = BODY.top_radius, BODY.radius - RELIEF.sink
    at_top = np.all(np.abs(r - r_top) < 1e-4, axis=1)
    at_bot = np.all(np.abs(r - r_bot) < 1e-4, axis=1)
    assert int(at_top.sum()) == 6  # 3 blocks x 2 triangles
    assert int(at_bot.sum()) == 6
    wall = ~at_top & ~at_bot
    assert int(wall.sum()) == 16  # 4 end-wall + 2 x (3 blocks x 2) side-wall triangles
    expected = 30 * P * P * (r_top - r_bot)
    assert abs(signed_volume(tris) - expected) <= 0.02 * expected


def test_diagonal_pinch_bridging():
    canvas = _canvas()
    canvas[10, 10] = 255
    canvas[11, 11] = 255
    raw = raster_relief_mesh(canvas, P, BODY, RELIEF, bridge=False)
    counts = edge_use_counts(raw)
    assert (counts == 4).any()  # the pinch edge is used by 4 faces at once
    bridged = raster_relief_mesh(canvas, P, BODY, RELIEF, bridge=True)
    weld_and_check(bridged)  # bridged 3-pixel L shape: closed manifold
    assert component_count(bridged) == 1


def test_seam_crossing_run():
    canvas = _canvas()
    canvas[60, W - 1] = 255
    canvas[60, 0] = 255  # same run, across the seam
    tris = raster_relief_mesh(canvas, P, BODY, RELIEF)
    assert tris.shape == (12, 3, 3)  # exactly one run: 6 quads
    weld_and_check(tris)
    assert component_count(tris) == 1  # one closed shell, not two
    r = _radii(tris)
    at_top = np.all(np.abs(r - BODY.top_radius) < 1e-4, axis=1)
    top = tris[at_top]
    assert top.shape[0] == 2  # one cap quad over the seam-crossing run
    corners = np.unique(np.round(top.reshape(-1, 3), 5), axis=0)
    assert corners.shape[0] == 4
    theta = np.mod(np.arctan2(corners[:, 1], corners[:, 0].astype(np.float64)), 2.0 * np.pi)
    eps = 0.1
    assert np.all((theta < eps) | (theta > 2.0 * np.pi - eps))  # all near theta ~ 0
    assert (theta > np.pi).any() and (theta < np.pi).any()  # s runs past one period
    assert np.all(corners[:, 0] > BODY.top_radius - 0.01)  # x ~ +R_top
    assert np.all(np.abs(corners[:, 1]) < 2.0 * P)  # y ~ 0


def test_empty_mask():
    tris = raster_relief_mesh(_canvas(), P, BODY, RELIEF)
    assert tris.shape == (0, 3, 3)
    assert tris.dtype == np.float32


def test_real_surface_mask():
    """The real example picture: meshing is quick and every shell is closed."""
    image = Path(__file__).resolve().parents[1] / "examples" / "geometric_shapes.png"
    assert image.is_file()
    rgb = imaging.load_image(str(image))
    h, w = rgb.shape[:2]
    body, relief = contracts.BodySpec(), contracts.ReliefSpec()
    lay = layout.compute_layout(w, h, body)          # default --fit layout
    ink = imaging.ink_mask(rgb, mode="dark")         # the CLI's default mode
    canvas = imaging.surface_canvas(ink, lay)
    assert canvas.any()
    start = time.perf_counter()
    tris = raster_relief_mesh(canvas, lay.mm_per_px, body, relief)
    elapsed = time.perf_counter() - start
    assert elapsed < 5.0, f"meshing took {elapsed:.2f}s"
    assert tris.ndim == 3 and tris.shape[1:] == (3, 3)
    assert tris.dtype == np.float32
    assert tris.shape[0] > 200_000                    # a real picture, not a toy shape (measured about 0.71 M)
    assert np.isfinite(tris).all()
    weld_and_check(tris)
