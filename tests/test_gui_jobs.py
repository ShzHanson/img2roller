"""Tests for the GUI background-job layer (:mod:`img2roller.gui.jobs`).

Every pipeline test drives the REAL ``cli.main`` through :func:`run_cli` with a
tiny ``--mask-only`` picture (no Blender needed, ~0.6 s per run); the rest
cover the pure helpers around a run: Blender lookup, preview path, triangle
estimate, error reporting and argv unparsable via argparse ``SystemExit``.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

from img2roller.gui.jobs import (
    RunOutcome,
    blender_path,
    estimate_triangles,
    gui_terms,
    open_folder,
    preview_image,
    run_cli,
)


# ------------------------------------------------------------------- helpers


def _make_png(tmp_path: Path) -> Path:
    """A white 64x32 PNG with one solid black square ([20,8]-[43,23]) in the middle."""
    img = np.full((32, 64, 3), 255, np.uint8)
    img[8:24, 20:44] = (0, 0, 0)
    path = tmp_path / "sample.png"
    Image.fromarray(img, "RGB").save(path)
    return path


# -------------------------------------------------------------------- tests


def test_mask_only_preview_succeeds(tmp_path: Path) -> None:
    png = _make_png(tmp_path)
    out = tmp_path / "out"
    outcome = run_cli([str(png), "--mask-only", "-o", str(out)], out)
    assert outcome.exit_code == 0
    assert outcome.error_lines == []
    assert outcome.report is not None
    assert outcome.report["body"]["length"] == 78.0
    assert outcome.report["body"]["radius"] == 24.485
    assert outcome.seconds > 0
    assert "印出尺寸" in outcome.stdout
    assert Path(outcome.report["outputs"]["preview_print"]).name == "preview_print.png"
    preview = preview_image(outcome)
    assert preview is not None and preview.is_file()
    tris = estimate_triangles(outcome)
    assert isinstance(tris, int) and tris > 0


def test_capture_does_not_leak_to_real_streams(tmp_path: Path, capsys) -> None:
    png = _make_png(tmp_path)
    out = tmp_path / "out"
    outcome = run_cli([str(png), "--mask-only", "-o", str(out)], out)
    assert outcome.exit_code == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_layout_error_is_reported(tmp_path: Path) -> None:
    png = _make_png(tmp_path)
    out = tmp_path / "out"
    outcome = run_cli([str(png), "--mask-only", "--width-mm", "5000", "-o", str(out)], out)
    assert outcome.exit_code == 2
    assert any("图片太宽" in line for line in outcome.error_lines)
    assert outcome.report is None
    assert "图片太宽" in outcome.main_error()


def test_bad_body_is_reported(tmp_path: Path) -> None:
    png = _make_png(tmp_path)
    out = tmp_path / "out"
    outcome = run_cli([str(png), "--radius", "5", "-o", str(out)], out)
    assert outcome.exit_code == 2
    assert any("滚筒尺寸不合法" in line for line in outcome.error_lines)


def test_unparsable_argv_does_not_raise(tmp_path: Path) -> None:
    png = _make_png(tmp_path)
    out = tmp_path / "out"
    # --radius abc: argparse type conversion fails -> parser.error -> sys.exit(2)
    outcome = run_cli([str(png), "--radius", "abc", "-o", str(out)], out)
    assert outcome.exit_code == 2
    assert outcome.main_error() != ""


def test_blender_path_is_usable() -> None:
    path = blender_path()
    assert path is None or Path(path).is_file()
    assert callable(open_folder)  # sanity: the whole module imported cleanly


def test_preview_image_and_estimate_survive_missing_files() -> None:
    outcome = RunOutcome(exit_code=2, stdout="", stderr="")
    assert preview_image(outcome) is None
    assert estimate_triangles(outcome) is None
    assert outcome.main_error() == "退出码 2"


def test_gui_terms_rewrites_cli_option_names() -> None:
    """CLI option names become the window's field names, character for character."""
    cases = [
        (
            "约 63% 的油墨细于 0.4 mm，细线可能印不出来或易断；可加 --min-line-mm 0.4。",
            "约 63% 的油墨细于 0.4 mm，细线可能印不出来或易断；可把“最细线宽”设为 0.4。",
        ),
        (
            "有 16 个小于 0.25 mm² 的碎点；可加 --min-island-mm2 0.25 去掉。",
            "有 16 个小于 0.25 mm² 的碎点；可把“碎点面积”设为 0.25 去掉。",
        ),
        (
            "图片太宽：1 份共需 400.0 mm，超过滚筒一圈的周长 156.5 mm。"
            "请减小 --width-mm 或 --repeat，或者加大滚筒半径（--auto-body）。",
            "图片太宽：1 份共需 400.0 mm，超过滚筒一圈的周长 156.5 mm。"
            "请减小“固定宽度”或“绕圈份数”，或者加大滚筒半径（“放不下时自动加大滚筒”）。",
        ),
        (
            "dark 模式没有检测到油墨（掩膜为空）；"
            "可调 --threshold（如 --threshold 128）或加 --invert 反相。",
            "dark 模式没有检测到油墨（掩膜为空）；"
            "可调“阈值”（如把“阈值”设为 128）或勾选“反相”。",
        ),
        ("没有参数名的普通文本保持原样。", "没有参数名的普通文本保持原样。"),
        ("--relief-mode vector 为实验性功能。", "凸起方式 vector 为实验性功能。"),
    ]
    for source, expected in cases:
        assert gui_terms(source) == expected


def test_gui_terms_names_the_handle_controls(tmp_path: Path) -> None:
    """--handle-fit / --no-handles read as the window's two handle controls."""
    # the real CLI message for an out-of-range handle fit, through the real pipeline
    png = _make_png(tmp_path)
    out = tmp_path / "out"
    outcome = run_cli([str(png), "--handle-fit", "0.7", "-o", str(out)], out)
    assert outcome.exit_code == 2
    raw = outcome.main_error()
    assert raw == "--handle-fit 应在 0 到 0.6 之间，得到 0.7"
    shown = gui_terms(raw)
    assert "握把配合" in shown and "--handle-fit" not in shown
    assert gui_terms("--handle-fit 必须在 0 到 0.6 之间") == "“握把配合”必须在 0 到 0.6 之间"
    # the "Blender failed after the STL" hint: a flag one ticks, not an option to add
    assert gui_terms("或加 --no-handles 只生成滚筒") == "或勾选“不生成配套握把”只生成滚筒"
    assert gui_terms(
        "STL 文件已经写出，失败发生在其后的步骤（例如预览渲染或握把生成）；"
        "加 --no-render 跳过预览，或加 --no-handles 只生成滚筒。"
    ) == (
        "STL 文件已经写出，失败发生在其后的步骤（例如预览渲染或握把生成）；"
        "加 --no-render 跳过预览，或勾选“不生成配套握把”只生成滚筒。"
    )
    assert gui_terms("握把：未生成（--no-handles）") == "握把：未生成（“不生成配套握把”）"
