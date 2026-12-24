"""Exact triangle rasterisation of the roller's outer surface into an unwrapped height map.

Usage: python -I unwrap_exact.py <roller.stl> <out_dir> [W]

Writes height (gray), mask (raised = white) and wall maps for the pattern band,
plus a CSV-free numeric summary of the radius levels.
"""
import pathlib
import sys
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from inspect_stl import read_stl, write_png  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")

CX, CZ = 80.75456, -30.04209  # axis (x, z), fitted from the bore
Y0, Y1 = -68.6, -6.4          # pattern band along the axis (y)
R_LO, R_HI = 24.478, 24.907


def main() -> None:
    stl, out = sys.argv[1], pathlib.Path(sys.argv[2])
    W = int(sys.argv[3]) if len(sys.argv) > 3 else 2400
    out.mkdir(parents=True, exist_ok=True)
    _, tri = read_stl(stl)

    x = tri[:, :, 0] - CX
    z = tri[:, :, 2] - CZ
    y = tri[:, :, 1]
    r = np.hypot(x, z)
    theta = np.arctan2(z, x)
    keep = (r > 24.0).all(axis=1) & (y > Y0).all(axis=1) & (y < Y1).all(axis=1)
    tri_r = r[keep]
    tri_u = ((theta[keep] + np.pi) / (2 * np.pi) * W) % W
    L = Y1 - Y0
    H = int(W * L / (2 * np.pi * R_HI))
    tri_v = (Y1 - y[keep]) / L * (H - 1)
    print(f"band triangles: {keep.sum()} of {len(tri)}; grid {W}x{H}")

    gmax = np.zeros((H, W))
    gmin = np.full((H, W), np.inf)
    ul, vl, rl = tri_u.tolist(), tri_v.tolist(), tri_r.tolist()
    half = W / 2
    t0 = time.time()
    for k in range(len(ul)):
        u0, u1, u2 = ul[k]
        v0, v1, v2 = vl[k]
        r0, r1, r2 = rl[k]
        d1 = (u1 - u0 + half) % W - half
        d2 = (u2 - u0 + half) % W - half
        e1 = v1 - v0
        e2 = v2 - v0
        den = d1 * e2 - d2 * e1
        if abs(den) < 1e-12:
            continue
        iu_lo = int(np.floor(u0 + min(0.0, d1, d2)))
        iu_hi = int(np.floor(u0 + max(0.0, d1, d2)))
        iv_lo = max(0, int(np.floor(min(v0, v1, v2))))
        iv_hi = min(H - 1, int(np.floor(max(v0, v1, v2))))
        for iv in range(iv_lo, iv_hi + 1):
            py = iv + 0.5 - v0
            row_max = gmax[iv]
            row_min = gmin[iv]
            for iu in range(iu_lo, iu_hi + 1):
                px = iu + 0.5 - u0
                a = (px * e2 - d2 * py) / den
                if a < -1e-9:
                    continue
                b = (d1 * py - px * e1) / den
                if b < -1e-9 or a + b > 1.000000001:
                    continue
                rr = r0 + a * (r1 - r0) + b * (r2 - r0)
                col = iu % W
                if rr > row_max[col]:
                    row_max[col] = rr
                if rr < row_min[col]:
                    row_min[col] = rr
    print(f"rasterised in {time.time() - t0:.1f}s; empty cells: {(gmax <= 0).sum()}")

    mid = (R_LO + R_HI) / 2
    norm = np.clip((gmax - R_LO) / (R_HI - R_LO) * 255, 0, 255).astype(np.uint8)
    write_png(out / "exact_height.png", norm)
    write_png(out / "exact_height_mirrored.png", norm[:, ::-1])
    mask = (gmax > mid).astype(np.uint8) * 255
    write_png(out / "exact_mask.png", mask)
    write_png(out / "exact_mask_mirrored.png", mask[:, ::-1])
    wall = ((gmax - gmin) > 0.05).astype(np.uint8) * 255
    write_png(out / "exact_walls.png", wall)
    print(f"raised coverage: {mask.mean() / 255 * 100:.2f}%; wall pixels: {wall.mean() / 255 * 100:.2f}%")
    # radius level histogram over cell centres (max) and (min)
    for name, g in (("max", gmax), ("min", gmin[np.isfinite(gmin)])):
        h, e = np.histogram(g, bins=12, range=(R_LO, R_HI))
        print(f"  {name}: " + ", ".join(f"{e0:.3f}:{c}" for c, e0 in zip(h, e[:-1])))
    # typical wall width: count of wall pixels along a horizontal scanline
    print(f"pixel size {2 * np.pi * R_HI / W:.4f} mm")


if __name__ == "__main__":
    main()
