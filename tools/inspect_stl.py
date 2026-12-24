"""Numeric inspection of binary STL parts (run with Blender's bundled Python + numpy).

Usage: python -I inspect_stl.py <out_dir> <stl> [<stl> ...]

For every STL this writes numeric facts to stdout and PNG pictures to
<out_dir>/<stem>/: an unwrapped height map around the long axis (plus its
mirror image), an axial cross-section and simple statistics.
"""
import pathlib
import struct
import sys
import zlib

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")


# ---------------------------------------------------------------- PNG writer
def _chunk(tag: bytes, body: bytes) -> bytes:
    return (
        struct.pack(">I", len(body))
        + tag
        + body
        + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
    )


def write_png(path, arr: np.ndarray) -> None:
    """Write a uint8 array, 2-D (gray) or HxWx3 (RGB), as PNG."""
    arr = np.ascontiguousarray(arr.astype(np.uint8))
    if arr.ndim == 2:
        arr = arr[:, :, None]
    h, w, c = arr.shape
    color_type = 2 if c == 3 else 0
    raw = b"".join(b"\x00" + arr[y].tobytes() for y in range(h))
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(raw, 6))
        + _chunk(b"IEND", b"")
    )
    pathlib.Path(path).write_bytes(png)


# ---------------------------------------------------------------- STL reading
def read_stl(path: str):
    data = pathlib.Path(path).read_bytes()
    n = struct.unpack_from("<I", data, 80)[0]
    if len(data) != 84 + 50 * n:
        raise ValueError(f"{path}: not a binary STL (size {len(data)} for {n} tris)")
    dtype = np.dtype([("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec = np.frombuffer(data, dtype=dtype, count=n, offset=84)
    header = bytes(b if 32 <= b < 127 else 46 for b in data[:80]).decode("ascii")
    return header, rec["v"].astype(np.float64)


def weld(tri: np.ndarray, decimals_mm: float = 1e-4):
    pts = tri.reshape(-1, 3)
    q = np.round(pts / decimals_mm).astype(np.int64)
    _, inv = np.unique(q, axis=0, return_inverse=True)
    return inv.reshape(-1, 3)


def text_hist(values: np.ndarray, bins: int, lo: float, hi: float, width: int = 60) -> None:
    hist, edges = np.histogram(values, bins=bins, range=(lo, hi))
    mx = max(1, hist.max())
    for hcount, e0, e1 in zip(hist, edges[:-1], edges[1:]):
        bar = "#" * int(round(width * hcount / mx))
        print(f"  [{e0:9.3f},{e1:9.3f}) {hcount:8d} {bar}")


def fill_holes(grid: np.ndarray) -> np.ndarray:
    """Fill zero cells of a max-scattered grid with the max of their neighbours."""
    out = grid.copy()
    while True:
        holes = out <= 0
        if not holes.any():
            return out
        padded = np.pad(out, 1, constant_values=0)
        neigh = np.maximum.reduce(
            [padded[1 + dy : 1 + dy + out.shape[0], 1 + dx : 1 + dx + out.shape[1]]
             for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
        )
        new = holes & (neigh > 0)
        if not new.any():
            return out
        out[new] = neigh[new]


def inspect(path: str, out_root: pathlib.Path) -> None:
    stem = pathlib.Path(path).stem
    out = out_root / stem
    out.mkdir(parents=True, exist_ok=True)
    header, tri = read_stl(path)
    n = len(tri)
    print(f"\n===== {pathlib.Path(path).name} =====")
    print(f"header: {header.strip()!r}")
    print(f"triangles: {n}")
    lo, hi = tri.reshape(-1, 3).min(axis=0), tri.reshape(-1, 3).max(axis=0)
    size = hi - lo
    print(f"bbox min: {np.round(lo, 4)}")
    print(f"bbox max: {np.round(hi, 4)}")
    print(f"size    : {np.round(size, 4)}")
    F = weld(tri)
    print(f"welded vertices: {F.max() + 1}")
    E = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    E.sort(axis=1)
    _, counts = np.unique(E, axis=0, return_counts=True)
    print("edges by face-count: " + ", ".join(f"{c}:{(counts == c).sum()}" for c in np.unique(counts)))
    degen = ((F[:, 0] == F[:, 1]) | (F[:, 1] == F[:, 2]) | (F[:, 2] == F[:, 0])).sum()
    vol = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() / 6.0
    print(f"degenerate tris: {degen}; signed volume: {vol:.2f} mm^3")
    # volume centroid (origin independent for a closed mesh)
    tet = np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2]))[:, None] / 6.0
    centroid = ((tet[:, 0])[:, None] * (tri[:, 0] + tri[:, 1] + tri[:, 2]) / 4.0).sum(axis=0) / vol
    print(f"volume centroid: {np.round(centroid, 4)}")

    # Axis = the bbox dimension that is not a near-twin of another one.
    k = int(np.argmax(size))  # try the longest first
    others = [i for i in range(3) if i != k]
    twin = abs(size[others[0]] - size[others[1]]) / max(size) < 0.05
    if not twin:
        k = int(np.argmin(size))
        others = [i for i in range(3) if i != k]
        twin = abs(size[others[0]] - size[others[1]]) / max(size) < 0.05
    i, j = others
    print(f"axis guess: {k} ({'cylinder-like' if twin else 'NOT round'}), radial axes {i},{j}")
    if not twin:
        return
    c = centroid
    pts = tri.reshape(-1, 3)
    r = np.hypot(pts[:, i] - c[i], pts[:, j] - c[j])
    z = pts[:, k]
    print(f"radius: min {r.min():.4f} max {r.max():.4f}; z: min {z.min():.4f} max {z.max():.4f}")
    print("radius histogram:")
    text_hist(r, 40, r.min(), r.max())
    print("axial histogram (z):")
    text_hist(z, 40, z.min(), z.max())
    zu = np.unique(np.round(np.unique(pts[:, k]), 4))
    print(f"unique z levels: {len(zu)}; smallest gaps: {np.round(np.sort(np.diff(zu))[:5], 5)}")

    # Unwrap: scatter max radius per (theta, z) cell, then fill holes.
    length = z.max() - z.min()
    circ = 2 * np.pi * r.max()
    W = 2400
    H = int(max(60, min(2400, round(W * length / circ))))
    theta = np.arctan2(pts[:, j] - c[j], pts[:, i] - c[i])
    u = ((theta + np.pi) / (2 * np.pi) * W).astype(np.int64) % W
    v = np.clip(((z.max() - z) / length * (H - 1)).astype(np.int64), 0, H - 1)
    grid = np.zeros((H, W))
    np.maximum.at(grid, (v, u), r)
    filled = fill_holes(grid)
    lo_r, hi_r = filled.min(), filled.max()
    norm = ((filled - lo_r) / max(hi_r - lo_r, 1e-9) * 255).astype(np.uint8)
    write_png(out / "unwrap_height.png", norm)
    write_png(out / "unwrap_height_mirrored.png", norm[:, ::-1])
    # Binary relief map: clearly above the base.
    base = np.quantile(filled, 0.1)
    top = np.quantile(filled, 0.999)
    mask = (filled > base + 0.5 * (top - base)).astype(np.uint8) * 255
    write_png(out / "unwrap_mask.png", mask)
    write_png(out / "unwrap_mask_mirrored.png", mask[:, ::-1])
    print(f"unwrap grid {W}x{H}; base~{base:.4f} top~{top:.4f}; ink coverage {mask.mean() / 255 * 100:.1f}%")
    print(f"unwrap pixel size: {circ / W:.4f} mm (u) x {length / H:.4f} mm (v)")

    # Axial cross-section through the plane (axis i = centroid i).
    ci = c[i]
    rel = tri[:, :, i] - ci
    crossing = (rel.min(axis=1) < 0) & (rel.max(axis=1) > 0)
    segs = []
    for t, rr in zip(tri[crossing], rel[crossing]):
        for a, b in ((0, 1), (1, 2), (2, 0)):
            if (rr[a] < 0) != (rr[b] < 0):
                t_param = rr[a] / (rr[a] - rr[b])
                segs.append(t[a] + t_param * (t[b] - t[a]))
    if segs:
        S = np.array(segs)  # (m,3) points on the plane, in order of pairs
        img = np.zeros((600, 1000))
        span_j, span_k = size[j], size[k]
        for a in range(0, len(S) - 1, 2):
            p0, p1 = S[a], S[a + 1]
            steps = int(max(2, np.ceil(np.linalg.norm(p1 - p0) / min(span_j, span_k) * 1500)))
            for t_param in np.linspace(0, 1, steps):
                p = p0 + t_param * (p1 - p0)
                px = int((p[j] - lo[j]) / span_j * (img.shape[1] - 1))
                py = int((hi[k] - p[k]) / span_k * (img.shape[0] - 1))
                img[py, px] = 1.0
        # dilate so thin lines are visible
        for _ in range(2):
            p = np.pad(img, 1)
            img = np.maximum.reduce([p[dy:dy + img.shape[0], dx:dx + img.shape[1]]
                                     for dy in (0, 1, 2) for dx in (0, 1, 2)])
        write_png(out / "section.png", (255 - img * 255).astype(np.uint8))
        print(f"cross-section: {len(S) // 2} segments -> section.png")


def main() -> None:
    out_root = pathlib.Path(sys.argv[1])
    for path in sys.argv[2:]:
        inspect(path, out_root)


if __name__ == "__main__":
    main()
