"""Tests for the tkinter window body (img2roller.gui.app)."""

from __future__ import annotations

import dataclasses
import os
import sys
import time
import tkinter as tk
from tkinter import ttk
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from img2roller.gui import find_icon, jobs, schematic
from img2roller.gui.app import App, ImageLabel, NumberControl, clamp_size, draw_roller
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
    # the two handles were built for this roller and the assembled preview rendered
    assert (out / "打印滚筒把1.stl").stat().st_size > 0
    assert (out / "打印滚筒把2.stl").stat().st_size > 0
    assert "装配预览" in tabs and tabs.index("装配预览") < tabs.index("报告")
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


# ---------------------------------------------------- handles (v0.3.0)


def _old_roller_coords(radius: float, length: float, relief: float, print_height, w: int, h: int):
    """Canvas outline of the bare roller exactly as draw_roller fitted it before
    the handles existed (roller-only box, same caption space)."""
    g = schematic.side_view(radius, length, relief, print_height)
    xs = [x for x, _y in g["outline"]]
    ys = [y for _x, y in g["outline"]]
    view = schematic.fit_view(min(xs), max(xs), min(ys), max(ys), w, h - 90, 24)
    view = dataclasses.replace(view, cy=view.cy + 54)
    return [c for x, y in g["outline"] for c in view.pt(x, y)]


def test_draw_roller_with_and_without_handles(root) -> None:
    """handles=True adds the two handle outlines above the roller; False = bare roller."""
    c = tk.Canvas(root, width=600, height=260)
    ids = draw_roller(c, 24.485, 78.0, 0.42, 60.0, 600, 260, handles=True)
    assert {"handle_male", "handle_female"} <= set(ids)
    assert len(c.find_all()) == 10  # outline, band, print, bore, axis, 3 captions, 2 handles
    male, female, outline = (c.coords(ids[k]) for k in ("handle_male", "handle_female", "outline"))
    assert len(male) == len(female) == 12  # six points each
    # the handles sit above the roller (canvas y grows downwards)
    assert max(male[1::2]) < min(outline[1::2])
    assert max(female[1::2]) < min(outline[1::2])
    # male on the right (+x), female on the left (-x), meeting at the mating plane x = 0
    assert min(male[0::2]) == max(female[0::2])
    assert max(male[0::2]) > max(outline[0::2]) and min(female[0::2]) < min(outline[0::2])
    assert min(male[0::2]) > min(outline[0::2]) and max(female[0::2]) < max(outline[0::2])
    # 带榫 in yellow, 带槽 in blue, like the assembled preview in the README
    assert c.itemcget(ids["handle_male"], "fill") == "#fbd38d"
    assert c.itemcget(ids["handle_male"], "outline") == "#b7791f"
    assert c.itemcget(ids["handle_female"], "fill") == "#90cdf4"
    assert c.itemcget(ids["handle_female"], "outline") == "#2b6cb0"
    assert float(c.itemcget(ids["handle_male"], "width")) == 2.0
    assert c.itemcget(ids["caption_bottom"], "text").endswith(" · 握把按本次尺寸配套")
    # the handles take part in the fit: everything stays inside the canvas, and
    # the handle tops keep clear of the two caption lines (54 px reserved above)
    x0, y0, x1, y1 = c.bbox("all")
    assert 0 <= x0 and x1 <= 600 and 0 <= y0 and y1 <= 260
    for key in ("handle_male", "handle_female"):
        hx0, hy0, hx1, hy1 = c.bbox(ids[key])
        assert 24 <= hx0 and hx1 <= 576 and 54 <= hy0 and hy1 <= 206
    drawn_with_handles = max(outline[1::2]) - min(outline[1::2])

    bare = draw_roller(c, 24.485, 78.0, 0.42, 60.0, 600, 260, handles=False)
    assert not ({"handle_male", "handle_female"} & set(bare))
    assert len(c.find_all()) == 8
    assert c.itemcget(bare["caption_bottom"], "text") == "总长 78 mm · 轴孔 Ø10 mm · 侧视图按比例"
    outline_bare = c.coords(bare["outline"])
    assert max(outline_bare[1::2]) - min(outline_bare[1::2]) > drawn_with_handles
    assert outline_bare == pytest.approx(_old_roller_coords(24.485, 78.0, 0.42, 60.0, 600, 260))

    # the keyword defaults to True: the plain call now fits the handles too
    default_ids = draw_roller(c, 24.485, 78.0, 0.42, None, 600, 260)
    assert {"handle_male", "handle_female"} <= set(default_ids)
    assert c.coords(default_ids["outline"]) != pytest.approx(
        _old_roller_coords(24.485, 78.0, 0.42, None, 600, 260)
    )


