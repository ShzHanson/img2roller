"""Command line front end: turn one picture into a printable roller stamp.

Usage::

    python -m img2roller INPUT [options]

Pipeline: load image -> ink mask -> layout on the band -> surface canvas ->
traced components -> Blender job (STL / .blend / previews / the two handles
fitted to this roller / assembled preview) -> report.  All user-facing
messages are Chinese; :func:`main` returns a process exit code
(0 ok, 2 argument/layout/image errors, 3 Blender not found, 4 job failed).
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from . import __version__, contracts, handles, imaging, layout, relief, runner

#: where the bundled pin STL may live, relative to this package (the two
#: handles are not bundled any more: they are modelled to fit each roller)
_ASSET_SEARCH = (
    Path(__file__).resolve().parents[2] / "assets",
    Path(__file__).resolve().parents[1] / "assets",
    Path.cwd() / "assets",
)

#: asset file name in ``assets/`` -> file name written into the output directory
_ASSET_NAMES = {
    "pin.stl": "销钉.stl",
}

#: file names of the two generated handle halves in the output directory
#: (male with the tenons first, then the female with the mortises)
_HANDLE_STLS = tuple(handles.HANDLE_FILE_NAMES[side] for side in handles.SIDES)

#: file name of the assembled preview (roller + handles + pin)
_ASSEMBLED_PREVIEW = "preview_assembled.png"

#: fixed tail of the human-readable report
_PRINT_ADVICE = (
    "打印建议：默认 upright 姿态直接切片；层高 0.10–0.16 mm；凸起高 0.42 mm；"
    "PLA/PETG 均可，TPU 更柔软贴纸。装配：两根销钉从两端插进滚筒的 Ø10 孔（锥面朝里），"
    "把带榫的滚筒把 1 和带槽的滚筒把 2 从两侧对准、压紧到底；拆开时直接把两个握把拉开。"
    "握把按本次滚筒尺寸生成，侧躺打印、不需要支撑。"
)

#: estimated triangle count above which the run warns about a huge STL
_DENSITY_WARN_TRIS = 3_000_000


# ------------------------------------------------------------------- helpers


def _err(message: str) -> None:
    """Print one error line (kept on stderr, away from the summary)."""
    print(f"错误：{message}", file=sys.stderr)


def _parse_hex_color(text: str) -> tuple[int, int, int]:
    """``#1a2b3c`` / ``1a2b3c`` -> (r, g, b)."""
    t = text.strip().lstrip("#")
    if len(t) != 6:
        raise ValueError(f"颜色 {text!r} 应写成 6 位十六进制，例如 #1a2b3c 或 1a2b3c")
    try:
        return (int(t[0:2], 16), int(t[2:4], 16), int(t[4:6], 16))
    except ValueError:
        raise ValueError(f"颜色 {text!r} 含非十六进制字符") from None


def _parse_ink_rgb(text: str) -> tuple[int, int, int]:
    """``29,56,110`` -> (29, 56, 110)."""
    parts = [p.strip() for p in text.split(",")]
    if len(parts) != 3:
        raise ValueError(f"--ink-rgb 应写成 R,G,B 三个数，例如 29,56,110，得到 {text!r}")
    try:
        rgb = tuple(int(p) for p in parts)
    except ValueError:
        raise ValueError(f"--ink-rgb 里出现了非整数：{text!r}") from None
    if not all(0 <= v <= 255 for v in rgb):
        raise ValueError(f"--ink-rgb 每个分量应在 0–255 之间，得到 {text!r}")
    return rgb  # type: ignore[return-value]


def _save_mask_png(mask: np.ndarray, path: str | Path) -> None:
    """Save a {0,255} uint8 mask as a single-channel PNG."""
    Image.fromarray(np.asarray(mask, dtype=np.uint8)).save(path)


def _find_assets_dir() -> Path | None:
    """Locate the bundled ``assets/`` folder with the pin STL."""
    for base in _ASSET_SEARCH:
        if all((base / name).is_file() for name in _ASSET_NAMES):
            return base
    return None


#: numeric options with a closed valid range: (option label, args attribute,
#: low, high); ``None`` values (not given) are skipped
_RANGE_RULES: tuple[tuple[str, str, float, float], ...] = (
    ("--blur", "blur", 0.0, 100.0),
    ("--color-tol", "color_tol", 0.0, 255.0),
    ("--dilate-mm", "dilate_mm", 0.0, 50.0),
    ("--erode-mm", "erode_mm", 0.0, 50.0),
    ("--min-line-mm", "min_line_mm", 0.0, 50.0),
    ("--min-island-mm2", "min_island_mm2", 0.0, 10_000.0),
    ("--margin-mm", "margin_mm", 0.0, 500.0),
    ("--handle-fit", "handle_fit", 0.0, contracts.RIB_HEIGHT_MAX),
)

