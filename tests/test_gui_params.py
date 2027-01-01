"""Tests for the GUI parameter module (:mod:`img2roller.gui.params`).

No mocks: the argv built by ``GuiParams.to_argv`` must be accepted by the
real CLI parser, and the default GUI parameters must reproduce the CLI
defaults through the real pipeline (the ``report.json`` that
``img2roller.cli.main`` writes).
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from img2roller import cli, layout
from img2roller.gui.jobs import gui_terms
from img2roller.gui.params import (
    LENGTH_SLIDER,
    RADIUS_SLIDER,
    GuiParams,
    default_out_dir,
)

#: picture shipped with the repository, used for the end-to-end default check
EXAMPLE_IMAGE = Path(__file__).resolve().parents[1] / "examples" / "geometric_shapes.png"


def test_defaults_parse_like_the_cli(tmp_path: Path) -> None:
    """The default GUI parameters produce a CLI-equivalent default invocation."""
    out = tmp_path / "out"
    params = GuiParams()
    argv = params.to_argv(EXAMPLE_IMAGE, out)
    args = cli.build_parser().parse_args(argv)
    assert args.input == str(EXAMPLE_IMAGE)
    assert args.out == str(out)
    assert args.radius == 24.485
    assert args.length == 78.0
    assert args.relief == 0.42
    assert args.mode == "dark"
    assert args.fit is True
    assert args.width_mm is None
    assert args.repeat == 1
    assert args.margin_mm == 1.0
    assert args.auto_body is False
    assert args.mask_only is False
    assert args.blender is None
    assert args.ink_rgb == "29,56,110"

    masked = params.to_argv(EXAMPLE_IMAGE, out, mask_only=True)
    assert "--mask-only" in masked
    assert cli.build_parser().parse_args(masked).mask_only is True


def test_mode_specific_options_only_in_their_mode() -> None:
    """--threshold/--bg-color/--ink-color are emitted only in their own mode."""
    argv = replace(GuiParams(), threshold=128).to_argv("x.png", "out")
    i = argv.index("--threshold")
    assert argv[i + 1] == "128.0"
    outline = replace(GuiParams(), mode="outline", threshold=128).to_argv("x.png", "out")
    assert "--threshold" not in outline

    argv = replace(GuiParams(), mode="not-bg", bg_color="#f0f0f0").to_argv("x.png", "out")
    assert "--bg-color" in argv
    dark = replace(GuiParams(), mode="dark", bg_color="#f0f0f0").to_argv("x.png", "out")
    assert "--bg-color" not in dark

    argv = replace(GuiParams(), mode="color", ink_color="#cc0000 00cc00").to_argv("x.png", "out")
    i = argv.index("--ink-color")
    assert argv[i + 1 : i + 3] == ["#cc0000", "00cc00"]
    dark = replace(GuiParams(), mode="dark", ink_color="#cc0000 00cc00").to_argv("x.png", "out")
    assert "--ink-color" not in dark


def test_size_modes() -> None:
    """--fit / --width-mm / --height-mm are exclusive; a missing size raises."""
    argv = GuiParams().to_argv("x.png", "out")
    assert "--fit" in argv

    argv = replace(GuiParams(), size_mode="width", width_mm=80).to_argv("x.png", "out")
    i = argv.index("--width-mm")
    assert argv[i + 1] == "80.0"
    assert "--fit" not in argv

    argv = replace(GuiParams(), size_mode="height", height_mm=50).to_argv("x.png", "out")
    i = argv.index("--height-mm")
    assert argv[i + 1] == "50.0"
    assert "--fit" not in argv

    with pytest.raises(ValueError):
        replace(GuiParams(), size_mode="width", width_mm=None).to_argv("x.png", "out")


def test_flags_and_paths() -> None:
    """Boolean switches, --blender, --ink-rgb and --min-line-mm behave as specified."""
    argv = replace(
        GuiParams(), invert=True, auto_body=True, no_blend=True, no_render=True
    ).to_argv("x.png", "out")
    for flag in ("--invert", "--auto-body", "--no-blend", "--no-render"):
        assert flag in argv

    argv = replace(GuiParams(), blender=" D:\\Blender\\blender.exe ").to_argv("x.png", "out")
    i = argv.index("--blender")
    assert argv[i + 1] == "D:\\Blender\\blender.exe"

    assert "--blender" not in GuiParams().to_argv("x.png", "out")

    argv = replace(GuiParams(), ink_rgb="1,2,3").to_argv("x.png", "out")
    i = argv.index("--ink-rgb")
    assert argv[i + 1] == "1,2,3"

    assert "--min-line-mm" not in GuiParams().to_argv("x.png", "out")
    argv = replace(GuiParams(), min_line_mm=0.4).to_argv("x.png", "out")
    i = argv.index("--min-line-mm")
    assert argv[i + 1] == "0.4"


def test_non_finite_values_are_refused() -> None:
    """NaN/Infinity/strings in numeric fields raise ValueError (never corrected)."""
    with pytest.raises(ValueError):
        replace(GuiParams(), radius=float("nan")).to_argv("x.png", "out")
    with pytest.raises(ValueError):
        replace(GuiParams(), length=float("inf")).to_argv("x.png", "out")
    with pytest.raises(ValueError):
        replace(GuiParams(), blur="abc").to_argv("x.png", "out")


def test_validate_reports_what_the_cli_rejects() -> None:
    """validate() lists CLI-rejected values in Chinese and accepts the boundaries."""
    assert GuiParams().validate() == []
    bad = [
        {"radius": -1},
        {"radius": 2001},
        {"length": 0},
        {"blur": 101},
        {"color_tol": 300},
        {"repeat": 0},
        {"repeat": layout.MAX_REPEAT + 1},
        {"margin_mm": -1},
        {"threshold": 0},
        {"threshold": 255},
        {"mode": "nope"},
        {"size_mode": "width", "width_mm": None},
    ]
    for case in bad:
        messages = replace(GuiParams(), **case).validate()
        assert messages, f"validate() should report {case}"
        assert all(
            any("\u4e00" <= ch <= "\u9fff" for ch in message) for message in messages
        ), f"messages for {case} must be Chinese: {messages}"

    for case in (
        {"radius": 12},
        {"length": 300},
        {"blur": 100},
        {"repeat": layout.MAX_REPEAT},
        {"threshold": 1},
    ):
        assert replace(GuiParams(), **case).validate() == [], case


def test_gui_defaults_reproduce_the_cli_defaults(tmp_path: Path) -> None:
    """A default --mask-only GUI run must write the measured baseline report."""
    out = tmp_path / "out"
    code = cli.main(GuiParams().to_argv(EXAMPLE_IMAGE, out, mask_only=True))
    assert code == 0
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["body"]["radius"] == 24.485
    assert report["body"]["length"] == 78.0
    assert report["body"]["band_length"] == 62.0
    assert report["layout"]["print_width_mm"] == 120.0
    assert report["layout"]["print_height_mm"] == 60.0
    assert report["layout"]["canvas_w"] == 2086
    assert report["layout"]["canvas_h"] == 826


def test_default_out_dir_matches_the_cli(tmp_path: Path) -> None:
    """Without -o the CLI writes to <dir>/<name>_roller, like default_out_dir()."""
    img = np.full((32, 32, 3), 255, np.uint8)
    img[8:24, 8:24] = (0, 0, 0)  # a black square on a white background
    png = tmp_path / "sample.png"
    Image.fromarray(img, "RGB").save(png)

    code = cli.main([str(png), "--mask-only"])
    assert code == 0
    expected = tmp_path / "sample_roller"
    assert default_out_dir(png) == expected
    assert (default_out_dir(png) / "report.json").is_file()


def test_slider_ranges() -> None:
    """The two free-size sliders keep the defaults inside their ranges."""
    assert RADIUS_SLIDER == (10.0, 100.0, 0.5)
    assert LENGTH_SLIDER == (20.0, 200.0, 1.0)
    assert RADIUS_SLIDER[0] <= GuiParams().radius <= RADIUS_SLIDER[1]
    assert LENGTH_SLIDER[0] <= GuiParams().length <= LENGTH_SLIDER[1]


# ---------------------------------------------------- handles (v0.3.0)


def test_handle_fit_and_no_handles_in_argv() -> None:
    """--handle-fit follows --relief with the default 0.25; --no-handles only when asked."""
    argv = GuiParams().to_argv("x.png", "out")
    i = argv.index("--handle-fit")
    assert argv[i + 1] == "0.25"
    assert argv[i - 2 : i] == ["--relief", "0.42"]  # right after the relief height
    assert "--no-handles" not in argv
    args = cli.build_parser().parse_args(argv)
    assert args.handle_fit == 0.25 and args.no_handles is False

    argv = replace(GuiParams(), handle_fit=0.4, no_handles=True, no_render=True).to_argv(
        "x.png", "out"
    )
    assert argv[argv.index("--handle-fit") + 1] == "0.4"
    j = argv.index("--no-handles")
    assert argv[j - 1] == "--no-render"  # the boolean switches, right after --no-render
    assert argv[j + 1] == "--ink-rgb"  # and before the trailing fixed options
    args = cli.build_parser().parse_args(argv)
    assert args.handle_fit == 0.4 and args.no_handles is True


def test_handle_fit_range_is_the_cli_one() -> None:
    """validate() reuses the CLI range 0..0.6; the window spells the option 握把配合.

    validate() returns the CLI's own message verbatim (it is the CLI option
    name that goes through jobs.gui_terms when the window shows it); only the
    structural checks name the Chinese field themselves.
    """
    assert replace(GuiParams(), handle_fit=0.0).validate() == []
    assert replace(GuiParams(), handle_fit=0.6).validate() == []
    problems = replace(GuiParams(), handle_fit=0.7).validate()
    assert problems == ["--handle-fit 应在 0 到 0.6 之间，得到 0.7"]
    assert "--handle-fit" in problems[0] and "握把配合" not in problems[0]
    shown = gui_terms(problems[0])  # what the status bar shows
    assert "握把配合" in shown and "--handle-fit" not in shown
    assert replace(GuiParams(), handle_fit=-0.1).validate()
    assert replace(GuiParams(), handle_fit=float("inf")).validate() == [
        "握把配合 handle_fit 必须是有限数，得到 inf"
    ]
