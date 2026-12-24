"""Detailed measurement of the reference roller (axis = Y).

Usage: python -I inspect_roller.py <roller.stl> <out_dir>
"""
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from inspect_stl import read_stl, write_png  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")


def main() -> None:
    stl, out = sys.argv[1], pathlib.Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    _, tri = read_stl(stl)
    pts = tri.reshape(-1, 3)  # x, y(axial), z

    # --- axis fit from the bore surface (algebraic circle fit in the XZ plane)
    c = np.array([80.77, -29.72])
    for _ in range(5):
        r = np.hypot(pts[:, 0] - c[0], pts[:, 2] - c[1])
        bore = pts[(r < c[0] * 0 + 6.0) & (r > 4.5)]
        x, z = bore[:, 0], bore[:, 2]
        A = np.column_stack([2 * x, 2 * z, np.ones(len(x))])
        b = x * x + z * z
        sol, *_ = np.linalg.lstsq(A, b, rcond=None)
        c = sol[:2]
        rb = np.sqrt(sol[2] + c @ c)
    print(f"axis center (x,z) = {c.round(5)}; bore fit radius = {rb:.4f} (n={len(bore)})")

    y = pts[:, 1]
    r = np.hypot(pts[:, 0] - c[0], pts[:, 2] - c[1])
    # outward normal radial component tells outer surface from inner
    nrm = np.repeat(np.zeros(3)[None, :], 0, axis=0)

    print("\n--- fine radius histogram, r >= 4 (0.05 mm bins), by triangle corners ---")
    hist, edges = np.histogram(r[r >= 4], bins=int((r.max() - 4) / 0.05))
    for hcount, e0 in zip(hist, edges[:-1]):
        if hcount > 2000:
            print(f"  r~{e0:7.3f}: {hcount:8d} {'#' * int(60 * hcount / hist.max())}")

    # --- cluster outer radius into levels
    outer = r[r > 20]
    levels = np.sort(np.unique(np.round(outer, 2)))
    print(f"\nouter radius: min {outer.min():.4f} max {outer.max():.4f}; distinct(0.01mm) {len(levels)}")
    for q in (0.0, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 1.0):
        print(f"  q{q:<5} r = {np.quantile(outer, q):.4f}")

    # --- axial profile: for each 0.25 mm slice, the radii present
    print("\n--- axial profile (y from min to max), 0.5 mm bins ---")
    y0, y1 = y.min(), y.max()
    bins = np.arange(y0, y1 + 0.5, 0.5)
    idx = np.digitize(y, bins) - 1
    for b in range(len(bins) - 1):
        sel = idx == b
        if not sel.any():
            print(f"  y[{bins[b]:8.2f},{bins[b + 1]:8.2f}) : (empty)")
            continue
        rr = r[sel]
        lv = np.unique(np.round(rr[(rr > 4) & (rr < 27)], 1))
        print(f"  y[{bins[b]:8.2f},{bins[b + 1]:8.2f}) : n={sel.sum():7d} rmax={rr.max():7.3f} "
              f"rmin={rr.min():7.3f} levels={lv[:12]}")

    # --- unwrap of the pattern band only (between the end decorations)
    W = 2400
    y0, y1 = -68.6, -6.4
    L = y1 - y0
    r_top = 24.907
    H = int(W * L / (2 * np.pi * r_top))
    theta = np.arctan2(pts[:, 2] - c[1], pts[:, 0] - c[0])
    u = ((theta + np.pi) / (2 * np.pi) * W).astype(np.int64) % W
    v = np.clip(((y1 - y) / L * (H - 1)).astype(np.int64), 0, H - 1)
    sel = (r > 24.3) & (y > y0) & (y < y1)
    grid = np.zeros((H, W))
    np.maximum.at(grid, (v[sel], u[sel]), r[sel])
    # fill holes with neighbourhood max
    hole = grid <= 0
    while hole.any():
        p = np.pad(grid, 1)
        neigh = np.maximum.reduce([p[1 + dy:1 + dy + H, 1 + dx:1 + dx + W]
                                   for dy in (-1, 0, 1) for dx in (-1, 0, 1)])
        new = hole & (neigh > 0)
        if not new.any():
            break
        grid[new] = neigh[new]
        hole = grid <= 0
    lo, hi = 24.478, r_top
    norm = ((grid - lo) / (hi - lo) * 255).astype(np.uint8)
    write_png(out / "outer_height.png", norm)
    write_png(out / "outer_height_mirrored.png", norm[:, ::-1])
    print(f"\nunwrap {W}x{H}, pixel {2 * np.pi * r_top / W:.4f} mm; height range shown {lo:.3f}..{hi:.3f}")
    # relief mask = above mid between base and top
    mid = (lo + hi) / 2
    mask = (grid > mid).astype(np.uint8) * 255
    write_png(out / "outer_mask.png", mask)
    write_png(out / "outer_mask_mirrored.png", mask[:, ::-1])
    cols = np.where(mask.max(axis=0) > 0)[0]
    rows = np.where(mask.max(axis=1) > 0)[0]
    circ = 2 * np.pi * r_top
    print(f"relief ink coverage {mask.mean() / 255 * 100:.1f}%")
    print(f"relief angular extent: u {cols.min()}..{cols.max()} of {W} "
          f"-> {np.ptp(cols) / W * 360:.1f} deg; axial rows {rows.min()}..{rows.max()} of {H} "
          f"-> {np.ptp(rows) / H * L:.1f} mm of {L:.1f} mm")
    print(f"circumference at top radius {circ:.2f} mm")

    # --- exact lathe profile of the end regions: unique (y, r) for outer vertices
    print("\n--- lathe profile points (y, r), end regions ---")
    end_sel = (r > 20) & ((y < -67) | (y > -8))
    yr = np.round(np.column_stack([y[end_sel], r[end_sel]]), 2)
    uy, cnt = np.unique(yr, axis=0, return_counts=True)
    order = np.lexsort((uy[:, 1], uy[:, 0]))
    for (yy, rr), n in zip(uy[order], cnt[order]):
        if n >= 12:
            print(f"  y={yy:8.2f} r={rr:6.2f} x{n}")


if __name__ == "__main__":
    main()