#: numeric options that must be a finite number in ``(0, max]`` when given
#: (option label, args attribute, upper bound in mm — a 3D-printed roller is
#: at most a few hundred millimetres, so these caps only cut off nonsense)
_POSITIVE_RULES: tuple[tuple[str, str, float], ...] = (
    ("--radius", "radius", 2000.0),
    ("--length", "length", 2000.0),
    ("--relief", "relief", 50.0),
)


def _validate_args(args: argparse.Namespace) -> str | None:
    """Range/finite check of every numeric option.

    Returns ``None`` when everything is fine, otherwise one Chinese error
    message (printed by the caller, process exits with code 2).
    """
    for label, attr, low, high in _RANGE_RULES:
        value = getattr(args, attr)
        if value is None:
            continue
        if not math.isfinite(value) or not low <= value <= high:
            return f"{label} 应在 {low:g} 到 {high:g} 之间，得到 {value}"
    for label, attr, high in _POSITIVE_RULES:
        value = getattr(args, attr)
        if value is None:
            continue
        if not math.isfinite(value) or not 0 < value <= high:
            return f"{label} 必须是大于 0 且不超过 {high:g} 的有限数，得到 {value}"
    for label, attr in (("--width-mm", "width_mm"), ("--height-mm", "height_mm")):
        value = getattr(args, attr)
        if value is not None and not math.isfinite(value):
            return f"{label} 必须是有限数，得到 {value}"
    if not 1 <= args.repeat <= layout.MAX_REPEAT:
        return f"--repeat 应在 1 到 {layout.MAX_REPEAT} 之间，得到 {args.repeat}"
    return None


def build_parser() -> argparse.ArgumentParser:
    """The full argument parser (Chinese help text with examples)."""
    parser = argparse.ArgumentParser(
        prog="python -m img2roller",
        description="给一张图片，自动生成能把它印出来的 3D 打印滚章滚筒（STL），"
        "并附带配套的两个滚筒把和一根销钉（滚筒把按本次滚筒尺寸生成）。",
        epilog="示例：\n"
        "  python -m img2roller photo.png\n"
        "  python -m img2roller photo.png --mode outline --repeat 2\n"
        "  python -m img2roller photo.png --width-mm 60 --auto-body\n"
        "  python -m img2roller photo.png --mask-only --threshold 150\n"
        "  python -m img2roller photo.png --blender D:\\Software\\Blender\\blender.exe\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "input", metavar="INPUT",
        help="图片路径（PNG/JPG/WebP 等，Pillow 支持的都行）",
    )
    out = parser.add_argument_group("输出")
    out.add_argument(
        "-o", "--out", metavar="DIR",
        help="输出目录（默认：<图片所在目录>/<图片名>_roller/，不存在会创建，同名文件直接覆盖）",
    )
    ink = parser.add_argument_group("上墨方式")
    ink.add_argument(
        "--mode", choices=("dark", "not-bg", "color", "outline"), default="dark",
        help="上墨方式：dark=深色像素，not-bg=非背景色，color=指定颜色，outline=轮廓线（默认 dark）",
    )
    ink.add_argument(
        "--threshold", type=float, metavar="F",
        help="仅 dark：固定灰度阈值（大于 0、小于 255；默认 Otsu 自动）",
    )
    ink.add_argument(
        "--bg-color", metavar="HEX",
        help="仅 not-bg：背景色，如 #f0f0f0（默认自动取主色）",
    )
    ink.add_argument(
        "--ink-color", nargs="+", metavar="HEX",
        help="仅 color：要上墨的颜色，可给多个，如 --ink-color #cc0000 00cc00",
    )
    ink.add_argument(
        "--color-tol", type=float, default=60.0, metavar="F",
        help="not-bg/color 的颜色容差（默认 60）",
    )
    ink.add_argument("--invert", action="store_true", help="掩膜反相（深底浅图用）")
    ink.add_argument(
        "--blur", type=float, default=0.0, metavar="F",
        help="阈值前的高斯模糊 σ（默认不模糊；outline 模式默认 σ=1）",
    )
    clean = parser.add_argument_group("掩膜清理（单位 mm，默认全 0）")
    clean.add_argument("--dilate-mm", type=float, default=0.0, metavar="F", help="加粗")
    clean.add_argument("--erode-mm", type=float, default=0.0, metavar="F", help="变细")
    clean.add_argument(
        "--min-line-mm", type=float, default=None, metavar="F",
        help="把细于此的线条加粗（默认 0；outline 模式未指定时自动用 0.35）",
    )
    clean.add_argument(
        "--min-island-mm2", type=float, default=0.0, metavar="F",
        help="丢弃小于此面积的碎点",
    )
    size = parser.add_argument_group("印出尺寸（--fit / --width-mm / --height-mm 三选一）")
    group = size.add_mutually_exclusive_group()
    group.add_argument(
        "--fit", action="store_true",
        help="在可印带内尽量放大（默认）",
    )
    group.add_argument(
        "--width-mm", type=float, metavar="W",
        help="单份图印在纸上的宽度 mm",
    )
    group.add_argument(
        "--height-mm", type=float, metavar="H",
        help="单份图印在纸上的高度 mm",
    )
    size.add_argument("--repeat", type=int, default=1, metavar="N", help="绕圈重复份数（默认 1）")
    size.add_argument("--margin-mm", type=float, default=1.0, metavar="M", help="轴向边距 mm（默认 1.0）")
    roller = parser.add_argument_group("滚筒")
    roller.add_argument(
        "--auto-body", action="store_true",
        help="尺寸放不下时自动加大滚筒半径/长度",
    )
    roller.add_argument(
        "--radius", type=float, metavar="R",
        help="滚筒半径 mm，大于 0 且不超过 2000（默认 24.485）",
    )
    roller.add_argument(
        "--length", type=float, metavar="L",
        help="滚筒长度 mm，大于 0 且不超过 2000（默认 78）",
    )
    roller.add_argument(
        "--relief", type=float, metavar="H",
        help="凸起高度 mm，大于 0 且不超过 50（默认 0.42）",
    )
    roller.add_argument(
        "--relief-mode", choices=("raster", "vector"), default="raster",
        help="凸起生成方式：raster=按掩膜逐段生成，对任何图片都稳健（默认）；"
        "vector=实验性：复杂图案常因轮廓自相接触而建不出，仅供测试简单图形",
    )
    roller.add_argument(
        "--orientation", choices=("upright", "flat"), default="upright",
        help="STL 姿态：upright=轴竖直（FDM 打印最圆），flat=轴横躺在打印床上（默认 upright）",
    )
    roller.add_argument(
        "--handle-fit", type=float, default=contracts.DEFAULT_RIB_HEIGHT, metavar="F",
        help="握把对接处的防松筋高度 mm，0–0.6（默认 0.25）：太紧装不进就调小，太松就调大，"
        "0 = 只定位不夹紧",
    )
    run = parser.add_argument_group("运行")
    run.add_argument("--no-blend", action="store_true", help="不保存 .blend 文件")
    run.add_argument(
        "--no-render", action="store_true",
        help="不渲染预览图（3 张滚筒预览和 1 张装配预览）",
    )
    run.add_argument(
        "--no-handles", action="store_true",
        help="不生成配套的两个握把",
    )
    run.add_argument(
        "--mask-only", action="store_true",
        help="不调用 Blender，只生成掩膜和纸面预览（调阈值时用）",
    )
    run.add_argument("--blender", metavar="PATH", help="blender.exe 路径（自动查找失败时用）")
    run.add_argument(
        "--gpu-backend", choices=("auto", "opengl", "vulkan", "default"), default="auto",
        help="预览渲染用的 Blender 显卡后端。auto（默认）：Windows/Linux 下用 opengl（核显上更稳），"
        "macOS 用 Blender 默认；default：完全用 Blender 默认。",
    )
    run.add_argument(
        "--ink-rgb", default="29,56,110", metavar="R,G,B",
        help="油墨颜色 R,G,B（默认 29,56,110）：纸面预览的油墨色，"
        "也是三张滚筒预览里凸起部分的颜色",
    )
    run.add_argument("--quiet", action="store_true", help="少打印进度信息")
    return parser


