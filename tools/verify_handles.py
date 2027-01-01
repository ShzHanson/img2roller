"""Acceptance check for the two handle STLs of a finished run (needs only numpy).

Usage:
  python -I tools/verify_handles.py <输出目录>

Reads <输出目录>/debug/job.json for the roller the handles were fitted to and
checks <输出目录>/打印滚筒把1.stl (male half, with tenons) and 打印滚筒把2.stl
(female half, with mortises), both in their print pose (lying on the side, the
minimum corner of the bounding box at the origin):

  1. closed: every welded edge has exactly 2 faces, one connected component,
     signed volume > 0;
  2. the bounding box equals handles.print_bbox (tolerance 0.01 mm);
  3. the pin eye: in the print pose its axis is the line Y = tip_depth,
     Z = WIDTH / 2 (along X); no vertex comes nearer than the eye polygon's
     chords (EYE_RADIUS * cos(EYE_ARC_DEG / 2) = 4.981 mm) and vertices sit
     right on the rim (5.0 +- 0.02 mm);
  4. male: vertices at X ~ 0 (the tenon tips); female: vertices at
     X ~ plate_outer - tenon_depth - 0.5 (the mortise bottoms);
  5. clear of the roller: back in assembly coordinates (print + print_shift)
     nothing enters the roller envelope (radius r_top + RADIAL_CLEARANCE over
     the barrel, L / 2 + AXIAL_CLEARANCE beyond the end faces); the end
     plate's lowest point is dims.tip_y and stays at least 1.4 mm above the
     paper line (r_top + tip_y >= 1.4);
  6. no degenerate triangles: every triangle has an area of at least
     0.001 mm^2 (paper-thin slivers make some slicers reject the file).

Every check prints one Chinese 通过 / 失败 line with the key numbers.  Exit
code 0 when everything passes, 1 when a check fails or a file is missing,
2 for a usage error.
"""
import math
import pathlib
import struct
import sys

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from img2roller import contracts, handles  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")

TOL = 0.01  # mm: STL is float32, so everything is compared at 0.01 mm
MIN_AREA = 1e-3  # mm^2: smallest triangle area accepted (below = degenerate)
_STL_DTYPE = np.dtype([("n", "<f4", (3,)), ("v", "<f4", (3, 3)), ("attr", "<u2")])


def read_stl(path: pathlib.Path) -> np.ndarray:
    """Binary STL -> (n, 3, 3) float64 triangle corners."""
    data = path.read_bytes()
    if len(data) < 84:
        raise ValueError(f"{path}: too small to be a binary STL ({len(data)} bytes)")
    (count,) = struct.unpack_from("<I", data, 80)
    if len(data) != 84 + 50 * count:
        raise ValueError(f"{path}: not a binary STL (header says {count} facets, file has {len(data)} bytes)")
    return np.frombuffer(data, dtype=_STL_DTYPE, count=count, offset=84)["v"].astype(np.float64)


def weld(tri: np.ndarray, tol: float = 1e-4) -> np.ndarray:
    """Merge triangle corners that share a coordinate; returns (n, 3) indices."""
    keys = np.round(tri.reshape(-1, 3) / tol).astype(np.int64)
    _, inverse = np.unique(keys, axis=0, return_inverse=True)
    return inverse.reshape(-1, 3).astype(np.int64)


def welded_points(tri: np.ndarray, tol: float = 1e-4) -> np.ndarray:
    """One coordinate per welded vertex of a triangle soup (same welding as weld())."""
    flat = tri.reshape(-1, 3)
    keys = np.round(flat / tol).astype(np.int64)
    _, first = np.unique(keys, axis=0, return_index=True)
    return flat[first]


def shell_count(faces: np.ndarray) -> int:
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


def signed_volume(tri: np.ndarray) -> float:
    """Signed volume of a closed triangle soup (positive = normals point outwards)."""
    return float(np.einsum("ij,ij->i", tri[:, 0], np.cross(tri[:, 1], tri[:, 2])).sum() / 6.0)


