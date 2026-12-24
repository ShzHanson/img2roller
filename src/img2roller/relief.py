"""Raster relief meshing: turn a binary surface mask into wrapped triangles.

The input is the surface canvas produced by the imaging stage: a binary mask
(H x W, 255 = raised ink) that wraps around the roller exactly once.  A pixel
at row ``y``, column ``x`` occupies the sheet rectangle

    s in [x * mm_per_px, (x + 1) * mm_per_px)
    a in [(H/2 - y - 1) * mm_per_px, (H/2 - y) * mm_per_px)

(see :mod:`img2roller.contracts` for the sheet coordinates).  Every ink pixel
becomes a small four-sided box: a cap at ``R_top = body.top_radius``, a cap
at ``R_bot = body.radius - relief.sink``, and walls wherever ink borders
background.  The ``s`` direction is periodic (column 0 follows column W-1);
a run of ink crossing the seam is emitted exactly once, with sheet
coordinates beyond ``W * mm_per_px`` -- never clamped to the period.

The result matches the ``JobSpec.relief_mesh`` contract: a float32 array of
shape (N, 3, 3) holding already-wrapped triangles on the cylinder (axis +Z),
with consistently oriented, closed shells.
"""
from __future__ import annotations

import numpy as np

from .contracts import BodySpec, ReliefSpec

__all__ = ["bridge_diagonals", "raster_relief_mesh"]


def bridge_diagonals(mask: np.ndarray) -> np.ndarray:
    """Merge diagonally-touching ink until it is 4-connected.

    Wherever a 2x2 block forms one of the two diagonal pinch patterns

        ink .        . ink
        . ink   or   ink .

    the missing corner pixel is added, so the two ink pixels become
    4-connected instead of touching only at a corner ("pinch point").
    Columns wrap around (column W-1 touches column 0); beyond the top or
    bottom row there is background.  Passes are repeated until no pinch
    pattern is left.

    Returns a uint8 array with values 0/255, same shape as ``mask``.
    """
    m = np.asarray(mask) > 0
    if m.ndim != 2:
        raise ValueError("mask must be 2-D")
    while True:
        right = np.roll(m, -1, axis=1)  # ink at (y, x+1 mod W)
        down = np.roll(m, -1, axis=0)  # ink at (y+1, x)
        down[-1, :] = False  # beyond the last row: background
        rd = np.roll(down, -1, axis=1)  # ink at (y+1, x+1 mod W)
        # [ink . / . ink] at (y, x):  add the top-right pixel (y, x+1)
        add = np.roll(m & rd & ~right & ~down, 1, axis=1)
        # [. ink / ink .] at (y, x):  add the top-left pixel (y, x)
        add |= right & down & ~m & ~rd
        if not add.any():
            break
        m |= add
    return m.astype(np.uint8) * 255


def _row_runs(b: np.ndarray):
    """Maximal horizontal runs of every row of a periodic boolean image.

    Runs are detected on the twice-repeated image ``[b | b]`` (zero padded on
    both sides), so a run crossing the seam (column W-1 -> column 0) shows up
    as one contiguous run ending past column W.  Of the linear runs only the
    canonical instances are kept: those starting inside the first period and
    not a left-boundary fragment of a seam-crossing run, i.e. a run starting
    at column 0 is dropped when it does not reach column W while column W-1
    is ink (its continuation lives in the seam-crossing instance).  A full row
    is one run of length 2W and is meshed as ``[0, W)``.

    Returns ``(ys, x0, n)``: run row, first column, length (``x0 < W``,
    ``n <= W``).
    """
    b = np.asarray(b, dtype=bool)
    h, w = b.shape
    empty = np.empty(0, dtype=np.int64)
    if w == 0 or not b.any():
        return empty, empty, empty
    b2 = np.concatenate([b, b], axis=1)
    padded = np.zeros((h, 2 * w + 2), dtype=np.int8)
    padded[:, 1:-1] = b2
    diff = np.diff(padded, axis=1)  # +1 at run starts, -1 just past run ends
    ys, xs = np.nonzero(diff == 1)
    xe = np.nonzero(diff == -1)[1]  # first column past the run; same order as starts
    keep = (xs < w) & ~((xs == 0) & (xe < w) & b[:, w - 1][ys])
    ys, xs, xe = ys[keep], xs[keep], xe[keep]
    n = np.minimum(xe - xs, w)
    return ys, xs, n