# -------------------------------------------------------------------- report


def _build_report(
    *,
    input_path: Path,
    img_w: int,
    img_h: int,
    image_used_px: tuple[int, int],
    out_dir: Path,
    args: argparse.Namespace,
    min_line_mm: float,
    body: contracts.BodySpec,
    lay: layout.Layout,
    stats: imaging.MaskStats,
    relief_components: int,
    job: contracts.JobSpec,
    warnings: list[str],
    blender_stats: dict[str, Any] | None,
    extra_outputs: dict[str, Any],
    elapsed: float,
) -> dict[str, Any]:
    """Assemble the report dict; key names are part of the contract."""
    size_mode = "fit"
    if args.width_mm is not None:
        size_mode = "width"
    elif args.height_mm is not None:
        size_mode = "height"
    options = {
        "mode": args.mode,
        "relief_mode": args.relief_mode,
        "threshold": args.threshold,
        "bg_color": args.bg_color,
        "ink_colors": list(args.ink_color) if args.ink_color else None,
        "color_tol": args.color_tol,
        "invert": args.invert,
        "blur_sigma": args.blur,
        "dilate_mm": args.dilate_mm,
        "erode_mm": args.erode_mm,
        "min_line_mm": min_line_mm,
        "min_island_mm2": args.min_island_mm2,
        "size_mode": size_mode,
        "width_mm": args.width_mm,
        "height_mm": args.height_mm,
        "repeat": args.repeat,
        "margin_mm": args.margin_mm,
        "auto_body": args.auto_body,
        "radius": args.radius,
        "length": args.length,
        "relief_height": args.relief,
        "orientation": args.orientation,
        "blend": not args.no_blend,
        "render": not args.no_render,
        "handles": not args.no_handles,
        "handle_fit": args.handle_fit,
        "mask_only": args.mask_only,
        "blender": args.blender,
        "ink_rgb": list(_parse_ink_rgb(args.ink_rgb)),
        "quiet": args.quiet,
        "out": str(Path(args.out)) if args.out else None,
    }
    # the two handle halves the Blender job wrote (None = none were built);
    # their paths go into report.json relative to the output folder
    handle_stats = None
    if blender_stats is not None and blender_stats.get("handles"):
        handle_stats = [
            {**entry, "path": _report_path(str(entry["path"]), out_dir)}
            for entry in blender_stats["handles"]
        ]
    return {
        "version": __version__,
        # privacy: report.json is the file people attach when asking for help,
        # so no user names or absolute folder paths go into it
        "input": input_path.name,
        "image_px": [img_w, img_h],
        "image_used_px": list(image_used_px),
        "options": options,
        "body": {
            "length": body.length,
            "radius": body.radius,
            "relief_height": body.relief_height,
            "top_radius": body.top_radius,
            "circumference": body.circumference,
            "band_length": body.band_length,
        },
        "layout": {
            "mm_per_px": lay.mm_per_px,
            "canvas_w": lay.canvas_w,
            "canvas_h": lay.canvas_h,
            "repeat": lay.repeat,
            "print_width_mm": lay.print_width_mm,
            "print_height_mm": lay.print_height_mm,
        },
        "mask": {
            "coverage": stats.coverage,
            "components": stats.components,
            "thin_fraction": stats.thin_fraction,
            "tiny_islands": stats.tiny_islands,
            "thinnest_stroke_mm": stats.thinnest_stroke_mm,
        },
        "relief_components": relief_components,
        "blender": blender_stats,
        "handles": handle_stats,
        "warnings": list(warnings),
        "outputs": {
            "stl": _report_path(job.outputs.stl, out_dir),
            "blend": _report_path(job.outputs.blend, out_dir) if job.outputs.blend else None,
            # only files that actually exist: a failed preview is simply absent
            "previews": [
                _report_path(p, out_dir) for p in job.outputs.previews if Path(p).is_file()
            ],
            **{key: _report_value(v, out_dir) for key, v in extra_outputs.items()},
        },
        "elapsed_seconds": round(elapsed, 2),
    }