class Report:
    """Collects the verdicts of one check; every check prints one line."""

    def __init__(self) -> None:
        self.ok = True

    def check(self, ok: bool, label: str, detail: str) -> None:
        self.ok &= bool(ok)
        print(f"  [{'通过' if ok else '失败'}] {label}：{detail}")


def check_closed(tri: np.ndarray, rep: Report) -> None:
    faces = weld(tri)
    edges = np.sort(np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]]), axis=1)
    _, counts = np.unique(edges, axis=0, return_counts=True)
    bad = int((counts != 2).sum())
    shells = shell_count(faces)
    vol = signed_volume(tri)
    rep.check(
        bad == 0 and shells == 1 and vol > 0,
        "闭合与体积",
        f"{len(tri)} 个三角形、{len(np.unique(faces))} 个顶点、{len(counts)} 条边"
        f"（非 2 面边 {bad} 条）、连通分量 {shells} 个、有向体积 {vol:.1f} mm³",
    )


def check_no_slivers(tri: np.ndarray, rep: Report) -> None:
    areas = 0.5 * np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    small = int((areas < MIN_AREA).sum())
    rep.check(
        small == 0,
        "无退化三角形",
        f"最小面积 {areas.min():.4f} mm²（≥ {MIN_AREA:g}），面积不足的三角形 {small} 个",
    )


def check_bbox(points: np.ndarray, side: str, dims: handles.Dimensions, rep: Report) -> None:
    lo, hi = handles.print_bbox(side, dims)
    got_lo, got_hi = points.min(axis=0), points.max(axis=0)
    ok = np.allclose(got_lo, lo, atol=TOL) and np.allclose(got_hi, hi, atol=TOL)
    fmt = lambda v: "(" + ", ".join(f"{c:.3f}" for c in v) + ")"  # noqa: E731
    rep.check(
        ok, "打印包围盒",
        f"最小角 {fmt(got_lo)} / 最大角 {fmt(got_hi)}，期望 {fmt(lo)} / {fmt(hi)}",
    )


def check_eye(verts: np.ndarray, dims: handles.Dimensions, rep: Report) -> None:
    # print pose: Y = assembly y - tip_y, Z = assembly z + WIDTH / 2.  The eye is
    # a 27-segment polygon: its chords dip to EYE_RADIUS * cos(EYE_ARC_DEG / 2)
    # at their midpoints, and the exact boolean leaves a few vertices on them,
    # so that is the floor (not EYE_RADIUS itself).
    dist = np.hypot(verts[:, 1] - dims.tip_depth, verts[:, 2] - handles.WIDTH / 2.0)
    floor = handles.EYE_RADIUS * math.cos(math.radians(handles.EYE_ARC_DEG / 2.0))
    on_rim = int(np.count_nonzero(np.abs(dist - handles.EYE_RADIUS) <= 0.02))
    rep.check(
        dist.min() >= floor - TOL and on_rim > 0,
        "眼孔",
        f"轴线 Y={dims.tip_depth:g} Z={handles.WIDTH / 2:g}（沿 X），顶点到轴线最小距离 "
        f"{dist.min():.4f} mm（孔沿半径 {handles.EYE_RADIUS:g}，弦中点 {floor:.4f}），孔沿顶点 {on_rim} 个",
    )


def check_joint(verts: np.ndarray, side: str, dims: handles.Dimensions, rep: Report) -> None:
    if side == handles.MALE:
        want = 0.0
        label = "榫头尖端"
    else:
        want = dims.plate_outer - dims.tenon_depth - handles.MORTISE_DEEP
        label = "榫槽槽底"
    hits = int(np.count_nonzero(np.abs(verts[:, 0] - want) <= TOL))
    rep.check(hits > 0, label, f"X≈{want:g} 处的顶点 {hits} 个")