def _cut_field(m: np.ndarray, max_len: int) -> np.ndarray:
    """Column positions where runs must be split so faces stay edge-aligned.

    Caps of one row mate either a side wall of the same row or the cap of the
    row above/below, so a split that only one of the mating faces honours
    would leave a T-junction (an edge used by a single face).  A cut at
    doubled-column ``q`` (the edge between columns ``q-1`` and ``q`` of
    ``[m | m]``) is therefore placed wherever

    * ``q`` is on the global ``max_len`` grid (bounds every block length),
    * ``q`` is a run boundary of row ``y`` itself, or of row ``y-1``/``y+1``
      (their side walls end there), mapped onto both periodic images,
    * and the position is propagated vertically through spans where both
      adjacent columns are ink in both rows -- the transitive closure of the
      two rules above along cap-to-cap mates.

    Returns a boolean array of shape ``(H, 2W+1)``; ``cuts[y, q]`` is True for
    cut positions strictly inside runs (``1 <= q <= 2W-1``).
    """
    h, w = m.shape
    qp = 2 * w + 1  # doubled columns 0..2W
    m2 = np.concatenate([m, m], axis=1)
    both = np.zeros((h, qp), dtype=bool)  # columns q-1 and q both ink
    both[:, 1:2 * w] = m2[:, :-1] & m2[:, 1:]
    src = np.zeros((h, qp), dtype=bool)
    src[:, np.arange(max_len, 2 * w, max_len)] = True  # global grid
    ys, x0, n = _row_runs(m)
    src[ys, x0] = True  # own run boundaries
    src[ys, x0 + n] = True
    for shift in (-1, 1):  # side walls of the neighbouring rows end there
        ok = (ys + shift >= 0) & (ys + shift < h)
        rows = np.concatenate([ys[ok] + shift, ys[ok] + shift])
        bnds = np.concatenate([x0[ok], (x0 + n)[ok]])
        phys = bnds % w
        src[rows, phys] = True
        src[rows, phys + w] = True
    # OR-propagate the sources along vertical spans of `both`, per column q
    labels = np.cumsum(~both, axis=0)
    key = labels * qp + np.arange(qp)
    hit = np.zeros(int(key.max()) + 1, dtype=bool)
    hit[key[src]] = True
    cuts = np.zeros((h, qp), dtype=bool)
    cuts[both] = hit[key[both]]
    return cuts


def _blocks(ys: np.ndarray, x0: np.ndarray, n: np.ndarray, cuts: np.ndarray):
    """Split every run ``[x0, x0+n)`` at its cut positions.

    Returns ``(ys, xa, xb)``: one block per element, cut at every position the
    cut field marks inside the run (so ``xb - xa <= max_len`` holds because
    the global grid is part of the cut field).
    """
    prefix = np.cumsum(cuts, axis=1)
    per_run = prefix[ys, x0 + n - 1] - prefix[ys, x0]
    qys, qs = np.nonzero(cuts)
    key = qys * cuts.shape[1] + qs
    starts_key = ys * cuts.shape[1] + x0
    idx = np.searchsorted(starts_key, key, side="right") - 1
    valid = (idx >= 0) & (ys[idx] == qys) & (qs > x0[idx]) & (qs < x0[idx] + n[idx])
    run_ids, cut_q = idx[valid], qs[valid]
    order = np.lexsort((cut_q, run_ids))
    run_ids, cut_q = run_ids[order], cut_q[order]
    counts = np.bincount(run_ids, minlength=ys.size)
    offsets = np.zeros(ys.size + 1, dtype=np.int64)
    offsets[1:] = np.cumsum(counts)
    blocks = counts + 1
    run_of_block = np.repeat(np.arange(ys.size), blocks)
    j = np.arange(int(blocks.sum())) - np.repeat(np.cumsum(blocks) - blocks, blocks)
    lo = offsets[run_of_block]
    cnt = counts[run_of_block]
    safe = cut_q if cut_q.size else np.zeros(1, dtype=np.int64)
    hi = safe.size - 1  # masked-out branches must still index legally
    xa = np.where(j == 0, x0[run_of_block], safe[np.clip(lo + j - 1, 0, hi)])
    xb = np.where(j == cnt, x0[run_of_block] + n[run_of_block],
                  safe[np.clip(lo + j, 0, hi)])
    return ys[run_of_block], xa, xb


def _quad(c0, c1, c2, c3) -> np.ndarray:
    """Assemble a (M, 4, 3) quad array from four (s, a, r) column stacks."""
    q = np.empty((np.asarray(c0[0]).shape[0], 4, 3), dtype=np.float64)
    for i, (s, a, r) in enumerate((c0, c1, c2, c3)):
        q[:, i, 0] = s
        q[:, i, 1] = a
        q[:, i, 2] = r
    return q


def _wrap(tris: np.ndarray, r_top: float) -> np.ndarray:
    """Map (s, a, r) sheet triangles onto the cylinder (axis +Z)."""
    s, a, r = tris[..., 0], tris[..., 1], tris[..., 2]
    theta = s / r_top
    out = np.empty_like(tris)
    out[..., 0] = r * np.cos(theta)
    out[..., 1] = r * np.sin(theta)
    out[..., 2] = a
    return out


def _window_mask(h: int, w: int, ys: np.ndarray, x0: np.ndarray, n: np.ndarray):
    """Boolean (H, 2W) mask of the doubled columns covered by canonical runs."""
    win = np.zeros((h, 2 * w), dtype=bool)
    total = int(n.sum())
    rows = np.repeat(ys, n)
    cols = np.repeat(x0, n) + np.arange(total) - np.repeat(np.cumsum(n) - n, n)
    win[rows, cols] = True
    return win