def _report_text(report: dict[str, Any]) -> str:
    """Human-readable Chinese version of the report dict."""
    body, lay, mask = report["body"], report["layout"], report["mask"]
    lines = [
        "img2roller 报告",
        f"版本：{report['version']}",
        f"输入：{report['input']}（{report['image_px'][0]} x {report['image_px'][1]} px）",
        f"上墨方式：{report['options']['mode']}，油墨占比 {mask['coverage'] * 100:.1f}%",
        f"印出尺寸：{lay['print_width_mm']:.1f} x {lay['print_height_mm']:.1f} mm"
        f"（每像素 {lay['mm_per_px']:.3f} mm），绕圈 {lay['repeat']} 份",
        f"滚筒：半径 {body['radius']:.2f} mm，长 {body['length']:.1f} mm，"
        f"凸起高 {body['relief_height']:.2f} mm，一圈 {body['circumference']:.1f} mm，"
        f"可印带 {body['band_length']:.1f} mm",
        f"表面画布：{lay['canvas_w']} x {lay['canvas_h']} px",
        f"油墨：连通域 {mask['components']} 个，细线占比 {mask['thin_fraction'] * 100:.1f}%，"
        f"碎点 {mask['tiny_islands']} 个，最细笔画 {mask['thinnest_stroke_mm']:.2f} mm",
        f"凸起方式：{report['options']['relief_mode']}，凸起部件：{report['relief_components']} 块",
    ]
    blender = report["blender"]
    if blender:
        text = (
            f"Blender：{blender.get('triangles')} 个三角形 / {blender.get('vertices')} 个顶点，"
            f"建模 {blender.get('seconds')} s，部件建成 {blender.get('components_built')} 个、"
            f"跳过 {blender.get('components_skipped')} 个"
        )
        if blender.get("raster_triangles"):
            text += f"，其中光栅凸起 {blender['raster_triangles']} 个三角形"
        lines.append(text)
    else:
        lines.append("Blender：未运行（--mask-only）")
    handles = report.get("handles")
    if handles:
        parts = "、".join(
            f"{Path(h['path']).name} {h['volume_mm3']:.0f} mm³" for h in handles
        )
        lines.append(f"握把：{parts}，对接防松筋高度 {report['options']['handle_fit']:g} mm")
    elif not report["options"]["handles"]:
        lines.append("握把：未生成（--no-handles）")
    else:
        lines.append(f"握把：未生成（{'--mask-only' if blender is None else 'Blender 未输出'}）")
    if report["warnings"]:
        lines.append("警告：")
        lines.extend(f"  - {w}" for w in report["warnings"])
    lines.append("输出文件：")
    for key, value in report["outputs"].items():
        if isinstance(value, list):
            for item in value:
                lines.append(f"  {key}: {item}")
        else:
            lines.append(f"  {key}: {value}")
    lines.append(f"总耗时 {report['elapsed_seconds']:.1f} s")
    lines.append("")
    lines.append(_PRINT_ADVICE)
    return "\n".join(lines) + "\n"


