"""Acceptance check for a generated roller STL (run with the project venv: numpy + cv2).

Usage:
  python -I verify_roller.py <roller.stl> <out_dir> --radius R --relief H --band A0 A1
                              [--axis z|y] [--center C] [--expect surface_mask.png] [--width 2400]

--center C is the axial position of the band centre in STL coordinates: the default
39 = mid-length of the upright default roller (z runs 0..78).  The band A0 A1 is
measured from it.
Writes to <out_dir>: surface.png (pattern as it sits on the roller, columns = theta),
print.png (its mirror image = what lands on paper), diff.png when --expect is given,
and prints mesh statistics + IoU against the expected surface canvas.
"""
import argparse
import pathlib
import struct
import sys
import time
import zlib

import cv2
import numpy as np

sys.stdout.reconfigure(encoding="utf-8")


def _chunk(tag: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)


def write_png(path, arr: np.ndarray) -> None:
    arr = np.ascontiguousarray(arr.astype(np.uint8))
    if arr.ndim == 2:
        arr = arr[:, :, None]
    h, w, c = arr.shape
    raw = b"".join(b"\x00" + arr[y].tobytes() for y in range(h))
    png = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2 if c == 3 else 0, 0, 0, 0))
           + _chunk(b"IDAT", zlib.compress(raw, 6)) + _chunk(b"IEND", b""))
    pathlib.Path(path).write_bytes(png)


def read_stl(path: str) -> np.ndarray:
    data = pathlib.Path(path).read_bytes()
    n = struct.unpack_from("<I", data, 80)[0]
    if len(data) != 84 + 50 * n:
        raise ValueError("not a binary STL")
    dtype = np.dtype([("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")])
    return np.frombuffer(data, dtype=dtype, count=n, offset=84)["v"].astype(np.float64)


def mesh_stats(tri: np.ndarray) -> None:
    q = np.round(tri.reshape(-1, 3) / 1e-4).astype(np.int64)
    _, inv = np.unique(q, axis=0, return_inverse=True)
    faces = inv.reshape(-1, 3)
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])
    edges.sort(axis=1)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    hist = {int(c): int((counts == c).sum()) for c in np.unique(counts)}
    pts = tri.reshape(-1, 3)
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    vol = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() / 6.0
    print(f"triangles {len(tri)}, welded verts {len(np.unique(q, axis=0))}, signed volume {vol:.1f} mm^3")
    print(f"bbox min {np.round(lo, 3)} max {np.round(hi, 3)} size {np.round(hi - lo, 3)}")
    print(f"edge->faces histogram {hist}  (only 2 = every shell is closed)")