def test_handle_controls_round_trip(app) -> None:
    """握把配合 entry and 不生成配套握把 checkbox feed GuiParams and get refilled."""
    assert app.handle_fit_var.get() == "0.25"  # __init__ ran apply_params(GuiParams())
    assert app.no_handles_var.get() is False
    p, errors = app.read_params()
    assert errors == [] and p.handle_fit == 0.25 and p.no_handles is False
    assert "--no-handles" not in p.to_argv("x.png", "out")
    app.handle_fit_var.set("")  # blank = the default
    assert app.read_params() == (GuiParams(), [])
    app.handle_fit_var.set("0.4")
    assert app.read_params()[0].handle_fit == 0.4
    app.handle_fit_var.set("abc")
    params, errors = app.read_params()
    assert params.handle_fit == 0.25 and any("握把配合" in m for m in errors)
    app.handle_fit_var.set("0.4")
    app.no_handles_var.set(True)
    p, errors = app.read_params()
    assert errors == [] and p.no_handles is True
    assert "--no-handles" in p.to_argv("x.png", "out")
    wanted = replace(GuiParams(), handle_fit=0.6, no_handles=True)
    app.apply_params(wanted)
    assert app.handle_fit_var.get() == "0.6" and app.no_handles_var.get() is True
    assert app.read_params() == (wanted, [])
    app.apply_params(GuiParams())
    assert app.read_params() == (GuiParams(), [])
    # both belong to the form: frozen while a generate job runs, live again afterwards
    check = next(
        w
        for w in app._form_inputs
        if isinstance(w, ttk.Checkbutton) and w.cget("text") == "不生成配套握把"
    )
    assert app._handle_fit_entry in app._form_inputs
    app._set_form_enabled(False)
    assert app._handle_fit_entry.instate(["disabled"]) and check.instate(["disabled"])
    app._set_form_enabled(True)
    assert not app._handle_fit_entry.instate(["disabled"]) and not check.instate(["disabled"])


def test_handle_controls_request_a_preview(app) -> None:
    """Editing either handle control asks for a new preview like every other field."""
    app.start()
    for var, value in ((app.handle_fit_var, "0.3"), (app.no_handles_var, True)):
        if app._preview_after is not None:
            app.after_cancel(app._preview_after)
            app._preview_after = None
        var.set(value)
        assert app._preview_after is not None, type(var).__name__
    assert app.read_params()[0].handle_fit == 0.3
    assert app.read_params()[0].no_handles is True


def test_assembled_preview_tab_follows_the_file(root, tmp_path) -> None:
    """The 装配预览 page appears only when preview_assembled.png exists, before 报告."""
    preview_dir = tmp_path / "img2roller_gui_t"
    app = App(root, preview_dir=preview_dir)

    def outcome_for(name: str, files: dict[str, object]) -> jobs.RunOutcome:
        out = tmp_path / name
        out.mkdir()
        for rel, content in files.items():
            if isinstance(content, tuple):
                _make_png(out / rel, *content)
            else:
                (out / rel).write_text(content, encoding="utf-8")
        return jobs.RunOutcome(exit_code=0, stdout="", stderr="", out_dir=out)

    renders = {f"preview_roller_{i}.png": (40, 30) for i in (1, 2, 3)}
    # e.g. --no-render / --no-handles: no assembled preview, no such page
    app._show_results(outcome_for("out_a", {**renders, "report.txt": "img2roller 报告"}))
    assert app.result_tabs() == ["印在纸上", "滚筒尺寸", "渲染 1", "渲染 2", "渲染 3", "报告"]
    assert "装配预览" not in app._result_tabs
    # a later run with handles and rendering on: the page lands ahead of the existing 报告
    app._show_results(
        outcome_for(
            "out_b",
            {**renders, "report.txt": "报告 b", "preview_assembled.png": (40, 30)},
        )
    )
    tabs = app.result_tabs()
    assert tabs == ["印在纸上", "滚筒尺寸", "渲染 1", "渲染 2", "渲染 3", "装配预览", "报告"]
    page = app._result_tabs["装配预览"]
    assert isinstance(page, ImageLabel)
    assert page.source_path == tmp_path / "out_b" / "preview_assembled.png"
    # selection logic unchanged: the first render page is shown
    assert app._notebook.tab(app._notebook.select(), "text") == "渲染 1"

    # a fresh window whose run only produced the assembled preview (no roller renders)
    fresh = App(root, preview_dir=tmp_path / "img2roller_gui_f")
    fresh._show_results(
        outcome_for("out_c", {"report.txt": "报告 c", "preview_assembled.png": (40, 30)})
    )
    assert fresh.result_tabs() == ["印在纸上", "滚筒尺寸", "装配预览", "报告"]
    assert fresh._notebook.tab(fresh._notebook.select(), "text") == "报告"
    app.cleanup()
    fresh.cleanup()


def test_report_text_uses_the_ui_font(root, tmp_path) -> None:
    """The 报告 page's Text uses the window UI font, never the bare default."""
    import tkinter.font as tkfont

    preview_dir = tmp_path / "img2roller_gui_t"
    app = App(root, preview_dir=preview_dir)
    out = tmp_path / "out"
    out.mkdir()
    (out / "report.txt").write_text("img2roller 报告", encoding="utf-8")
    app._show_results(jobs.RunOutcome(exit_code=0, stdout="", stderr="", out_dir=out))
    # a bare Text gets TkFixedFont, whose Latin-only face makes Tk paint some
    # CJK lines one row off; the report must carry the window's own font
    font = app._report_text.cget("font")
    assert font != "TkFixedFont"
    assert font == str(tkfont.nametofont("TkDefaultFont"))
    assert tkfont.nametofont(font).actual() == tkfont.nametofont("TkDefaultFont").actual()
    app.cleanup()