def _list_out_files(out_dir: Path) -> list[str]:
    """Relative names of every file under the output directory, sorted."""
    return sorted(str(p.relative_to(out_dir)).replace("\\", "/") for p in out_dir.rglob("*") if p.is_file())


def _remove_stale_outputs(out_dir: Path, debug_dir: Path, name: str) -> None:
    """Delete files a PREVIOUS run of this tool left in the output folder.

    Only these known names are touched, and only when they are regular files
    (a directory in their place is left alone — the later write will fail
    loudly).  Anything else in the folder is never removed.
    """
    known = [
        out_dir / f"{name}_roller.stl",
        out_dir / f"{name}_roller.blend",
        out_dir / f"{name}_roller.blend1",
        *(out_dir / f"preview_roller_{i}.png" for i in (1, 2, 3)),
        out_dir / _ASSEMBLED_PREVIEW,
        out_dir / "preview_print.png",
        out_dir / "report.json",
        out_dir / "report.txt",
        *(out_dir / dst for dst in _ASSET_NAMES.values()),
        *(out_dir / name for name in _HANDLE_STLS),
        debug_dir / "ink_mask.png",
        debug_dir / "surface_mask.png",
        debug_dir / "job.json",
        debug_dir / "relief_mesh.npy",
    ]
    for path in known:
        if path.is_file():
            path.unlink()


def _report_path(value: str, out_dir: Path) -> str:
    """Paths inside the output folder are stored RELATIVE to it (POSIX style);
    anything else is kept as it is."""
    path = Path(value)
    try:
        return path.resolve().relative_to(out_dir).as_posix()
    except ValueError:
        return str(path)


def _report_value(value: Any, out_dir: Path) -> Any:
    """``_report_path`` for one ``extra_outputs`` entry (a path or a list of paths)."""
    if isinstance(value, (list, tuple)):
        return [_report_path(str(item), out_dir) for item in value]
    return _report_path(str(value), out_dir)


