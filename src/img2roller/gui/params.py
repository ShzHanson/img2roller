"""Window controls -> command line arguments for the GUI (no tkinter here).

:class:`GuiParams` holds every option the window exposes.  Its
:meth:`GuiParams.to_argv` turns them into an argument list that is exactly
equivalent to one command line invocation, so the GUI runs the ONE source of
truth, ``img2roller.cli.main(argv)``, in a background thread and reads the
``report.json`` it writes.  This module is intentionally importable without
tkinter so it stays testable headless.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from img2roller import cli, contracts

#: slider ranges of the two free-size controls (min, max, step) in mm; typed
#: values may lie outside, the CLI limits (2000 mm) still apply
RADIUS_SLIDER = (10.0, 100.0, 0.5)
LENGTH_SLIDER = (20.0, 200.0, 1.0)

#: legal values of the three comboboxes (must mirror the CLI choices)
_MODES = ("dark", "not-bg", "color", "outline")
_SIZE_MODES = ("fit", "width", "height")
_ORIENTATIONS = ("upright", "flat")


def _finite(label: str, value: object) -> float:
    """Coerce one GUI numeric field to a finite float or raise ``ValueError``.

    ``label`` is the Chinese field name shown to the user (e.g. 半径); a
    non-number or NaN/Infinity is reported, never silently corrected.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数字，得到 {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{label} 必须是有限数，得到 {result!r}")
    return result


@dataclass
class GuiParams:
    """Every option the window exposes; the defaults are the CLI defaults."""

    mode: str = "dark"                    # dark | not-bg | color | outline
    threshold: float | None = None        # dark only, None = automatic (Otsu)
    bg_color: str = ""                    # not-bg only, "" = automatic
    ink_color: str = ""                   # color only, hex values separated by whitespace
    color_tol: float = 60.0
    invert: bool = False
    blur: float = 0.0
    dilate_mm: float = 0.0
    erode_mm: float = 0.0
    min_line_mm: float | None = None      # None = CLI default (0, or 0.35 in outline mode)
    min_island_mm2: float = 0.0
    size_mode: str = "fit"                # fit | width | height
    width_mm: float | None = None
    height_mm: float | None = None
    repeat: int = 1
    margin_mm: float = 1.0
    auto_body: bool = False
    radius: float = contracts.REFERENCE_RADIUS
    length: float = contracts.DEFAULT_LENGTH
    relief_height: float = 0.42
    orientation: str = "upright"          # upright | flat
    no_blend: bool = False
    no_render: bool = False
    blender: str = ""                     # "" = find automatically
    ink_rgb: str = "29,56,110"
    handle_fit: float = contracts.DEFAULT_RIB_HEIGHT  # crush rib height of the handle joint, mm
    no_handles: bool = False              # True = build the roller only

    def to_argv(
        self, image: str | Path, out_dir: str | Path, *, mask_only: bool = False
    ) -> list[str]:
        """Build the argument list of one exactly equivalent CLI invocation.

        The order is fixed: input, ``-o``, the mode-specific options, the
        always-on options, the chosen size mode, the optional clean-up option
        and finally the boolean switches.  Raises ``ValueError`` (Chinese
        message naming the field) when a numeric field is not a finite number
        or a mandatory size value is missing; user input is never silently
        corrected.
        """
        argv = [str(image), "-o", str(out_dir)]
        argv += ["--mode", self.mode]
        if self.mode == "dark" and self.threshold is not None:
            argv += ["--threshold", repr(_finite("阈值 threshold", self.threshold))]
        if self.mode == "not-bg" and self.bg_color.strip():
            argv += ["--bg-color", self.bg_color.strip()]
        if self.mode == "color" and self.ink_color.strip():
            argv += ["--ink-color", *self.ink_color.split()]
        argv += ["--color-tol", repr(_finite("颜色容差 color_tol", self.color_tol))]
        if self.invert:
            argv.append("--invert")
        argv += ["--blur", repr(_finite("模糊 blur", self.blur))]
        argv += ["--dilate-mm", repr(_finite("加粗 dilate_mm", self.dilate_mm))]
        argv += ["--erode-mm", repr(_finite("变细 erode_mm", self.erode_mm))]
        if self.min_line_mm is not None:
            argv += ["--min-line-mm", repr(_finite("最细线宽 min_line_mm", self.min_line_mm))]
        argv += [
            "--min-island-mm2",
            repr(_finite("碎点面积 min_island_mm2", self.min_island_mm2)),
        ]
        if self.size_mode == "fit":
            argv.append("--fit")
        elif self.size_mode == "width":
            width = _finite("印出宽度 width_mm", self.width_mm)
            if width <= 0.0:
                raise ValueError(f"印出宽度 width_mm 必须是大于 0 的数，得到 {width!r}")
            argv += ["--width-mm", repr(width)]
        elif self.size_mode == "height":
            height = _finite("印出高度 height_mm", self.height_mm)
            if height <= 0.0:
                raise ValueError(f"印出高度 height_mm 必须是大于 0 的数，得到 {height!r}")
            argv += ["--height-mm", repr(height)]
        else:
            raise ValueError(
                f"尺寸模式 size_mode 必须是 fit/width/height 之一，得到 {self.size_mode!r}"
            )
        argv += ["--repeat", str(int(self.repeat))]
        argv += ["--margin-mm", repr(_finite("边距 margin_mm", self.margin_mm))]
        if self.auto_body:
            argv.append("--auto-body")
        argv += ["--radius", repr(_finite("半径 radius", self.radius))]
        argv += ["--length", repr(_finite("滚筒长度 length", self.length))]
        argv += ["--relief", repr(_finite("凸起高度 relief_height", self.relief_height))]
        argv += ["--handle-fit", repr(_finite("握把配合 handle_fit", self.handle_fit))]
        argv += ["--orientation", self.orientation]
        if self.no_blend:
            argv.append("--no-blend")
        if self.no_render:
            argv.append("--no-render")
        if self.no_handles:
            argv.append("--no-handles")
        if mask_only:
            argv.append("--mask-only")
        if self.blender.strip():
            argv += ["--blender", self.blender.strip()]
        argv += ["--ink-rgb", self.ink_rgb]
        return argv

    def validate(self) -> list[str]:
        """Chinese messages for every value that is certainly illegal; ``[]`` if fine.

        Single source of truth: the numeric ranges are NOT duplicated here.
        First come the structural checks the CLI parser cannot see, then the
        built argv is fed through the real CLI parser and re-checked with
        ``img2roller.cli._validate_args`` — a module-private name reused ON
        PURPOSE so the accepted ranges stay identical to the command line.
        """
        problems: list[str] = []
        if self.mode not in _MODES:
            problems.append(f"上墨方式 mode 必须是 {'/'.join(_MODES)} 之一，得到 {self.mode!r}")
        if self.size_mode not in _SIZE_MODES:
            problems.append(
                f"尺寸模式 size_mode 必须是 {'/'.join(_SIZE_MODES)} 之一，得到 {self.size_mode!r}"
            )
        if self.orientation not in _ORIENTATIONS:
            problems.append(
                f"姿态 orientation 必须是 {'/'.join(_ORIENTATIONS)} 之一，得到 {self.orientation!r}"
            )
        if self.size_mode == "width":
            width = self.width_mm
            if (
                isinstance(width, bool)
                or not isinstance(width, (int, float))
                or not math.isfinite(float(width))
                or float(width) <= 0.0
            ):
                problems.append(
                    f"选择按宽度定尺寸时，印出宽度 width_mm 必须是大于 0 的有限数，得到 {width!r}"
                )
        if self.size_mode == "height":
            height = self.height_mm
            if (
                isinstance(height, bool)
                or not isinstance(height, (int, float))
                or not math.isfinite(float(height))
                or float(height) <= 0.0
            ):
                problems.append(
                    f"选择按高度定尺寸时，印出高度 height_mm 必须是大于 0 的有限数，得到 {height!r}"
                )
        if self.threshold is not None:
            t = self.threshold
            if (
                isinstance(t, bool)
                or not isinstance(t, (int, float))
                or not math.isfinite(float(t))
                or not 0.0 < float(t) < 255.0
            ):
                problems.append(f"阈值 threshold 应大于 0 且小于 255，得到 {t!r}")
        if isinstance(self.repeat, bool) or not isinstance(self.repeat, int):
            problems.append(f"重复份数 repeat 必须是整数，得到 {self.repeat!r}")
        try:
            argv = self.to_argv("x.png", ".")
        except ValueError as exc:
            problems.append(str(exc))
            return problems
        try:
            args = cli.build_parser().parse_args(argv)
        except SystemExit:
            problems.append("命令行参数无法解析")
            return problems
        message = cli._validate_args(args)  # reuse: ranges stay CLI-identical
        if message is not None:
            problems.append(message)
        return problems


def default_out_dir(image: str | Path) -> Path:
    """The output directory the CLI uses when ``-o`` is not given.

    Mirrors ``img2roller/cli.py``: ``<图片所在目录>/<图片名>_roller``, built
    from the image path after ``expanduser().resolve()``.
    """
    src = Path(str(image)).expanduser().resolve()
    return (src.parent / f"{src.stem}_roller").expanduser().resolve()