def _all_runs(b2: np.ndarray):
    """Maximal runs of every row of a (H, 2W) array, keeping every instance.

    Used for side masks pre-restricted to the canonical windows of their ink
    runs, where no instance can be a seam fragment.
    """
    h, ww = b2.shape
    empty = np.empty(0, dtype=np.int64)
    if not b2.any():
        return empty, empty, empty
    padded = np.zeros((h, ww + 2), dtype=np.int8)
    padded[:, 1:-1] = b2
    diff = np.diff(padded, axis=1)
    ys, xs = np.nonzero(diff == 1)
    xe = np.nonzero(diff == -1)[1]
    return ys, xs, xe - xs


def raster_relief_mesh(
    canvas: np.ndarray,
    mm_per_px: float,
    body: BodySpec,
    relief: ReliefSpec,
    *,
    bridge: bool = True,
) -> np.ndarray:
    """Extrude a binary surface canvas into wrapped relief triangles.

    Every ink pixel becomes a closed four-sided box between the ink radius
    ``R_top = body.top_radius`` and the floor ``R_bot = body.radius -
    relief.sink``.  Horizontal runs are split at the aligned cut positions of
    :func:`_cut_field` (which includes the global grid of
    ``max(1, int(relief.max_edge // mm_per_px))`` pixels, so no triangle edge
    exceeds ``relief.max_edge``); caps, side walls and the neighbouring rows'
    geometry all split at the same positions, which keeps the result an
    edge-manifold.  Returns a float32 array of shape (N, 3, 3) as consumed by
    ``JobSpec.relief_mesh``; an all-background canvas yields shape (0, 3, 3).
    """
    canvas = np.asarray(canvas)
    h, w = canvas.shape
    p = float(mm_per_px)
    r_top = float(body.top_radius)
    r_bot = float(body.radius - relief.sink)
    m = bridge_diagonals(canvas) > 0 if bridge else canvas > 0
    max_len = max(1, int(relief.max_edge // mm_per_px))
    if not m.any():
        return np.zeros((0, 3, 3), dtype=np.float32)

    cuts = _cut_field(m, max_len)
    quads = []

    # caps over every block of every ink run
    ys, x0, n = _row_runs(m)
    win = _window_mask(h, w, ys, x0, n)
    by, xa, xb = _blocks(ys, x0, n, cuts)
    a_hi = (h / 2.0 - by) * p  # axial top of the row's cells
    a_lo = (h / 2.0 - by - 1.0) * p  # same expression as the row below's a_hi
    s0, s1 = xa * p, xb * p
    quads.append(_quad((s0, a_lo, r_top), (s1, a_lo, r_top),
                       (s1, a_hi, r_top), (s0, a_hi, r_top)))  # top, outward
    quads.append(_quad((s0, a_hi, r_bot), (s1, a_hi, r_bot),
                       (s1, a_lo, r_bot), (s0, a_lo, r_bot)))  # bottom, inward

    # end walls: one per ink run, at both run ends
    ra_hi = (h / 2.0 - ys) * p
    ra_lo = (h / 2.0 - ys - 1.0) * p
    rs0 = x0 * p
    rs1 = (x0 + n) * p
    quads.append(_quad((rs0, ra_lo, r_bot), (rs0, ra_lo, r_top),
                       (rs0, ra_hi, r_top), (rs0, ra_hi, r_bot)))  # start, -s
    quads.append(_quad((rs1, ra_hi, r_bot), (rs1, ra_hi, r_top),
                       (rs1, ra_lo, r_top), (rs1, ra_lo, r_bot)))  # end, +s

    # side walls: one per block of every vertical ink/background border run,
    # extracted inside the canonical windows of their ink runs so the s
    # coordinates match the caps they mate with
    above = np.roll(m, 1, axis=0)
    above[0, :] = False
    below = np.roll(m, -1, axis=0)
    below[-1, :] = False
    for border, at_top_edge in ((m & ~above, True), (m & ~below, False)):
        side2 = np.concatenate([border, border], axis=1) & win
        sy, sx0, sn = _all_runs(side2)
        cy, cx0, cx1 = _blocks(sy, sx0, sn, cuts)
        edge_a = (h / 2.0 - cy) * p if at_top_edge else (h / 2.0 - cy - 1.0) * p
        cs0, cs1 = cx0 * p, cx1 * p
        if at_top_edge:  # +a wall
            quads.append(_quad((cs0, edge_a, r_bot), (cs0, edge_a, r_top),
                               (cs1, edge_a, r_top), (cs1, edge_a, r_bot)))
        else:  # -a wall
            quads.append(_quad((cs1, edge_a, r_bot), (cs1, edge_a, r_top),
                               (cs0, edge_a, r_top), (cs0, edge_a, r_bot)))

    tris = []
    for q in quads:
        if len(q) == 0:
            continue
        tri = np.concatenate([q[:, 0:3], q[:, [0, 2, 3]]], axis=0)
        tris.append(_wrap(tri, r_top).astype(np.float32))
    return np.concatenate(tris, axis=0)
