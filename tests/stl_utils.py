"""Numpy-only helpers for checking the STLs written by the Blender job.

``outer_ink_mask`` is a re-work of ``tools/unwrap_exact.py``: an exact
rasterisation of the roller's outer surface into a (theta, a) grid, with the
axis along +Z through the origin (x, y are the radial plane).
"""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

#: default body dimensions (see contracts.BodySpec) - the ink threshold sits
#: midway between the barrel radius and the ink (relief top) radius
RADIUS = 24.485
RELIEF_HEIGHT = 0.42
TOP_RADIUS = RADIUS + RELIEF_HEIGHT
MID_RADIUS = (RADIUS + TOP_RADIUS) / 2.0

_STL_DTYPE = np.dtype([("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("attr", "<u2")])


def read_stl(path) -> np.ndarray:
    """Read a binary STL; returns (n, 3, 3) float64 triangle corners.

    Raises ValueError for anything that is not a binary STL.
    """
    data = Path(path).read_bytes()
    if len(data) < 84:
        raise ValueError(f"{path}: too small to be a binary STL ({len(data)} bytes)")
    (count,) = struct.unpack_from("<I", data, 80)
    if len(data) != 84 + 50 * count:
        raise ValueError(
            f"{path}: not a binary STL (header says {count} facets, "
            f"file size {len(data)} != {84 + 50 * count})"
        )
    rec = np.frombuffer(data, dtype=_STL_DTYPE, count=count, offset=84)
    return rec["v"].astype(np.float64)


def weld(tri, tol=1e-4) -> np.ndarray:
    """Merge triangle corners that share a coordinate; returns (n, 3) indices."""
    tri = np.asarray(tri, dtype=np.float64)
    keys = np.round(tri.reshape(-1, 3) / tol).astype(np.int64)
    _, inverse = np.unique(keys, axis=0, return_inverse=True)
    return inverse.reshape(-1, 3).astype(np.int64)


def weld_points(tri, tol=1e-4) -> np.ndarray:
    """One representative coordinate per welded vertex (same indexing as weld())."""
    tri = np.asarray(tri, dtype=np.float64)
    flat = tri.reshape(-1, 3)
    keys = np.round(flat / tol).astype(np.int64)
    uniq, inverse = np.unique(keys, axis=0, return_inverse=True)
    sums = np.zeros((len(uniq), 3))
    np.add.at(sums, inverse, flat)
    return sums / np.bincount(inverse)[:, None]


def unique_edges(faces) -> tuple[np.ndarray, np.ndarray]:
    """Undirected edges of an indexed face list with their face counts."""
    f = np.asarray(faces, dtype=np.int64)
    edges = np.sort(np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    uniq, counts = np.unique(edges, axis=0, return_counts=True)
    return uniq, counts


def edge_face_counts(faces) -> np.ndarray:
    """Number of faces sharing each undirected edge of an indexed face list."""
    return unique_edges(faces)[1]


def grid_height(a_lo: float, a_hi: float, width_px: int) -> int:
    """Row count of the raster grid (pixels are square at the ink radius)."""
    return max(2, int(width_px * (a_hi - a_lo) / (2.0 * np.pi * TOP_RADIUS)))


def cell_center_a(iv, a_lo: float, a_hi: float, height: int) -> np.ndarray:
    """Axial coordinate of each grid row's cell centre (row 0 is at ``a_hi``)."""
    return a_hi - (np.asarray(iv) + 0.5) / (height - 1) * (a_hi - a_lo)


def cell_center_theta(iu, width_px: int) -> np.ndarray:
    """Theta of each grid column's cell centre, in (-pi, pi]."""
    return (np.asarray(iu) + 0.5) / width_px * 2.0 * np.pi - np.pi


def outer_ink_mask(
    tri, r_lo: float, a_lo: float, a_hi: float, width_px: int, mid: float = MID_RADIUS
) -> np.ndarray:
    """Rasterise the outer surface; cells holding raised relief are True.

    Only triangles whose three corner radii all exceed ``r_lo`` are used.  The
    grid has ``height = grid_height(...)`` rows running from ``a_hi`` (row 0)
    down to ``a_lo``, and ``width_px`` columns covering theta = 0..2*pi with
    column = (theta + pi) / (2*pi) * width_px.  A cell is True when the largest
    radius sampled inside it is above ``mid`` (halfway barrel -> ink radius).
    """
    tri = np.asarray(tri, dtype=np.float64)
    x, y, z = tri[:, :, 0], tri[:, :, 1], tri[:, :, 2]
    r = np.hypot(x, y)
    theta = np.arctan2(y, x)
    keep = (r > r_lo).all(axis=1)
    tr = r[keep]
    tz = z[keep]
    tu = ((theta[keep] + np.pi) / (2.0 * np.pi) * width_px) % width_px
    height = grid_height(a_lo, a_hi, width_px)
    span = a_hi - a_lo
    tv = (a_hi - tz) / span * (height - 1)

    gmax = np.zeros((height, width_px))
    ul, vl, rl = tu.tolist(), tv.tolist(), tr.tolist()
    half = width_px / 2.0
    for k in range(len(ul)):
        u0, u1, u2 = ul[k]
        v0, v1, v2 = vl[k]
        r0, r1, r2 = rl[k]
        # wrap-aware column deltas (triangles may straddle the theta seam)
        d1 = (u1 - u0 + half) % width_px - half
        d2 = (u2 - u0 + half) % width_px - half
        e1 = v1 - v0
        e2 = v2 - v0
        den = d1 * e2 - d2 * e1
        if abs(den) < 1e-12:
            continue
        iu_lo = int(np.floor(u0 + min(0.0, d1, d2)))
        iu_hi = int(np.floor(u0 + max(0.0, d1, d2)))
        iv_lo = max(0, int(np.floor(min(v0, v1, v2))))
        iv_hi = min(height - 1, int(np.floor(max(v0, v1, v2))))
        for iv in range(iv_lo, iv_hi + 1):
            py = iv + 0.5 - v0
            row_max = gmax[iv]
            for iu in range(iu_lo, iu_hi + 1):
                px = iu + 0.5 - u0
                w1 = (px * e2 - d2 * py) / den
                if w1 < -1e-9:
                    continue
                w2 = (d1 * py - px * e1) / den
                if w2 < -1e-9 or w1 + w2 > 1.000000001:
                    continue
                rr = r0 + w1 * (r1 - r0) + w2 * (r2 - r0)
                col = iu % width_px
                if rr > row_max[col]:
                    row_max[col] = rr
    return gmax > mid