def unwrap(tri: np.ndarray, axis: int, center: float, a0: float, a1: float, r_lo: float, width: int):
    others = [i for i in range(3) if i != axis]
    r = np.hypot(tri[:, :, others[0]], tri[:, :, others[1]])
    theta = np.arctan2(tri[:, :, others[1]], tri[:, :, others[0]])
    a = tri[:, :, axis] - center
    keep = (r > r_lo).all(axis=1) & (a >= a0 - 1e-3).all(axis=1) & (a <= a1 + 1e-3).all(axis=1)
    r, theta, a = r[keep], theta[keep], a[keep]
    height = int(width * (a1 - a0) / (2 * np.pi * r_lo * 1.02))
    u = (theta / (2 * np.pi) * width) % width  # column 0 = theta 0 = canvas column 0
    v = (a1 - a) / (a1 - a0) * (height - 1)
    gmax = np.zeros((height, width))
    gmin = np.full((height, width), np.inf)
    ul, vl, rl = u.tolist(), v.tolist(), r.tolist()
    half = width / 2
    touched = np.zeros((height, width), dtype=bool)
    for k in range(len(ul)):
        u0, u1, u2 = ul[k]
        v0, v1, v2 = vl[k]
        r0, r1, r2 = rl[k]
        d1 = (u1 - u0 + half) % width - half
        d2 = (u2 - u0 + half) % width - half
        e1, e2 = v1 - v0, v2 - v0
        den = d1 * e2 - d2 * e1
        if abs(den) < 1e-12:
            continue
        iu_lo, iu_hi = int(np.floor(u0 + min(0.0, d1, d2))), int(np.floor(u0 + max(0.0, d1, d2)))
        iv_lo, iv_hi = max(0, int(np.floor(min(v0, v1, v2)))), min(height - 1, int(np.floor(max(v0, v1, v2))))
        for iv in range(iv_lo, iv_hi + 1):
            py = iv + 0.5 - v0
            row_max, row_min, row_t = gmax[iv], gmin[iv], touched[iv]
            for iu in range(iu_lo, iu_hi + 1):
                px = iu + 0.5 - u0
                b1 = (px * e2 - d2 * py) / den
                if b1 < -1e-9:
                    continue
                b2 = (d1 * py - px * e1) / den
                if b2 < -1e-9 or b1 + b2 > 1.000000001:
                    continue
                rr = r0 + b1 * (r1 - r0) + b2 * (r2 - r0)
                col = iu % width
                if rr > row_max[col]:
                    row_max[col] = rr
                if rr < row_min[col]:
                    row_min[col] = rr
                row_t[col] = True
    return gmax, gmin, touched, height


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("stl")
    ap.add_argument("out")
    ap.add_argument("--radius", type=float, default=24.485)
    ap.add_argument("--relief", type=float, default=0.42)
    ap.add_argument("--band", type=float, nargs=2, default=[-31.0, 31.0])
    ap.add_argument("--axis", default="z")
    # mid-length of the upright default roller, not the z=0 end face
    ap.add_argument("--center", type=float, default=39.0)
    ap.add_argument("--expect")
    ap.add_argument("--width", type=int, default=2400)
    args = ap.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    tri = read_stl(args.stl)
    mesh_stats(tri)
    axis = "xyz".index(args.axis)
    r_base, r_top = args.radius, args.radius + args.relief
    t0 = time.time()
    gmax, gmin, touched, height = unwrap(tri, axis, args.center, args.band[0], args.band[1], r_base - 0.05, args.width)
    mid = (r_base + r_top) / 2
    mask = (gmax > mid) & touched
    print(f"unwrap {args.width}x{height} in {time.time() - t0:.1f}s; touched {touched.mean() * 100:.1f}% of cells; "
          f"raised coverage {mask.sum() / max(1, touched.sum()) * 100:.1f}%")
    write_png(out / "surface.png", mask.astype(np.uint8) * 255)
    write_png(out / "print.png", mask[:, ::-1].astype(np.uint8) * 255)
    write_png(out / "height.png", np.clip((gmax - r_base) / args.relief * 255, 0, 255).astype(np.uint8))

    if args.expect:
        exp = cv2.imread(args.expect, cv2.IMREAD_GRAYSCALE)
        exp_r = cv2.resize(exp, (args.width, height), interpolation=cv2.INTER_LINEAR) >= 128
        valid = touched
        inter = (exp_r & mask & valid).sum()
        union = ((exp_r | mask) & valid).sum()
        iou = inter / max(1, union)
        print(f"IoU vs expected surface canvas: {iou:.4f}  (missing {(exp_r & ~mask & valid).sum()} cells, "
              f"extra {(~exp_r & mask & valid).sum()} cells, compared {valid.sum()} cells)")
        diff = np.full((height, args.width, 3), 255, np.uint8)
        diff[exp_r & mask] = (90, 90, 90)
        diff[exp_r & ~mask] = (0, 0, 255)      # red: expected ink, not on the roller
        diff[~exp_r & mask] = (255, 0, 0)      # blue: on the roller, not expected
        diff[~touched] = (255, 255, 200)       # pale: no triangle covers this cell
        write_png(out / "diff.png", diff)
        # also the mirrored expectation, to catch a wrong-handed roller
        exp_m = exp_r[:, ::-1]
        inter_m = (exp_m & mask & valid).sum()
        union_m = ((exp_m | mask) & valid).sum()
        print(f"IoU vs MIRRORED canvas (should be clearly lower): {inter_m / max(1, union_m):.4f}")


if __name__ == "__main__":
    main()