def check_clear_of_roller(tri: np.ndarray, side: str, dims: handles.Dimensions,
                          body: contracts.BodySpec, rep: Report) -> None:
    shift = np.array(handles.print_shift(side, dims))
    asm = tri + shift  # assembly coordinates: print = assembly - shift
    pts = asm.reshape(-1, 3)
    half = body.length / 2.0
    r_top = body.radius + body.relief_height
    # triangles that reach over the barrel length ...
    over = (asm[:, :, 0].min(axis=1) <= half) & (asm[:, :, 0].max(axis=1) >= -half)
    over_radial = np.hypot(asm[over][:, :, 1], asm[over][:, :, 2])
    min_over = float(over_radial.min()) if over.any() else math.inf
    rep.check(
        min_over >= r_top + handles.RADIAL_CLEARANCE - TOL,
        "不碰滚筒外圆",
        f"滚筒上方（x 与 [-{half:g}, {half:g}] 重叠）的 {int(over.sum())} 个三角形，"
        f"到轴线最小距离 {min_over:.3f} mm（油墨面半径 {r_top:g} + 间隙 {handles.RADIAL_CLEARANCE:g}）",
    )
    # ... and vertices that dip below the ink surface stay beyond the end face
    radial = np.hypot(pts[:, 1], pts[:, 2])
    low = radial < r_top + 1.0
    min_abs_x = float(np.abs(pts[low, 0]).min()) if low.any() else math.inf
    rep.check(
        min_abs_x >= half + handles.AXIAL_CLEARANCE - TOL,
        "不碰滚筒端面",
        f"到轴线距离小于 {r_top + 1.0:g} mm 的 {int(low.sum())} 个顶点，|x| 最小 {min_abs_x:.3f} mm"
        f"（半长 {half:g} + 间隙 {handles.AXIAL_CLEARANCE:g}）",
    )
    # the end plate's tip: lowest point of everything beyond the roller end
    plate = np.abs(pts[:, 0]) >= dims.s - TOL
    tip_y = float(pts[plate, 1].min()) if plate.any() else math.inf
    paper_margin = r_top + dims.tip_y
    rep.check(
        abs(tip_y - dims.tip_y) <= TOL and paper_margin >= 1.4,
        "端板尖端",
        f"端板最低点 y={tip_y:.3f}（设计 {dims.tip_y:g}），尖端离纸面线 {paper_margin:.2f} mm（≥ 1.4）",
    )


def check_half(side: str, out_dir: pathlib.Path, job: contracts.JobSpec, rep: Report) -> None:
    dims = handles.dimensions(job.body)
    name = handles.HANDLE_FILE_NAMES[side]
    path = out_dir / name
    print(f"{name}（{'公侧，带榫' if side == handles.MALE else '母侧，带槽'}）：")
    if not path.is_file():
        rep.check(False, "文件", f"找不到 {path}")
        return
    tri = read_stl(path)
    verts = welded_points(tri)
    check_closed(tri, rep)
    check_no_slivers(tri, rep)
    check_bbox(tri.reshape(-1, 3), side, dims, rep)
    check_eye(verts, dims, rep)
    check_joint(verts, side, dims, rep)
    check_clear_of_roller(tri, side, dims, job.body, rep)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("用法：python -I tools/verify_handles.py <输出目录>")
        return 2
    out_dir = pathlib.Path(argv[0])
    job_json = out_dir / "debug" / "job.json"
    if not job_json.is_file():
        print(f"找不到 {job_json}")
        return 1
    job = contracts.JobSpec.read_json(job_json)
    body = job.body
    fit = f"握把防松筋 {job.handle.rib_height:g} mm" if job.handle else "本次运行没有请求握把（job.json 的 handle 为 null）"
    print(
        f"滚筒：半径 {body.radius:g} mm，长 {body.length:g} mm，凸起 {body.relief_height:g} mm"
        f"（油墨面半径 {body.top_radius:g} mm）；{fit}"
    )
    if job.handle is None:
        print("  [失败] 没有握把可检查")
        return 1
    rep = Report()
    for side in handles.SIDES:
        check_half(side, out_dir, job, rep)
    print("全部通过" if rep.ok else "有检查未通过")
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
