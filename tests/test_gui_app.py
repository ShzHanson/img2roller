"""Tests for the tkinter window body (img2roller.gui.app)."""

from __future__ import annotations

import os
import sys
import time
import tkinter as tk
from tkinter import ttk
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from img2roller.gui import find_icon, jobs
from img2roller.gui.app import App, NumberControl, clamp_size, draw_roller
from img2roller.gui.params import GuiParams, RADIUS_SLIDER

pytest.importorskip("tkinter")


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display for Tk: {exc}")
    r.withdraw()  # never leave a visible window on the desktop
    yield r
    r.destroy()


@pytest.fixture
def app(root):
    a = App(root)
    a.pack(fill="both", expand=True)
    yield a
    a.cleanup()


def _make_png(path: Path, width: int = 400, height: int = 200) -> Path:
    """White image with two solid black rectangles (simple ink for the mask)."""
    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)
    inset_w, inset_h = width // 10, height // 4
    draw.rectangle((inset_w, inset_h, width // 2 - inset_w, height - inset_h), fill="black")
    draw.rectangle((width // 2 + inset_w, inset_h, width - inset_w, height - inset_h), fill="black")
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path)
    return path


# --------------------------------------------------------------- stage A


def test_default_form_round_trips(app) -> None:
    params, errors = app.read_params()
    assert errors == []
    assert params == GuiParams()
    other = replace(
        GuiParams(),
        mode="outline",
        radius=33.25,
        length=120.0,
        repeat=3,
        size_mode="width",
        width_mm=80.0,
        invert=True,
        no_render=True,
        blur=1.5,
    )
    app.apply_params(other)
    assert app.read_params() == (other, [])


def test_number_control_syncs_slider_and_entry(app) -> None:
    ctl = app.radius_control
    assert isinstance(ctl, NumberControl)
    ctl.var.set("40")
    assert ctl.scale.get() == pytest.approx(40.0)
    assert app.read_params()[0].radius == 40.0
    ctl.var.set("abc")
    params, errors = app.read_params()
    assert any("半径" in message for message in errors)
    assert ctl.get() is None
    ctl.var.set(".")  # half-typed input must not raise
    assert ctl.get() is None
    assert app.read_params()[1]
    ctl.var.set("24.")  # a trailing dot IS valid for float(): 24.0
    assert ctl.get() == 24.0
    assert app.read_params()[1] == []
    ctl.var.set("24.485")
    assert ctl.var.get() == "24.485"
    assert (RADIUS_SLIDER[0] <= float(ctl.var.get()) <= RADIUS_SLIDER[1])


def test_draw_roller_scales_to_canvas(root) -> None:
    c = tk.Canvas(root, width=600, height=260)
    ids = draw_roller(c, 24.485, 78.0, 0.42, 60.0, 600, 260)
    x0, y0, x1, y1 = c.bbox(ids["outline"])
    assert 20 <= x0 and x1 <= 580
    # caption space is 90 px now (54 above, 36 below): 40 <= y0, y1 <= height - 45
    assert 40 <= y0 and y1 <= 215
    texts = [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text"]
    assert any("总长 78 mm" in t and "侧视图按比例" in t for t in texts)
    assert any("可印带 62 mm" in t and "图案高 60 mm" in t for t in texts)
    # an extreme aspect ratio must stay inside the canvas as a whole
    ids2 = draw_roller(c, 10.0, 300.0, 0.42, None, 600, 260)
    x0, y0, x1, y1 = c.bbox(ids2["outline"])
    assert 20 <= x0 and x1 <= 580
    # the caption must keep the reference radius unrounded (24.485, not 24.5)
    ids3 = draw_roller(c, 24.485, 78.0, 0.42, None, 600, 260)
    assert "半径 24.485 mm" in c.itemcget(ids3["caption_line1"], "text")


def test_no_image_status(app) -> None:
    assert app.status_text() == "请选择一张图片开始。"


# --------------------------------------------------------------- stage B


def test_preview_updates_readouts(app, tmp_path) -> None:
    png = _make_png(tmp_path / "sample.png", 400, 200)
    app.start()
    app.set_image(png)
    app.run_preview_now()
    text = app.readout_text()
    assert "印出尺寸" in text
    assert "半径 24.485 mm" in text
    assert "长 78 mm" in text
    assert "一圈 156.5 mm" in text
    assert "可印带 62.0 mm" in text
    assert "每像素" in text
    assert "预计约" in text
    assert app.print_preview_path() is not None
    assert app.print_preview_path().is_file()
    assert app.status_text().startswith("预览已更新")


def test_free_size_changes_follow_the_roller(app, tmp_path) -> None:
    png = _make_png(tmp_path / "sample.png", 400, 200)
    app.start()
    app.set_image(png)
    app.run_preview_now()
    p = app.read_params()[0]
    first = app.readout_text()
    app.apply_params(replace(p, radius=40.0, length=120.0))
    app.run_preview_now()
    second = app.readout_text()
    assert "半径 40 mm" in second
    assert "长 120 mm" in second
    assert "一圈 254.0 mm" in second
    assert "可印带 104.0 mm" in second
    assert first != second
    assert "半径 24.485 mm" in first
    app.apply_params(replace(p, radius=12.0, length=30.0))
    app.run_preview_now()
    third = app.readout_text()
    assert "半径 12 mm" in third and "长 30 mm" in third
    assert "可印带 14.0 mm" in third


def test_slider_drag_requests_a_preview(app, tmp_path) -> None:
    png = _make_png(tmp_path / "sample.png", 400, 200)
    app.start()
    app.set_image(png)
    app.run_preview_now()
    app.radius_control.var.set("50")  # simulates a slider drag writing the entry
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        app.update()
        time.sleep(0.02)
        if "半径 50 mm" in app.readout_text():
            break
    assert "半径 50 mm" in app.readout_text()
    assert app.radius_control.scale.get() == pytest.approx(50.0)


def test_cli_error_is_shown_in_status(app, tmp_path) -> None:
    png = _make_png(tmp_path / "sample.png", 400, 200)
    app.start()
    app.set_image(png)
    app.apply_params(replace(GuiParams(), size_mode="width", width_mm=400.0))
    outcome = app.run_preview_now()
    assert outcome is not None and outcome.exit_code == 2
    assert app.status_text().startswith("预览失败") and "图片太宽" in app.status_text()
    assert "--width-mm" not in app.status_text()  # CLI option names stay out of the window
    assert "“固定宽度”" in app.status_text()


def test_bad_number_is_reported_before_running(app, tmp_path) -> None:
    png = _make_png(tmp_path / "sample.png", 400, 200)
    app.start()
    app.set_image(png)
    app.radius_control.var.set("abc")
    assert app.run_preview_now() is None
    assert "参数有误" in app.status_text() and "半径" in app.status_text()
    assert app.preview_dir.joinpath("report.json").exists() is False


# --------------------------------------------------------------- stage C


@pytest.mark.skipif(jobs.blender_path() is None, reason="no Blender executable")
def test_generate_runs_the_full_pipeline(app, tmp_path) -> None:
    png = _make_png(tmp_path / "sample.png", 200, 100)
    app.start()
    app.set_image(png)
    app.out_var.set(str(tmp_path / "out"))
    assert app.progress.winfo_manager() == ""
    app.generate()
    assert app.generate_button.instate(["disabled"])
    assert app.progress.winfo_manager() == "pack"
    assert app.radius_control.entry.instate(["disabled"])
    app._wait_result("generate", 300)
    assert app.status_text().startswith("生成完成")
    out = app.last_out_dir()
    assert out is not None
    assert (out / "sample_roller.stl").stat().st_size > 0
    assert (out / "report.json").is_file()
    tabs = app.result_tabs()
    assert [t for t in tabs if t.startswith("渲染")] == ["渲染 1", "渲染 2", "渲染 3"]
    assert "报告" in tabs
    assert not app.generate_button.instate(["disabled"])
    assert not app.radius_control.entry.instate(["disabled"])
    assert app.progress.winfo_manager() == ""


def test_close_destroys_the_toplevel_and_cleans_up(tmp_path) -> None:
    """The window close button must quit the whole app, not just the frame."""
    try:
        r2 = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display for Tk: {exc}")
    r2.withdraw()
    try:
        a = App(r2, preview_dir=tmp_path / "img2roller_gui_y")
        a.preview_dir.mkdir()
        a.start()
        a.on_close()
        # probe (Python 3.14.7): Tk.destroy() leaves .tk set, but any Tcl call
        # then raises TclError ("application has been destroyed")
        with pytest.raises(tk.TclError):
            r2.winfo_exists()
        assert not a.preview_dir.exists()
    finally:
        try:
            r2.destroy()
        except tk.TclError:
            pass


def test_cleanup_never_touches_a_foreign_dir(root, tmp_path) -> None:
    keep = tmp_path / "my_own_preview"
    keep.mkdir()
    a = App(root, preview_dir=keep)
    a.cleanup()
    assert keep.exists()  # a caller-supplied dir of another name is never deleted


def test_build_root_constructs_the_window() -> None:
    from img2roller.gui import build_root

    root2, app2 = build_root()
    root2.withdraw()  # created visible; hide it immediately
    try:
        assert "img2roller" in root2.title()
        assert "印在纸上" in app2.result_tabs()
        assert "_on_root_configure" in root2.bind("<Configure>")
    finally:
        app2.cleanup()
        root2.destroy()


# ------------------------------------------------------- round 2 fixes


def test_inside_form_and_wheel_routing(app) -> None:
    """Wheel events scroll the form only when the pointer is over it."""
    in_form = ttk.Label(app._form_frame, text="form label")
    in_notebook = ttk.Label(app._notebook, text="notebook label")
    assert app._inside_form(in_form) is True
    assert app._inside_form(app._form_canvas) is True
    assert app._inside_form(in_notebook) is False

    class _FakeEvent:
        x_root = 10
        y_root = 10
        delta = -120

    event = _FakeEvent()
    app._form_canvas.configure(scrollregion=(0, 0, 380, 2000))
    app._form_canvas.yview_moveto(0.0)
    before = app._form_canvas.yview()
    app.winfo_containing = lambda x, y: in_form  # no real hit test while withdrawn
    assert app._on_any_wheel(event) == "break"
    assert app._form_canvas.yview() != before

    before2 = app._form_canvas.yview()
    app.winfo_containing = lambda x, y: in_notebook
    assert app._on_any_wheel(event) is None
    assert app._form_canvas.yview() == before2
    in_form.destroy()
    in_notebook.destroy()


def test_repeat_inf_is_reported(app) -> None:
    app.repeat_var.set("inf")  # int(float("inf")) raises OverflowError
    params, errors = app.read_params()  # must not raise
    assert errors


def test_stale_preview_marks_the_paper_tab(app, tmp_path) -> None:
    png = _make_png(tmp_path / "sample.png", 400, 200)
    app.start()
    app.set_image(png)
    app.run_preview_now()
    assert app.result_tabs()[0] == "印在纸上"
    app.size_mode_var.set("width")
    app.width_var.set("400")
    outcome = app.run_preview_now()
    assert outcome is not None and outcome.exit_code == 2
    assert app.result_tabs()[0] == "印在纸上 ⚠"
    assert "上一次成功" in app.warning_text()
    app.size_mode_var.set("fit")
    app.run_preview_now()
    assert app.result_tabs()[0] == "印在纸上"
    assert "上一次成功" not in app.warning_text()


def test_main_module_is_importable() -> None:
    import img2roller.gui.__main__ as m

    assert callable(m.main)  # never called here: main() opens a window


def test_status_wrap_uses_real_bar_occupancy(app) -> None:
    """The wrap reserve shrinks while the progress bar is hidden (P1)."""
    app._update_status_wrap(1200)
    idle = app._status_label.cget("wraplength")
    assert isinstance(idle, int) and idle >= 600
    app.progress.pack(side="left")
    app._update_status_wrap(1200)
    busy = app._status_label.cget("wraplength")
    assert isinstance(busy, int) and busy < idle
    app.progress.pack_forget()
    app._update_status_wrap(1200)
    assert app._status_label.cget("wraplength") == idle


# ------------------------------------------------------- round 4 fixes


def test_clamp_size_only_raises_the_floor() -> None:
    """Below-minimum sizes are raised; adequate sizes are left untouched."""
    assert clamp_size(766, 582, 1920, 1080) == (960, 680)
    assert clamp_size(1200, 860, 1920, 1080) == (1200, 860)
    assert clamp_size(960, 582, 1920, 1080) == (960, 680)
    assert clamp_size(600, 400, 800, 600) == (760, 480)


def test_find_icon_points_at_res_next_to_src(tmp_path) -> None:
    """The icon lives in res/ beside the src ancestor; absent file -> None."""
    ico = tmp_path / "res" / "img2roller.ico"
    ico.parent.mkdir()
    ico.write_bytes(b"\x00\x00\x01\x00")
    gui_dir = tmp_path / "src" / "img2roller" / "gui"
    gui_dir.mkdir(parents=True)
    start = gui_dir / "app.py"
    start.write_text("", encoding="utf-8")
    assert find_icon(start) == ico
    empty = tmp_path / "empty"
    (empty / "src" / "img2roller" / "gui").mkdir(parents=True)
    empty_start = empty / "src" / "img2roller" / "gui" / "app.py"
    empty_start.write_text("", encoding="utf-8")
    assert find_icon(empty_start) is None


def test_right_resize_wraps_the_readouts(app) -> None:
    """The three readout lines wrap to the real panel width (G4)."""
    assert len(app._readout_labels) == 3

    class _PanelEvent:
        width = 500
        widget = app._right_frame

    class _OtherEvent:
        width = 500
        widget = object()

    before = [label.cget("wraplength") for label in app._readout_labels]
    app._on_right_resize(_OtherEvent())  # not the panel: ignored
    assert [label.cget("wraplength") for label in app._readout_labels] == before
    app._on_right_resize(_PanelEvent())
    assert [label.cget("wraplength") for label in app._readout_labels] == [492, 492, 492]
    assert app._warning_label.cget("wraplength") == 492
