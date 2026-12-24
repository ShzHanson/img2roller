"""Exact ring/bore measurements of the reference roller + planar levels of the small parts.

Usage: python -I measure_parts.py <extracted_dir>
"""
import pathlib
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from inspect_stl import read_stl  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
D = pathlib.Path(sys.argv[1])

# ---------------- roller rings
_, tri = read_stl(str(D / "part_3.stl"))
pts = tri.reshape(-1, 3)
cx, cz = 80.75456, -30.04209
y = pts[:, 1]
r = np.hypot(pts[:, 0] - cx, pts[:, 2] - cz)
print("=== roller: rings (y, r) with multiplicity >= 200, sorted by y ===")
sel = (r > 20.2) | (r < 6.2)
yr = np.round(np.column_stack([y[sel], r[sel]]), 3)
uy, cnt = np.unique(yr, axis=0, return_counts=True)
for (yy, rr), n in zip(uy, cnt):
    if n >= 200:
        print(f"  y={yy:9.3f} r={rr:7.3f} x{n}")
print("roller y extent:", round(y.min(), 4), round(y.max(), 4), " centre", round((y.min() + y.max()) / 2, 4))
# exact outer level values
outer = r[r > 24.3]
print("outer radius values (rounded 0.001):", np.unique(np.round(outer, 3))[:10], "...", np.unique(np.round(outer, 3))[-6:])
band = (r > 24.3) & (y > -68.3) & (y < -6.5)
print("band base/top radii:", np.quantile(r[band], 0.001).round(4), np.quantile(r[band], 0.999).round(4))

# ---------------- small parts: planar levels
for name in ("part_0.stl", "part_1.stl", "part_2.stl"):
    _, t = read_stl(str(D / name))
    p = t.reshape(-1, 3)
    print(f"\n=== {name} ===")
    for ax, label in enumerate("xyz"):
        vals, counts = np.unique(np.round(p[:, ax], 3), return_counts=True)
        big = [(v, c) for v, c in zip(vals, counts) if c >= 40]
        print(f"  {label} planes (coord x vertices): " + ", ".join(f"{v:g}x{c}" for v, c in big))
    # cylindrical holes: fit circles to vertex clusters that are co-circular in a plane
    for ax, label in enumerate("xyz"):
        others = [i for i in range(3) if i != ax]
        for val in np.unique(np.round(p[:, ax], 3)):
            sel = np.abs(p[:, ax] - val) < 1e-4
            q = p[sel][:, others]
            if len(q) < 60:
                continue
            A = np.column_stack([2 * q[:, 0], 2 * q[:, 1], np.ones(len(q))])
            b = q[:, 0] ** 2 + q[:, 1] ** 2
            sol, res, *_ = np.linalg.lstsq(A, b, rcond=None)
            c2 = sol[:2]
            rad = np.sqrt(sol[2] + c2 @ c2)
            resid = np.abs(np.hypot(q[:, 0] - c2[0], q[:, 1] - c2[1]) - rad)
            # a circle fit is meaningful if residuals are tiny AND points span many directions
            ang = np.arctan2(q[:, 1] - c2[1], q[:, 0] - c2[0])
            spread = np.ptp(ang)
            if resid.max() < 0.02 and spread > 2.5:
                print(f"  circle on plane {label}={val:g}: centre "
                      f"{label if False else ''}{others[0]}={c2[0]:.3f} {others[1]}={c2[1]:.3f} r={rad:.3f} (n={len(q)})")