# ---------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    """Run one CLI invocation; returns the process exit code."""
    try:  # keep the console encoding, only make bad characters non-fatal
        sys.stdout.reconfigure(errors="replace")
        sys.stderr.reconfigure(errors="replace")
    except Exception:
        pass

    parser = build_parser()
    args = parser.parse_args(argv)
    started = time.monotonic()

    message = _validate_args(args)
    if message is not None:
        _err(message)
        return 2

    input_path = Path(args.input)
    if not input_path.is_file():
        _err(f"找不到输入图片：{args.input}")
        return 2

    try:
        rgb = imaging.load_image(input_path)
    except ValueError as exc:
        _err(str(exc))
        return 2
    img_h, img_w = int(rgb.shape[0]), int(rgb.shape[1])
    orig_w, orig_h = img_w, img_h  # kept for the report when the picture gets resampled

    # ---- validate option combinations -------------------------------------
    if args.threshold is not None and args.mode != "dark":
        _err("--threshold 仅用于 --mode dark")
        return 2
    if args.threshold is not None and not 0.0 < args.threshold < 255.0:
        _err(f"--threshold 应在 0–255 之间，得到 {args.threshold}")
        return 2
    if args.bg_color is not None and args.mode != "not-bg":
        _err("--bg-color 仅用于 --mode not-bg")
        return 2
    if args.ink_color is not None and args.mode != "color":
        _err("--ink-color 仅用于 --mode color")
        return 2
    if args.mode == "color" and not args.ink_color:
        _err("--mode color 需要用 --ink-color 提供至少一个颜色")
        return 2
    try:
        bg_color = _parse_hex_color(args.bg_color) if args.bg_color else None
        ink_colors = [_parse_hex_color(c) for c in args.ink_color] if args.ink_color else None
        ink_rgb = _parse_ink_rgb(args.ink_rgb)
    except ValueError as exc:
        _err(str(exc))
        return 2

    # ---- body and layout ---------------------------------------------------
    try:
        if args.radius is not None:
            body = contracts.BodySpec.with_radius(args.radius, args.length)
        elif args.length is not None:
            body = contracts.BodySpec(length=args.length)
        else:
            body = contracts.BodySpec()
        if args.relief is not None:
            body.relief_height = args.relief
        body.validate()
    except ValueError as exc:
        _err(f"滚筒尺寸不合法：{exc}")
        return 2

    if args.auto_body:
        try:
            body = layout.fit_body(
                img_w, img_h, body,
                width_mm=args.width_mm, height_mm=args.height_mm,
                repeat=args.repeat, margin_mm=args.margin_mm,
            )
        except ValueError as exc:
            _err(str(exc))
            return 2

    warnings: list[str] = []
    try:
        lay = layout.compute_layout(
            img_w, img_h, body,
            width_mm=args.width_mm, height_mm=args.height_mm,
            repeat=args.repeat, margin_mm=args.margin_mm,
        )
        if lay.source_scale < 1.0:
            # The canvas resolution was clamped: shrink the source picture so
            # that one source pixel is exactly mm_per_px again and the mask
            # can be pasted onto the canvas 1:1.
            factor = lay.source_scale
            new_w = max(1, int(img_w * factor))
            new_h = max(1, int(img_h * factor))
            rgb = cv2.resize(
                np.ascontiguousarray(rgb), (new_w, new_h), interpolation=cv2.INTER_AREA
            )
            img_w, img_h = new_w, new_h
            lay = layout.compute_layout(
                img_w, img_h, body,
                width_mm=args.width_mm, height_mm=args.height_mm,
                repeat=args.repeat, margin_mm=args.margin_mm,
            )
            shrink_note = (
                f"图片分辨率过高，已从 {orig_w}x{orig_h} 缩小到 {new_w}x{new_h}"
                "（印刷精度仍足够，能大幅减小 STL 体积）"
            )
            if not args.quiet:
                print(f"警告：{shrink_note}")
            warnings.append(shrink_note)
        warnings.extend(lay.warnings)
    except layout.LayoutError as exc:
        _err(str(exc))
        _err("提示：加 --auto-body 可自动放大滚筒；加 --mask-only 可以先不建模只看掩膜。")
        return 2
    except ValueError as exc:
        _err(str(exc))
        return 2

    # ---- ink mask, canvas, components --------------------------------------
    min_line_mm = args.min_line_mm
    if min_line_mm is None:
        min_line_mm = 0.35 if args.mode == "outline" else 0.0

    try:
        ink = imaging.ink_mask(
            rgb,
            mode=args.mode,
            threshold=args.threshold,
            bg_color=bg_color,
            ink_colors=ink_colors,
            color_tol=args.color_tol,
            invert=args.invert,
            blur_sigma=args.blur,
        )
    except ValueError as exc:
        _err(str(exc))
        return 2
    if args.mode == "dark" and not ink.any():
        warnings.append("dark 模式没有检测到油墨（掩膜为空）；可调 --threshold（如 --threshold 128）或加 --invert 反相。")

    try:
        ink = imaging.cleanup_mask(
            ink,
            mm_per_px=lay.mm_per_px,
            dilate_mm=args.dilate_mm,
            erode_mm=args.erode_mm,
            min_line_mm=min_line_mm,
            min_island_mm2=args.min_island_mm2,
        )
        stats = imaging.mask_stats(ink, lay.mm_per_px)
        canvas = imaging.surface_canvas(ink, lay)
        if args.relief_mode == "vector":
            components = imaging.trace_components(canvas, lay.mm_per_px)
        else:  # raster: the mesh is built straight from the canvas below
            components: list[contracts.Component] = []
    except ValueError as exc:
        _err(str(exc))
        return 2
    if stats.thin_fraction > 0.2:
        warnings.append(
            f"约 {stats.thin_fraction * 100:.0f}% 的油墨细于 0.4 mm，细线可能印不出来或易断；可加 --min-line-mm 0.4。"
        )
    if stats.tiny_islands > 0:
        warnings.append(f"有 {stats.tiny_islands} 个小于 0.25 mm² 的碎点；可加 --min-island-mm2 0.25 去掉。")
    est_tris = int(np.count_nonzero(canvas)) * 33 // 10
    if est_tris > _DENSITY_WARN_TRIS:
        est_mb = est_tris * 50 / (1024.0 * 1024.0)
        warnings.append(
            f"图案非常密集：预计约 {est_tris} 个三角面，STL 文件可能达 {est_mb:.0f} MB；"
            "建议改用分辨率更低的图片，否则建模和切片都会很慢。"
        )

    # ---- output directory and debug files ----------------------------------
    input_path = input_path.resolve()
    try:
        out_dir = (
            Path(args.out) if args.out else input_path.parent / f"{input_path.stem}_roller"
        ).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        debug_dir = out_dir / "debug"
        debug_dir.mkdir(parents=True, exist_ok=True)
        # a failed earlier run must not leave a mix of old and new outputs
        _remove_stale_outputs(out_dir, debug_dir, input_path.stem)
    except OSError as exc:
        _err(f"输出目录准备失败：{exc}")
        return 2

    name = input_path.stem
    ink_mask_png = debug_dir / "ink_mask.png"
    surface_mask_png = debug_dir / "surface_mask.png"
    preview_print = out_dir / "preview_print.png"
    try:
        _save_mask_png(ink, ink_mask_png)
        _save_mask_png(canvas, surface_mask_png)
    except OSError as exc:
        _err(f"写调试掩膜失败：{exc}")
        return 2
    try:
        imaging.render_print_preview(
            canvas, preview_print, mm_per_px=lay.mm_per_px, ink_color=ink_rgb
        )
    except OSError as exc:
        _err(f"写预览图失败：{exc}")
        return 2

    has_content = bool(components) if args.relief_mode == "vector" else bool(canvas.any())
    if not has_content:
        _err("没有可上墨的内容（凸起部件为 0）。")
        _err("提示：试试 --threshold / --invert，或换一个 --mode（dark / not-bg / color / outline）。")
        return 2

    relief_mesh_path: Path | None = None
    if args.relief_mode == "raster":
        relief_mesh_path = debug_dir / "relief_mesh.npy"
        try:
            mesh = relief.raster_relief_mesh(canvas, lay.mm_per_px, body, contracts.ReliefSpec())
        except ValueError as exc:
            _err(f"光栅凸起网格生成失败：{exc}")
            return 2
        try:
            np.save(relief_mesh_path, mesh)
        except OSError as exc:
            _err(f"写凸起网格文件失败：{exc}")
            return 2

    # ---- job spec (written even for --mask-only, so it can be inspected) ---
    # the two handles are modelled to fit this roller; --mask-only never runs
    # Blender, so it asks for none
    with_handles = not args.no_handles and not args.mask_only
    assets_dir = _find_assets_dir()
    stl_path = out_dir / f"{name}_roller.stl"
    blend_path = None if args.no_blend else out_dir / f"{name}_roller.blend"
    preview_paths = [] if args.no_render else [
        out_dir / f"preview_roller_{i}.png" for i in (1, 2, 3)
    ]
    job = contracts.JobSpec(
        name=name,
        body=body,
        relief=contracts.ReliefSpec(),
        components=components,
        relief_mesh=str(relief_mesh_path) if relief_mesh_path else None,
        pattern_center=(body.circumference / 2.0, 0.0),
        ink_rgb=ink_rgb,
        outputs=contracts.Outputs(
            stl=str(stl_path),
            blend=str(blend_path) if blend_path else None,
            previews=[str(p) for p in preview_paths],
            orientation=args.orientation,
            handles=[str(out_dir / n) for n in _HANDLE_STLS] if with_handles else [],
            assembled_preview=(
                str(out_dir / _ASSEMBLED_PREVIEW)
                if with_handles and not args.no_render else None
            ),
        ),
        handle=None if not with_handles else contracts.HandleSpec(rib_height=args.handle_fit),
        pin_stl=str((assets_dir / "pin.stl").resolve()) if assets_dir else None,
    )
    try:
        job.validate()
    except ValueError as exc:
        _err(f"任务参数不合法：{exc}")
        return 2
    job_json = debug_dir / "job.json"
    try:
        job.write_json(job_json)
    except OSError as exc:
        _err(f"写任务文件失败：{exc}")
        return 2

    blender_stats: dict[str, Any] | None = None
    if args.mask_only:
        pass  # skip Blender entirely
    else:
        if args.gpu_backend == "auto":
            gpu_backend = None if sys.platform == "darwin" else "opengl"
        else:
            gpu_backend = args.gpu_backend
        if not args.quiet:
            if args.relief_mode == "vector":
                print(
                    "提示：--relief-mode vector 为实验性功能，复杂图案常因轮廓自相接触而建不出，"
                    "仅供测试简单图形。"
                )
            print("正在调用 Blender 建模（可能需要一两分钟）……")
        try:
            result = runner.run_job(job, blender=args.blender, gpu_backend=gpu_backend)
        except FileNotFoundError as exc:
            _err(str(exc))
            _err("提示：用 --blender 指定 blender.exe 的完整路径，或加 --mask-only 先只生成掩膜和预览。")
            return 3
        except runner.JobFailed as exc:
            _err(f"建模失败：{exc}")
            if stl_path.is_file() and stl_path.stat().st_size > 0:
                _err(
                    "STL 文件已经写出，失败发生在其后的步骤（例如预览渲染或握把生成）；"
                    "加 --no-render 跳过预览，或加 --no-handles 只生成滚筒。"
                )
            return 4
        except TimeoutError as exc:
            _err(f"建模超时：{exc}")
            return 4
        blender_stats = result.stats
        warnings.extend(str(w) for w in blender_stats.get("warnings", []))
        skipped = int(blender_stats.get("components_skipped", 0) or 0)
        if args.relief_mode == "vector" and skipped > 0:
            warnings.append(
                f"有 {skipped} 块图案没能建出来（轮廓自相接触）；"
                "改用默认的 --relief-mode raster 即可避免"
            )

    # ---- bundled pin, generated handles and assembled preview (full runs only)
    extra_outputs: dict[str, Any] = {
        "preview_print": str(preview_print),
        "ink_mask": str(ink_mask_png),
        "surface_mask": str(surface_mask_png),
        "job_json": str(job_json),
    }
    if blender_stats is not None:
        # report.json gets attached when people ask for help: keep it free of
        # absolute paths (user names, folder layout)
        for entry in blender_stats.get("previews", []):
            if isinstance(entry, dict) and "path" in entry:
                entry["path"] = _report_path(str(entry["path"]), out_dir)
        for entry in blender_stats.get("handles", []) or []:
            if isinstance(entry, dict) and "path" in entry:
                entry["path"] = _report_path(str(entry["path"]), out_dir)
        assembled = blender_stats.get("assembled_preview")
        if isinstance(assembled, dict) and "path" in assembled:
            assembled["path"] = _report_path(str(assembled["path"]), out_dir)
        if assets_dir is None:
            warnings.append(
                "没有找到 assets/ 下的销钉（pin.stl），输出目录里缺少 销钉.stl，装配预览图里也没有销钉。"
            )
        else:
            for src_name, dst_name in _ASSET_NAMES.items():
                dst = out_dir / dst_name
                try:
                    shutil.copyfile(assets_dir / src_name, dst)
                except OSError as exc:
                    _err(f"复制配套销钉失败：{exc}")
                    return 2
                extra_outputs[dst_name] = str(dst)
        # the handles were asked for and the job succeeded, so both files
        # must be there; a missing one is reported, never silently dropped
        handle_files = [out_dir / n for n in _HANDLE_STLS]
        written = [p for p in handle_files if p.is_file() and p.stat().st_size > 0]
        if with_handles:
            missing = [p.name for p in handle_files if p not in written]
            if missing:
                warnings.append(f"握把文件没有生成：{'、'.join(missing)}")
            extra_outputs["handles"] = [str(p) for p in written]
        if with_handles and not args.no_render:
            assembled_png = out_dir / _ASSEMBLED_PREVIEW
            if assembled_png.is_file() and assembled_png.stat().st_size > 0:
                extra_outputs["assembled_preview"] = str(assembled_png)

    elapsed = time.monotonic() - started
    if args.relief_mode == "raster":
        # no traced components exist; count the ink islands on the canvas
        relief_components = imaging.mask_stats(canvas, lay.mm_per_px).components
    else:
        relief_components = len(components)
    report = _build_report(
        input_path=input_path,
        img_w=orig_w,
        img_h=orig_h,
        image_used_px=(img_w, img_h),
        out_dir=out_dir,
        args=args,
        min_line_mm=min_line_mm,
        body=body,
        lay=lay,
        stats=stats,
        relief_components=relief_components,
        job=job,
        warnings=warnings,
        blender_stats=blender_stats,
        extra_outputs=extra_outputs,
        elapsed=elapsed,
    )
    report_json = out_dir / "report.json"
    report_txt = out_dir / "report.txt"
    try:
        report_json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        report_txt.write_text(_report_text(report), encoding="utf-8")
    except OSError as exc:
        _err(f"写报告文件失败：{exc}")
        return 2

    # ---- console summary ----------------------------------------------------
    if args.quiet:
        print(f"完成：{out_dir}")
    else:
        lines = [
            f"图片：{input_path.name}（{img_w} x {img_h} px）",
            f"上墨方式：{args.mode}，油墨占比 {stats.coverage * 100:.1f}%",
            f"印出尺寸：{lay.print_width_mm:.1f} x {lay.print_height_mm:.1f} mm"
            f"（每像素 {lay.mm_per_px:.3f} mm），绕圈 {lay.repeat} 份",
            f"滚筒：半径 {body.radius:.2f} mm，长 {body.length:.1f} mm，"
            f"一圈 {body.circumference:.1f} mm，可印带 {body.band_length:.1f} mm",
            f"凸起方式：{args.relief_mode}，凸起部件：{relief_components} 块",
        ]
        if blender_stats is not None:
            raster_part = ""
            if blender_stats.get("raster_triangles"):
                raster_part = f"，光栅凸起 {blender_stats['raster_triangles']} 个三角形"
            lines.append(
                f"Blender：{blender_stats.get('triangles')} 个三角形"
                f"{raster_part}，建模 {blender_stats.get('seconds')} s"
            )
            if blender_stats.get("handles"):
                lines.append(
                    f"握把：已按滚筒尺寸生成（{_HANDLE_STLS[0]} 带榫 / {_HANDLE_STLS[1]} 带槽）"
                )
            else:
                lines.append("握把：未生成（--no-handles）")
        else:
            lines.append("Blender：未运行（--mask-only）")
        lines.append(f"输出目录：{out_dir}")
        for rel in _list_out_files(out_dir):
            lines.append(f"  {rel}")
        if warnings:
            lines.append("警告：")
            lines.extend(f"  - {w}" for w in warnings)
        lines.append(f"总耗时 {elapsed:.1f} s")
        print("\n".join(lines))
    return 0
