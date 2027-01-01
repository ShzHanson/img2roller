"""Tk window body for img2roller: a thin shell around the command line.

Every control writes into one :class:`img2roller.gui.params.GuiParams`; ONE
worker thread runs the existing ``img2roller.cli.main(argv)`` through
:mod:`img2roller.gui.jobs`, and the window refreshes itself from the
``report.json`` / PNG files that call produced.  The live preview reuses the
same argv with ``--mask-only`` into a private temp directory; the "生成"
button runs without it into the real output directory, so no mask or layout
logic is duplicated here.

Threading: Tk objects (widgets, StringVars) are only touched from the Tk main
thread.  The worker thread only calls ``jobs.run_cli`` and puts results into
a queue; the main thread polls that queue with ``root.after(80, ...)`` and
never blocks waiting for the worker.
"""
from __future__ import annotations

import dataclasses
import queue
import shutil
import tempfile
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk
from PIL import Image, ImageOps, ImageTk

from img2roller import __version__
from img2roller.gui import jobs, params as gui_params, schematic

#: help text shown under the mode combobox, keyed by mode value
_MODE_HINTS = {
    "dark": "深色像素上墨（最常用）",
    "not-bg": "与背景色不同的部分上墨",
    "color": "只上墨指定颜色",
    "outline": "只印轮廓线（线稿）",
}

#: the reference roller the default sizes come from, shown as a hint under
#: the roller controls
_ROLLER_HINT = (
    "参考滚筒：半径 24.485 mm、长 78 mm。半径决定一圈周长，长度决定可印带宽度。"
    "与参考值不同时，两端环槽尺寸随半径平移；配套的两个滚筒把按本次尺寸自动生成。"
)

#: notebook tab title of the paper preview plus its transient suffixes
_PAPER_TAB = "印在纸上"
_PREVIEW_RUNNING_SUFFIX = " *"
_PREVIEW_FAILED_SUFFIX = " ⚠"

#: warning line prepended when the parameters cannot produce a preview
_PREVIEW_FAILED_WARNING = "⚠ 当前参数无法生成预览，下面显示的仍是上一次成功的结果。"

#: notebook tab title of the assembled preview (roller + handles + pins)
_ASSEMBLED_TAB = "装配预览"

#: file name of the assembled preview in the output directory (mirrors cli.py)
_ASSEMBLED_PREVIEW = "preview_assembled.png"

#: fill / outline of the two handle outlines on the roller canvas: the male
#: half (带榫) in yellow, the female half (带槽) in blue, like the README picture
_HANDLE_STYLE = {
    "handle_male": ("male", "#fbd38d", "#b7791f"),
    "handle_female": ("female", "#90cdf4", "#2b6cb0"),
}

#: smallest usable window client size (mirrors build_root's minsize); the
#: system itself can shrink a window below minsize (lock screen, taskbar)
MIN_W = 960
MIN_H = 680


def clamp_size(width: int, height: int, screen_w: int, screen_h: int) -> tuple[int, int]:
    """Raise a window size to the minimum that still fits on the screen.

    The floor is min(minimum, screen - margin) per axis (margin: 40 wide,
    120 high), so a very small screen still shows something.  Sizes already
    at or above the floor are returned unchanged: never shrink the window.
    """
    floor_w = min(MIN_W, screen_w - 40)
    floor_h = min(MIN_H, screen_h - 120)
    return max(width, floor_w), max(height, floor_h)


def format_mm(value: float) -> str:
    """Millimetre text without trailing zeros: 24.485 -> "24.485", 78.0 -> "78"."""
    return f"{value:.3f}".rstrip("0").rstrip(".")


def fmt_mm(value: float) -> str:
    """One-decimal millimetre caption text: 78.0 -> "78", 78.2414 -> "78.2"."""
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _number(
    label: str, text: str, errors: list[str], fallback: float | None = None
) -> float | None:
    """One form entry text -> float; empty falls back, unparsable adds an error."""
    stripped = text.strip() if isinstance(text, str) else ""
    if stripped == "":
        return fallback
    try:
        return float(stripped)
    except ValueError:
        errors.append(f"「{label}」不是有效的数字：{text}")
        return None


class NumberControl(ttk.LabelFrame):
    """One row of slider + entry in millimetres; the entry text is the truth."""

    def __init__(
        self,
        master: tk.Misc,
        label: str,
        lo: float,
        hi: float,
        step: float,
        value: float,
        on_change: Callable[[], object],
    ) -> None:
        super().__init__(master, text=label, padding=(6, 3))
        self.label = label
        self._lo, self._hi, self._step = lo, hi, step
        self._on_change = on_change
        self._setting_scale = False  # guards against slider <-> var feedback loops
        self.var = tk.StringVar(value=format_mm(value))
        self.scale = ttk.Scale(self, from_=lo, to=hi, command=self._on_scale)
        self.entry = ttk.Entry(self, textvariable=self.var, width=8, justify="right")
        self.scale.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.entry.grid(row=0, column=1, sticky="e")
        self.columnconfigure(0, weight=1)
        self.var.trace_add("write", self._on_var)

    def _on_scale(self, text: str) -> None:
        """The user dragged the slider: snap to the step, then update the entry."""
        if self._setting_scale:
            return
        value = round(float(text) / self._step) * self._step
        self.var.set(format_mm(value))  # -> _on_var -> on_change

    def _on_var(self, *_args: object) -> None:
        """The entry (or the slider) changed the text; move the slider along."""
        try:
            value = float(self.var.get())
        except ValueError:
            return  # half-typed, e.g. "." or ""
        if self._lo <= value <= self._hi:
            self._setting_scale = True
            try:
                self.scale.set(value)
            finally:
                self._setting_scale = False
        self._on_change()

    def get(self) -> float | None:
        """The current value as float, or None while the text is not a number."""
        try:
            return float(self.var.get())
        except ValueError:
            return None

    def set_value(self, value: float) -> None:
        self.var.set(format_mm(value))


class ImageLabel(ttk.Label):
    """Shows one PIL image scaled to fit the widget; keeps the PhotoImage alive."""

    def __init__(self, master: tk.Misc, placeholder: str = "") -> None:
        super().__init__(master, text=placeholder, anchor="center")
        self._placeholder = placeholder
        self.source_path: Path | None = None
        self._source: Image.Image | None = None
        self._photo: ImageTk.PhotoImage | None = None
        self._size: tuple[int, int] | None = None
        self.bind("<Configure>", self._on_resize)

    def set_image(self, source: Path | str | Image.Image | None) -> None:
        """Show a file, a PIL image, or the placeholder text when None."""
        if source is None:
            self.source_path = None
            self._source = None
            self._photo = None
            self._size = None
            self.configure(image="", text=self._placeholder)
            return
        if isinstance(source, Image.Image):
            self.source_path = None
            img = source
        else:
            self.source_path = Path(source)
            img = Image.open(self.source_path).convert("RGB")
        self._source = img
        self._size = None  # force a re-render even at the same widget size
        self._render()

    def _on_resize(self, _event: object) -> None:
        self._render()

    def _render(self) -> None:
        """Re-scale the source image to the current widget size."""
        if self._source is None:
            return
        w, h = self.winfo_width(), self.winfo_height()
        if w < 40 or h < 40 or self._size == (w, h):
            return
        self._size = (w, h)
        img = ImageOps.contain(self._source, (w - 12, h - 12), Image.LANCZOS)
        self._photo = ImageTk.PhotoImage(img)
        self.configure(image=self._photo, text="")


def draw_roller(
    canvas: tk.Canvas,
    radius: float,
    length: float,
    relief_height: float,
    print_height: float | None,
    width: float | None = None,
    height: float | None = None,
    handles: bool = True,
) -> dict:
    """Draw a proportional roller side view; return the item ids per primitive.

    width / height default to the canvas size; below 80x60 (not shown yet)
    the canvas is cleared and an empty dict is returned.  With ``handles``
    (the default) the outline of the two handle halves that are built for
    this very roller is drawn above it -- the male half (带榫) on ``+x``, the
    female half (带槽) on ``-x``, ids ``handle_male`` / ``handle_female`` --
    and their points take part in the fit; the bottom caption then says so.
    ``handles=False`` draws exactly the bare roller as before.
    """
    if width is None:
        width = canvas.winfo_width()
    if height is None:
        height = canvas.winfo_height()
    canvas.delete("all")
    if width < 80 or height < 60:
        return {}
    g = schematic.side_view(radius, length, relief_height, print_height)
    outlines = [g["outline"]]
    if handles:
        outlines += [g["handles"]["male"], g["handles"]["female"]]
    xs = [x for poly in outlines for x, _y in poly]
    ys = [y for poly in outlines for _x, y in poly]
    room = height - 90  # caption space: 54 px above, 36 px below
    view = schematic.fit_view(min(xs), max(xs), min(ys), max(ys), width, room, 24)
    view = dataclasses.replace(view, cy=view.cy + 54)

    def rect(x0: float, r: float, x1: float, **kw: object) -> int:
        p0, p1 = view.pt(x0, r), view.pt(x1, -r)
        return canvas.create_rectangle(*p0, *p1, **kw)

    ids: dict = {}
    if handles:  # drawn before the roller outline (they never overlap: 2 mm gap)
        for key, (side, fill, outline) in _HANDLE_STYLE.items():
            ids[key] = canvas.create_polygon(
                [c for x, y in g["handles"][side] for c in view.pt(x, y)],
                fill=fill,
                outline=outline,
                width=2,
            )
    ids["outline"] = canvas.create_polygon(
        [c for x, y in g["outline"] for c in view.pt(x, y)],
        fill="#dde3ec",
        outline="#2d3748",
        width=2,
    )
    x0, x1, r = g["band"]
    ids["band"] = rect(x0, r, x1, fill="", outline="#1d4e89", width=2, dash=(5, 3))
    if g["print"] is not None:
        px0, px1, pr = g["print"]
        ids["print"] = rect(
            px0, pr, px1, fill="#1d4e89", stipple="gray25", outline="#1d4e89"
        )
    bx0, bx1, br = g["bore"]
    ids["bore"] = rect(bx0, br, bx1, fill="white", outline="#718096", dash=(2, 2))
    ids["axis"] = canvas.create_line(
        *view.pt(bx0 - 3, 0),
        *view.pt(bx1 + 3, 0),
        fill="#a0aec0",
        dash=(9, 4, 2, 4),
    )
    caption_line1 = (
        f"半径 {format_mm(radius)} mm · 长 {format_mm(length)} mm"
        f" · 直径 {g['diameter']:.1f} mm（含凸起）"
    )
    ids["caption_line1"] = canvas.create_text(view.cx, 16, text=caption_line1, fill="#1d4e89")
    caption_line2 = f"可印带 {fmt_mm(g['band_length'])} mm"
    if g["print"] is not None:
        caption_line2 += f"，图案高 {fmt_mm(print_height)} mm"
    ids["caption_line2"] = canvas.create_text(view.cx, 36, text=caption_line2, fill="#1d4e89")
    caption_bottom = f"总长 {fmt_mm(g['length'])} mm · 轴孔 Ø{2 * g['bore'][2]:g} mm · 侧视图按比例"
    if handles:
        caption_bottom += " · 握把按本次尺寸配套"
    ids["caption_bottom"] = canvas.create_text(
        view.cx, height - 16, text=caption_bottom, fill="#2d3748"
    )
    return ids


class App(ttk.Frame):
    """Main window: parameter form on the left, previews and readouts on the right."""

    def __init__(self, master: tk.Misc, *, preview_dir: Path | None = None) -> None:
        super().__init__(master, padding=8)
        if preview_dir is None:
            preview_dir = Path(tempfile.mkdtemp(prefix="img2roller_gui_"))
        self.preview_dir = Path(preview_dir)
        self.image_path: Path | None = None
        self._worker: threading.Thread | None = None
        self._jobs: queue.Queue = queue.Queue()
        self._results: queue.Queue = queue.Queue()
        self._busy = False
        self._preview_seq = 0
        self._preview_after: str | None = None
        self._poll_id: str | None = None
        self._restore_after: str | None = None  # pending minimum-size fixup
        self._handled: list[tuple[str, int, jobs.RunOutcome]] = []
        self._last_report: dict | None = None
        self._last_out_dir: Path | None = None
        self._form_inputs: list[tk.Widget] = []
        self._result_tabs: dict[str, tk.Widget] = {}
        self._report_text: tk.Text | None = None
        self._saved_states: dict[int, tuple[str, ...]] = {}
        self._build()
        self.apply_params(gui_params.GuiParams())

    # ------------------------------------------------------------- layout

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self._build_top()
        self._build_body()
        self._build_bottom()

    def _build_top(self) -> None:
        """Rows 0-2: image picker, output directory, one full-width hint line."""
        top = ttk.Frame(self)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)  # both entries eat the remaining width

        ttk.Label(top, text="图片：").grid(row=0, column=0, sticky="w")
        self.image_var = tk.StringVar(value="")
        image_entry = ttk.Entry(top, textvariable=self.image_var)
        image_entry.grid(row=0, column=1, sticky="ew", padx=(0, 6))
        image_entry.configure(state="readonly")  # the path comes from the picker
        self._pick_button = ttk.Button(top, text="选择图片…", command=self._choose_image)
        self._pick_button.grid(row=0, column=2)
        self.image_info_var = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.image_info_var, foreground="#4a5568").grid(
            row=0, column=3, sticky="w", padx=(8, 0)
        )

        ttk.Label(top, text="输出目录：").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.out_var = tk.StringVar(value="")
        out_entry = ttk.Entry(top, textvariable=self.out_var)
        out_entry.grid(row=1, column=1, sticky="ew", padx=(0, 6), pady=(4, 0))
        self._out_button = ttk.Button(top, text="更改…", command=self._choose_out_dir)
        self._out_button.grid(row=1, column=2, pady=(4, 0))

        self.blender_var = tk.StringVar(value="")
        if jobs.blender_path() is None:
            self.blender_var.set("Blender：未找到（只能预览，无法生成 STL）")
        else:
            self.blender_var.set("Blender：已找到")
        self._hint_var = tk.StringVar(value="")
        self._hint_label = ttk.Label(top, textvariable=self._hint_var, foreground="#4a5568")
        self._hint_label.grid(row=2, column=0, columnspan=4, sticky="ew", pady=(4, 0))
        self._update_hint()
        top.bind("<Configure>", self._on_top_resize)
        self._form_inputs.extend((self._pick_button, self._out_button))

    def _on_top_resize(self, event: object) -> None:
        """Let the hint line wrap over the full top-bar width."""
        self._hint_label.configure(wraplength=event.width)

    def _update_hint(self) -> None:
        """Refresh the one-line hint: default output directory + Blender state."""
        if self.image_path is not None:
            out_text = str(gui_params.default_out_dir(self.image_path))
        else:
            out_text = "选择图片后显示默认目录"
        self._hint_var.set(f"输出目录留空 = {out_text}　·　{self.blender_var.get()}")

    def _build_body(self) -> None:
        """Row 1: scrollable form on the left, notebook + readouts on the right.

        The two sides are plain grid columns (NOT a PanedWindow): a sash that
        the system once pushed to a few pixels never springs back on its own,
        while a weight-1 column always regains its share when the window grows.
        """
        body = ttk.Frame(self)
        body.grid(row=1, column=0, sticky="nsew", pady=8)
        body.rowconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)  # only the right side grows

        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew")
        self._form_canvas = tk.Canvas(
            left, width=380, highlightthickness=0, yscrollincrement=48
        )
        form_scroll = ttk.Scrollbar(left, orient="vertical", command=self._form_canvas.yview)
        self._form_canvas.configure(yscrollcommand=form_scroll.set)
        form = ttk.Frame(self._form_canvas, padding=(8, 4, 14, 8))
        self._form_frame = form
        self._form_window = self._form_canvas.create_window((0, 0), window=form, anchor="nw")
        form.bind(
            "<Configure>",
            lambda _e: self._form_canvas.configure(scrollregion=self._form_canvas.bbox("all")),
        )
        self._form_canvas.bind("<Configure>", self._on_form_canvas_resize)
        self._form_canvas.pack(side="left", fill="both", expand=True)
        form_scroll.pack(side="right", fill="y")
        self._build_form(form)

        # grid, never pack: the readout lines keep their requested height even
        # when the window is squeezed far below its minimum size
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew")
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)
        self._notebook = ttk.Notebook(right)
        self._notebook.grid(row=0, column=0, sticky="nsew")
        self._print_label = ImageLabel(self._notebook, placeholder="请先选择图片")
        self._notebook.add(self._print_label, text=_PAPER_TAB)
        self._result_tabs[_PAPER_TAB] = self._print_label
        self._roller_canvas = tk.Canvas(self._notebook, bg="white", highlightthickness=0)
        self._notebook.add(self._roller_canvas, text="滚筒尺寸")
        self._roller_canvas.bind("<Configure>", self._on_roller_resize)

        self._line1 = tk.StringVar(value="")
        self._line2 = tk.StringVar(value="")
        self._line3 = tk.StringVar(value="")
        self._readout_labels: list[tk.Label] = []
        for row, var in enumerate((self._line1, self._line2, self._line3), start=1):
            label = tk.Label(right, anchor="w", textvariable=var)
            label.grid(row=row, column=0, sticky="ew", pady=(4, 0))
            self._readout_labels.append(label)
        self._warning_var = tk.StringVar(value="请选择一张图片开始。")
        self._warning_label = tk.Label(
            right,
            anchor="nw",
            justify="left",
            fg="#9a3412",
            wraplength=600,
            textvariable=self._warning_var,
        )
        self._warning_label.grid(row=4, column=0, sticky="new", pady=(4, 0))
        self._right_frame = right
        right.bind("<Configure>", self._on_right_resize)

    def _on_right_resize(self, event: object) -> None:
        """Wrap the readouts by the panel's real width, so no line is cut off
        at the window's minimum size.  Only the panel's own Configure event
        counts; child widgets firing through bindtags must not re-trigger it."""
        if getattr(event, "widget", None) is not self._right_frame:
            return
        wrap = max(240, event.width - 8)
        for label in (*self._readout_labels, self._warning_label):
            label.configure(wraplength=wrap)

    def _build_bottom(self) -> None:
        """Row 2: generate bar and the log window."""
        bottom = ttk.Frame(self)
        bottom.grid(row=2, column=0, sticky="ew")
        bar = ttk.Frame(bottom)
        bar.pack(fill="x")
        ttk.Style(self).configure("Generate.TButton", padding=(18, 6))
        self.generate_button = ttk.Button(
            bar,
            text="生成 STL（调用 Blender）",
            style="Generate.TButton",
            command=self.generate,
        )
        self.generate_button.pack(side="left")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=160)
        # hidden while idle (winfo_manager() == ""); packed only during generate
        self._status_var = tk.StringVar(value="请选择一张图片开始。")
        self._status_label = tk.Label(
            bar, textvariable=self._status_var, anchor="w", fg="#1f2937"
        )
        self._open_button = ttk.Button(
            bar, text="打开输出目录", command=self.open_output_folder, state="disabled"
        )
        self._open_button.pack(side="right")  # packed first: the button stays visible
        self._status_label.pack(side="left", fill="x", expand=True)
        bar.bind("<Configure>", lambda _e: self._update_status_wrap())

        log_holder = ttk.Frame(bottom)
        log_holder.pack(fill="x", pady=(6, 0))
        self._log = tk.Text(
            log_holder, height=4, wrap="none", state="disabled", font="TkFixedFont"
        )
        log_scroll = ttk.Scrollbar(log_holder, orient="vertical", command=self._log.yview)
        self._log.configure(yscrollcommand=log_scroll.set)
        self._log.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

    def _update_status_wrap(self, width: float | None = None) -> None:
        """Wrap the status text by the space REALLY left on the bar.

        ``width`` defaults to the bar's current width.  The reserve counts
        the always-shown buttons plus the progress bar only while packed
        (pack_forget does not fire a Configure), each max(width, req) + 24.
        """
        if width is None:
            width = self._status_label.master.winfo_width()
        shown = [self.generate_button, self._open_button]
        if self.progress.winfo_manager():
            shown.append(self.progress)
        used = sum(max(w.winfo_width(), w.winfo_reqwidth()) + 24 for w in shown)
        self._status_label.configure(wraplength=max(260, width - used))

    # --------------------------------------------------------- form fields

    def _section(self, form: ttk.Frame, title: str) -> ttk.LabelFrame:
        frame = ttk.LabelFrame(form, text=title, padding=8)
        frame.pack(fill="x", pady=(0, 8))
        frame.columnconfigure(1, weight=1)
        return frame

    def _trace(
        self, var: tk.StringVar | tk.BooleanVar, sync: Callable[[], object] | None = None
    ) -> None:
        """Run ``sync`` (optional) and then request a preview whenever var changes."""
        if sync is not None:
            var.trace_add("write", lambda *_args: sync())
        var.trace_add("write", self.request_preview)

    def _build_form(self, form: ttk.Frame) -> None:
        self._build_roller_section(form)
        self._build_size_section(form)
        self._build_ink_section(form)
        self._build_cleanup_section(form)

    def _build_ink_section(self, form: ttk.Frame) -> None:
        """① 上墨方式: mode, threshold, colours, tolerance, blur, invert."""
        sec = self._section(form, "上墨方式")
        self.mode_var = tk.StringVar(value="dark")
        self.mode_box = ttk.Combobox(
            sec,
            textvariable=self.mode_var,
            values=("dark", "not-bg", "color", "outline"),
            state="readonly",
        )
        self.mode_box.grid(row=0, column=0, columnspan=2, sticky="ew", pady=2)
        self.mode_hint_var = tk.StringVar(value=_MODE_HINTS["dark"])
        ttk.Label(sec, textvariable=self.mode_hint_var, foreground="#4a5568").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, 6)
        )

        self.threshold_var = tk.StringVar(value="")
        self._threshold_entry = ttk.Entry(sec, textvariable=self.threshold_var)
        ttk.Label(sec, text="阈值（留空 = 自动）").grid(row=2, column=0, sticky="w", pady=2)
        self._threshold_entry.grid(row=2, column=1, sticky="ew", pady=2)

        self.bg_color_var = tk.StringVar(value="")
        self._bg_entry = ttk.Entry(sec, textvariable=self.bg_color_var)
        ttk.Label(sec, text="背景色 #rrggbb（留空 = 自动）").grid(row=3, column=0, sticky="w", pady=2)
        self._bg_entry.grid(row=3, column=1, sticky="ew", pady=2)

        self.ink_color_var = tk.StringVar(value="")
        self._ink_entry = ttk.Entry(sec, textvariable=self.ink_color_var)
        ttk.Label(sec, text="上墨颜色（十六进制，可多个，空格分隔）").grid(
            row=4, column=0, sticky="w", pady=2
        )
        self._ink_entry.grid(row=4, column=1, sticky="ew", pady=2)

        self.color_tol_var = tk.StringVar(value="")
        self._color_tol_entry = ttk.Entry(sec, textvariable=self.color_tol_var)
        ttk.Label(sec, text="颜色容差（0–255）").grid(row=5, column=0, sticky="w", pady=2)
        self._color_tol_entry.grid(row=5, column=1, sticky="ew", pady=2)

        self.blur_var = tk.StringVar(value="")
        self._blur_entry = ttk.Entry(sec, textvariable=self.blur_var)
        ttk.Label(sec, text="阈值前模糊 σ（0–100）").grid(row=6, column=0, sticky="w", pady=2)
        self._blur_entry.grid(row=6, column=1, sticky="ew", pady=2)

        self.invert_var = tk.BooleanVar(value=False)
        invert_check = ttk.Checkbutton(sec, text="反相（深底浅图）", variable=self.invert_var)
        invert_check.grid(row=7, column=0, columnspan=2, sticky="w", pady=2)

        self._form_inputs.extend((
            self.mode_box,
            self._threshold_entry,
            self._bg_entry,
            self._ink_entry,
            self._color_tol_entry,
            self._blur_entry,
            invert_check,
        ))
        self._trace(self.mode_var, sync=self._sync_modes)
        for var in (
            self.threshold_var,
            self.bg_color_var,
            self.ink_color_var,
            self.color_tol_var,
            self.blur_var,
            self.invert_var,
        ):
            self._trace(var)

    def _build_size_section(self, form: ttk.Frame) -> None:
        """② 印出尺寸: fit/width/height, repeat count, axial margin."""
        sec = self._section(form, "印出尺寸")
        self.size_mode_var = tk.StringVar(value="fit")
        fit_radio = ttk.Radiobutton(
            sec, text="适配滚筒（尽量放大）", variable=self.size_mode_var, value="fit"
        )
        fit_radio.grid(row=0, column=0, columnspan=2, sticky="w", pady=2)
        width_radio = ttk.Radiobutton(
            sec, text="固定宽度", variable=self.size_mode_var, value="width"
        )
        width_radio.grid(row=1, column=0, sticky="w", pady=2)
        self.width_var = tk.StringVar(value="")
        self._width_entry = ttk.Entry(sec, textvariable=self.width_var, width=10)
        self._width_entry.grid(row=1, column=1, sticky="ew", padx=(6, 0), pady=2)
        height_radio = ttk.Radiobutton(
            sec, text="固定高度", variable=self.size_mode_var, value="height"
        )
        height_radio.grid(row=2, column=0, sticky="w", pady=2)
        self.height_var = tk.StringVar(value="")
        self._height_entry = ttk.Entry(sec, textvariable=self.height_var, width=10)
        self._height_entry.grid(row=2, column=1, sticky="ew", padx=(6, 0), pady=2)

        self.repeat_var = tk.StringVar(value="")
        self._repeat_entry = ttk.Entry(sec, textvariable=self.repeat_var, width=10)
        ttk.Label(sec, text="绕圈份数（1–1000）").grid(row=3, column=0, sticky="w", pady=2)
        self._repeat_entry.grid(row=3, column=1, sticky="ew", pady=2)

        self.margin_var = tk.StringVar(value="")
        self._margin_entry = ttk.Entry(sec, textvariable=self.margin_var, width=10)
        ttk.Label(sec, text="轴向边距 mm").grid(row=4, column=0, sticky="w", pady=2)
        self._margin_entry.grid(row=4, column=1, sticky="ew", pady=2)

        self._form_inputs.extend((
            fit_radio,
            width_radio,
            self._width_entry,
            height_radio,
            self._height_entry,
            self._repeat_entry,
            self._margin_entry,
        ))
        self._trace(self.size_mode_var, sync=self._sync_modes)
        for var in (self.width_var, self.height_var, self.repeat_var, self.margin_var):
            self._trace(var)

    def _build_roller_section(self, form: ttk.Frame) -> None:
        """③ 滚筒: the two free-size sliders, relief height, handle fit, auto-body."""
        sec = self._section(form, "滚筒")
        sec.columnconfigure(0, weight=1)
        defaults = gui_params.GuiParams()
        self.radius_control = NumberControl(
            sec, "半径 mm", *gui_params.RADIUS_SLIDER, defaults.radius, self.request_preview
        )
        self.radius_control.grid(row=0, column=0, columnspan=2, sticky="ew", pady=2)
        self.length_control = NumberControl(
            sec, "长度 mm", *gui_params.LENGTH_SLIDER, defaults.length, self.request_preview
        )
        self.length_control.grid(row=1, column=0, columnspan=2, sticky="ew", pady=2)

        self.relief_var = tk.StringVar(value="")
        self._relief_entry = ttk.Entry(sec, textvariable=self.relief_var, width=10)
        ttk.Label(sec, text="凸起高 mm").grid(row=2, column=0, sticky="w", pady=2)
        self._relief_entry.grid(row=2, column=1, sticky="e", pady=2)

        self.handle_fit_var = tk.StringVar(value="")
        self._handle_fit_entry = ttk.Entry(sec, textvariable=self.handle_fit_var, width=10)
        ttk.Label(sec, text="握把配合 mm（留空 = 0.25）").grid(row=3, column=0, sticky="w", pady=2)
        self._handle_fit_entry.grid(row=3, column=1, sticky="e", pady=2)

        self.no_handles_var = tk.BooleanVar(value=False)
        no_handles_check = ttk.Checkbutton(
            sec, text="不生成配套握把", variable=self.no_handles_var
        )
        no_handles_check.grid(row=4, column=0, columnspan=2, sticky="w", pady=2)

        self.auto_body_var = tk.BooleanVar(value=False)
        auto_check = ttk.Checkbutton(
            sec, text="放不下时自动加大滚筒", variable=self.auto_body_var
        )
        auto_check.grid(row=5, column=0, columnspan=2, sticky="w", pady=2)
        tk.Label(
            sec, text=_ROLLER_HINT, fg="#4a5568", wraplength=340, justify="left"
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))

        self._form_inputs.extend((
            self.radius_control.scale,
            self.radius_control.entry,
            self.length_control.scale,
            self.length_control.entry,
            self._relief_entry,
            self._handle_fit_entry,
            no_handles_check,
            auto_check,
        ))
        for var in (self.relief_var, self.handle_fit_var, self.no_handles_var, self.auto_body_var):
            self._trace(var)

    def _build_cleanup_section(self, form: ttk.Frame) -> None:
        """④ 清理与运行: morphological cleanup, orientation, Blender options."""
        sec = self._section(form, "清理与运行")

        self.dilate_var = tk.StringVar(value="")
        dilate_entry = ttk.Entry(sec, textvariable=self.dilate_var, width=10)
        ttk.Label(sec, text="加粗 mm").grid(row=0, column=0, sticky="w", pady=2)
        dilate_entry.grid(row=0, column=1, sticky="ew", pady=2)

        self.erode_var = tk.StringVar(value="")
        erode_entry = ttk.Entry(sec, textvariable=self.erode_var, width=10)
        ttk.Label(sec, text="变细 mm").grid(row=1, column=0, sticky="w", pady=2)
        erode_entry.grid(row=1, column=1, sticky="ew", pady=2)

        self.min_line_var = tk.StringVar(value="")
        min_line_entry = ttk.Entry(sec, textvariable=self.min_line_var, width=10)
        ttk.Label(sec, text="最细线宽 mm（留空 = 默认）").grid(row=2, column=0, sticky="w", pady=2)
        min_line_entry.grid(row=2, column=1, sticky="ew", pady=2)

        self.min_island_var = tk.StringVar(value="")
        min_island_entry = ttk.Entry(sec, textvariable=self.min_island_var, width=10)
        ttk.Label(sec, text="碎点面积 mm²").grid(row=3, column=0, sticky="w", pady=2)
        min_island_entry.grid(row=3, column=1, sticky="ew", pady=2)

        self.orientation_var = tk.StringVar(value="upright")
        self.orientation_box = ttk.Combobox(
            sec,
            textvariable=self.orientation_var,
            values=("upright", "flat"),
            state="readonly",
            width=10,
        )
        ttk.Label(sec, text="姿态（upright / flat）").grid(row=4, column=0, sticky="w", pady=2)
        self.orientation_box.grid(row=4, column=1, sticky="ew", pady=2)

        self.no_blend_var = tk.BooleanVar(value=False)
        no_blend_check = ttk.Checkbutton(sec, text="不保存 .blend", variable=self.no_blend_var)
        no_blend_check.grid(row=5, column=0, columnspan=2, sticky="w", pady=2)
        self.no_render_var = tk.BooleanVar(value=False)
        no_render_check = ttk.Checkbutton(
            sec, text="不渲染滚筒预览图", variable=self.no_render_var
        )
        no_render_check.grid(row=6, column=0, columnspan=2, sticky="w", pady=2)

        self.blender_path_var = tk.StringVar(value="")
        blender_entry = ttk.Entry(sec, textvariable=self.blender_path_var)
        ttk.Label(sec, text="blender.exe 路径（留空 = 自动查找）").grid(
            row=7, column=0, sticky="w", pady=2
        )
        blender_entry.grid(row=7, column=1, sticky="ew", pady=2)

        self.ink_rgb_var = tk.StringVar(value="")
        ink_rgb_entry = ttk.Entry(sec, textvariable=self.ink_rgb_var)
        ttk.Label(sec, text="油墨颜色 R,G,B").grid(row=8, column=0, sticky="w", pady=2)
        ink_rgb_entry.grid(row=8, column=1, sticky="ew", pady=2)

        self._form_inputs.extend((
            dilate_entry,
            erode_entry,
            min_line_entry,
            min_island_entry,
            self.orientation_box,
            no_blend_check,
            no_render_check,
            blender_entry,
            ink_rgb_entry,
        ))
        for var in (
            self.dilate_var,
            self.erode_var,
            self.min_line_var,
            self.min_island_var,
            self.orientation_var,
            self.no_blend_var,
            self.no_render_var,
            self.blender_path_var,
            self.ink_rgb_var,
        ):
            self._trace(var)

    # ------------------------------------------------- canvas interactions

    def _on_form_canvas_resize(self, event: object) -> None:
        """Keep the embedded form frame as wide as the scroll canvas."""
        self._form_canvas.itemconfigure(self._form_window, width=event.width)

    def _on_any_wheel(self, event: tk.Event) -> str | None:
        """Route the global wheel event: only the form area scrolls the form.

        Bound once via bind_all() in start(); returns "break" while the
        pointer is inside the form area, None elsewhere (the log Text then
        keeps its own class binding).
        """
        widget = self.winfo_containing(event.x_root, event.y_root)
        if widget is not None and self._inside_form(widget):
            self._form_canvas.yview_scroll(int(-event.delta / 120), "units")
            return "break"
        return None

    def _inside_form(self, widget: object) -> bool:
        """True when the widget under the pointer belongs to the form area."""
        targets = (self._form_canvas, self._form_frame)
        current = widget
        while current is not None:
            if any(current is t or str(current) == str(t) for t in targets):
                return True
            current = getattr(current, "master", None)
        return False
    def _on_roller_resize(self, _event: object) -> None:
        """The roller canvas resized: redraw the last report, if any."""
        if self._last_report is not None:
            self._draw_roller_from_report(self._last_report["body"], self._last_report["layout"])

    def _draw_roller_from_report(self, body: dict, lay: dict) -> None:
        draw_roller(
            self._roller_canvas,
            body["radius"],
            body["length"],
            body["relief_height"],
            lay.get("print_height_mm"),
            handles=not self.no_handles_var.get(),
        )

    # -------------------------------------------------- window size guard

    def _on_root_configure(self, event: object) -> None:
        """The toplevel was resized below the minimum (systems do that, e.g.
        after a lock screen): schedule ONE debounced restore instead of
        fighting the window manager on every Configure event."""
        top = self.winfo_toplevel()
        if event.widget is not top or self._restore_after is not None:
            return
        if top.winfo_width() < MIN_W or top.winfo_height() < MIN_H:
            self._restore_after = self.after(250, self._restore_min_size)

    def _restore_min_size(self) -> None:
        """Grow the toplevel back to at least clamp_size(...); never shrink."""
        self._restore_after = None
        top = self.winfo_toplevel()
        w, h = clamp_size(
            top.winfo_width(),
            top.winfo_height(),
            top.winfo_screenwidth(),
            top.winfo_screenheight(),
        )
        if w > top.winfo_width() or h > top.winfo_height():
            top.geometry(f"{w}x{h}")  # no +x+y: keep the user's window corner

    # ------------------------------------------------------------ choosers

    def _choose_image(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="选择图片",
            filetypes=[
                ("图片", "*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff"),
                ("所有文件", "*.*"),
            ],
        )
        if path:
            self.set_image(Path(path))

    def _choose_out_dir(self) -> None:
        path = filedialog.askdirectory(parent=self, title="选择输出目录")
        if path:
            self.out_var.set(path)

    # ------------------------------------------------------- params bridge

    def read_params(self) -> tuple[gui_params.GuiParams, list[str]]:
        """Collect every control into a GuiParams plus Chinese error lines."""
        errors: list[str] = []
        defaults = gui_params.GuiParams()
        p = gui_params.GuiParams()
        p.mode = self.mode_var.get()
        p.threshold = _number("阈值", self.threshold_var.get(), errors)
        p.bg_color = self.bg_color_var.get()
        p.ink_color = self.ink_color_var.get()
        tol = _number("颜色容差", self.color_tol_var.get(), errors, fallback=defaults.color_tol)
        p.color_tol = defaults.color_tol if tol is None else tol
        p.invert = self.invert_var.get()
        blur = _number("模糊 σ", self.blur_var.get(), errors, fallback=defaults.blur)
        p.blur = defaults.blur if blur is None else blur
        dilate = _number("加粗", self.dilate_var.get(), errors, fallback=defaults.dilate_mm)
        p.dilate_mm = defaults.dilate_mm if dilate is None else dilate
        erode = _number("变细", self.erode_var.get(), errors, fallback=defaults.erode_mm)
        p.erode_mm = defaults.erode_mm if erode is None else erode
        p.min_line_mm = _number("最细线宽", self.min_line_var.get(), errors)  # None = 默认
        island = _number(
            "碎点面积", self.min_island_var.get(), errors, fallback=defaults.min_island_mm2
        )
        p.min_island_mm2 = defaults.min_island_mm2 if island is None else island
        p.size_mode = self.size_mode_var.get()
        p.width_mm = _number("印出宽度", self.width_var.get(), errors)
        p.height_mm = _number("印出高度", self.height_var.get(), errors)
        if p.size_mode == "width" and p.width_mm is None:
            errors.append("选择按宽度定尺寸时，请填写印出宽度 width_mm")
        if p.size_mode == "height" and p.height_mm is None:
            errors.append("选择按高度定尺寸时，请填写印出高度 height_mm")
        try:
            p.repeat = int(float(self.repeat_var.get().strip()))
        except (ValueError, OverflowError):
            errors.append(f"「绕圈份数」不是有效的数字：{self.repeat_var.get()}")
            p.repeat = defaults.repeat
        margin = _number("轴向边距", self.margin_var.get(), errors, fallback=defaults.margin_mm)
        p.margin_mm = defaults.margin_mm if margin is None else margin
        relief = _number("凸起高", self.relief_var.get(), errors, fallback=defaults.relief_height)
        p.relief_height = defaults.relief_height if relief is None else relief
        handle_fit = _number(
            "握把配合", self.handle_fit_var.get(), errors, fallback=defaults.handle_fit
        )
        p.handle_fit = defaults.handle_fit if handle_fit is None else handle_fit
        p.no_handles = self.no_handles_var.get()
        p.auto_body = self.auto_body_var.get()
        radius = self.radius_control.get()
        if radius is None:
            errors.append(f"「{self.radius_control.label}」不是有效的数字：{self.radius_control.var.get()}")
            p.radius = defaults.radius
        else:
            p.radius = radius
        length = self.length_control.get()
        if length is None:
            errors.append(f"「{self.length_control.label}」不是有效的数字：{self.length_control.var.get()}")
            p.length = defaults.length
        else:
            p.length = length
        p.orientation = self.orientation_var.get()
        p.no_blend = self.no_blend_var.get()
        p.no_render = self.no_render_var.get()
        p.blender = self.blender_path_var.get()
        p.ink_rgb = self.ink_rgb_var.get()
        return p, errors

    def apply_params(self, p: gui_params.GuiParams) -> None:
        """Write a GuiParams object back into every control of the form."""
        self.mode_var.set(p.mode)
        self.threshold_var.set("" if p.threshold is None else repr(float(p.threshold)))
        self.bg_color_var.set(p.bg_color)
        self.ink_color_var.set(p.ink_color)
        self.color_tol_var.set(repr(float(p.color_tol)))
        self.invert_var.set(bool(p.invert))
        self.blur_var.set(repr(float(p.blur)))
        self.dilate_var.set(repr(float(p.dilate_mm)))
        self.erode_var.set(repr(float(p.erode_mm)))
        self.min_line_var.set("" if p.min_line_mm is None else repr(float(p.min_line_mm)))
        self.min_island_var.set(repr(float(p.min_island_mm2)))
        self.size_mode_var.set(p.size_mode)
        self.width_var.set("" if p.width_mm is None else repr(float(p.width_mm)))
        self.height_var.set("" if p.height_mm is None else repr(float(p.height_mm)))
        self.repeat_var.set(str(int(p.repeat)))
        self.margin_var.set(repr(float(p.margin_mm)))
        self.relief_var.set(repr(float(p.relief_height)))
        self.handle_fit_var.set(repr(float(p.handle_fit)))
        self.no_handles_var.set(bool(p.no_handles))
        self.auto_body_var.set(bool(p.auto_body))
        self.radius_control.set_value(p.radius)
        self.length_control.set_value(p.length)
        self.orientation_var.set(p.orientation)
        self.no_blend_var.set(bool(p.no_blend))
        self.no_render_var.set(bool(p.no_render))
        self.blender_path_var.set(p.blender)
        self.ink_rgb_var.set(p.ink_rgb)
        self._sync_modes()

    def _sync_modes(self) -> None:
        """Enable only the entries that matter for the chosen mode / size mode."""
        mode = self.mode_var.get()
        self.mode_hint_var.set(_MODE_HINTS.get(mode, ""))
        self._threshold_entry.state(["!disabled"] if mode == "dark" else ["disabled"])
        self._bg_entry.state(["!disabled"] if mode == "not-bg" else ["disabled"])
        self._ink_entry.state(["!disabled"] if mode == "color" else ["disabled"])
        size_mode = self.size_mode_var.get()
        self._width_entry.state(["!disabled"] if size_mode == "width" else ["disabled"])
        self._height_entry.state(["!disabled"] if size_mode == "height" else ["disabled"])

    def set_image(self, path: Path) -> None:
        """Remember the image, refresh the header, and ask for a preview."""
        self.image_path = Path(path)
        self.image_var.set(str(self.image_path))
        with Image.open(self.image_path) as im:
            w, h = im.size
        self.image_info_var.set(f"{w} × {h} px")
        self._update_hint()
        self._notebook.select(self._print_label)
        self.request_preview()

    # ------------------------------------------------------ preview engine

    def request_preview(self, *_args: object) -> None:
        """Debounce: (re)schedule one masked preview 250 ms after the last change."""
        if self._worker is None or self._busy:
            return
        if self._preview_after is not None:
            self.after_cancel(self._preview_after)
            self._preview_after = None
        self._preview_after = self.after(250, self._start_preview)

    def _start_preview(self) -> bool:
        """Submit one --mask-only run into the private preview directory."""
        self._preview_after = None
        if self.image_path is None:
            return False
        params, errors = self.read_params()
        if errors:
            self._mark_preview_failed()
            self.status("参数有误：" + "；".join(errors), error=True)
            return False
        try:
            argv = params.to_argv(self.image_path, self.preview_dir, mask_only=True)
        except ValueError as exc:
            self._mark_preview_failed()
            self.status(f"参数有误：{exc}", error=True)
            return False
        self._preview_seq += 1
        self._jobs.put((
            "preview", self._preview_seq, argv, str(self.preview_dir)
        ))
        self._notebook.tab(self._print_label, text=_PAPER_TAB + _PREVIEW_RUNNING_SUFFIX)
        self.status("正在计算预览…")
        return True

    # ------------------------------------------------------ worker thread

    def start(self) -> None:
        """Start the single worker thread and the result poller (idempotent)."""
        if self._worker is not None:
            return
        self._worker = threading.Thread(
            target=self._worker_loop, name="img2roller-gui-worker", daemon=True
        )
        self._worker.start()
        self.bind_all("<MouseWheel>", self._on_any_wheel)
        self._poll_id = self.after(80, self._poll)
        self._sync_modes()
        self.request_preview()

    def _worker_loop(self) -> None:
        """ONLY runs jobs.run_cli; never touches any widget or StringVar.

        Anything escaping jobs.run_cli (it already converts BaseException
        itself) becomes a synthetic failed outcome; no widget code runs here.
        """
        while True:
            job = self._jobs.get()
            if job is None:
                return
            kind, seq, argv, out_dir = job
            try:
                outcome = jobs.run_cli(argv, Path(out_dir))
            except BaseException:  # the GUI must survive anything
                outcome = jobs.RunOutcome(
                    exit_code=4, stdout="", stderr=traceback.format_exc()
                )
            self._results.put((kind, seq, outcome))

    def _poll(self) -> None:
        """Drain every finished result, then reschedule the next poll."""
        self._poll_id = None
        while True:
            try:
                kind, seq, outcome = self._results.get_nowait()
            except queue.Empty:
                break
            self._handle_result(kind, seq, outcome)
        self._poll_id = self.after(80, self._poll)

    def _handle_result(self, kind: str, seq: int, outcome: jobs.RunOutcome) -> None:
        """Apply one result on the Tk thread; drop results that went stale."""
        if kind == "preview":
            if self._busy or seq != self._preview_seq:
                return  # stale: a generate took over, or a newer preview superseded it
            self._apply_outcome(outcome, final=False)
            self._handled.append((kind, seq, outcome))
        elif kind == "generate":
            self._busy = False
            self.progress.stop()
            self.progress.pack_forget()
            self._update_status_wrap()
            self._set_form_enabled(True)
            self.generate_button.state(["!disabled"])
            self._apply_outcome(outcome, final=True)
            self._handled.append((kind, seq, outcome))

    def _apply_outcome(self, outcome: jobs.RunOutcome, *, final: bool) -> None:
        """Refresh readouts, paper preview and schematic from one outcome."""
        if outcome.report is None:
            prefix = "生成失败：" if final else "预览失败："
            self.status(prefix + jobs.gui_terms(outcome.main_error()), error=True)
            if final:
                self.log(outcome.stderr or outcome.stdout)
            else:
                self._mark_preview_failed()
            return
        self._show_readouts(outcome)
        self._notebook.tab(self._print_label, text=_PAPER_TAB)  # drop the * / ⚠ marker
        path = jobs.preview_image(outcome)
        if path is not None:
            self._print_label.set_image(path)
        report = outcome.report
        self._last_report = report
        self._draw_roller_from_report(report["body"], report["layout"])
        if final:
            self._show_results(outcome)
            self.status(f"生成完成，用时 {outcome.seconds:.0f} s。输出目录：{outcome.out_dir}")
            self._open_button.state(["!disabled"])
            self.log(outcome.stdout)
        else:
            self.status(f"预览已更新（{outcome.seconds:.1f} s）")

    def _mark_preview_failed(self) -> None:
        """Mark the paper tab stale; keep the last successful preview visible."""
        self._notebook.tab(self._print_label, text=_PAPER_TAB + _PREVIEW_FAILED_SUFFIX)
        current = self._warning_var.get()
        if not current.startswith("⚠"):
            self._warning_var.set(_PREVIEW_FAILED_WARNING + "\n" + current)

    def _show_readouts(self, outcome: jobs.RunOutcome) -> None:
        """Fill the three readout lines and the warning label from the report."""
        report = outcome.report or {}
        body, lay, mask = report["body"], report["layout"], report["mask"]
        used = self.read_params()[0]
        radius_used = used.radius if isinstance(used.radius, (int, float)) else body["radius"]
        length_used = used.length if isinstance(used.length, (int, float)) else body["length"]
        grown = abs(body["radius"] - radius_used) > 1e-6 or abs(body["length"] - length_used) > 1e-6
        self._line1.set(
            f"印出尺寸：{lay['print_width_mm']:.1f} × {lay['print_height_mm']:.1f} mm"
            f"（每像素 {lay['mm_per_px']:.3f} mm），绕圈 {lay['repeat']} 份"
        )
        self._line2.set(
            f"滚筒：半径 {body['radius']:g} mm，长 {body['length']:g} mm，"
            f"一圈 {body['circumference']:.1f} mm，可印带 {body['band_length']:.1f} mm，"
            f"凸起高 {body['relief_height']:g} mm" + ("（放不下，已自动加大）" if grown else "")
        )
        tris = jobs.estimate_triangles(outcome)
        tri = f"，预计约 {tris / 10000:.0f} 万个三角面" if tris is not None else ""
        self._line3.set(
            f"表面画布：{lay['canvas_w']} × {lay['canvas_h']} px，"
            f"油墨占比 {mask['coverage']:.1%}，连通域 {mask['components']} 个{tri}"
        )
        self._warning_var.set("\n".join(jobs.gui_terms(w) for w in report["warnings"]))

    # --------------------------------------------- test helpers (syncing)

    def run_preview_now(self, timeout: float = 120.0) -> jobs.RunOutcome | None:
        """Test helper: submit a preview and block the Tk thread until done."""
        if self._preview_after is not None:
            self.after_cancel(self._preview_after)
            self._preview_after = None
        if not self._start_preview():
            return None
        return self._wait_result("preview", timeout)

    def _wait_result(self, kind: str, timeout: float) -> jobs.RunOutcome:
        """Pump Tk events until the next applied result of ``kind`` arrives."""
        before = len(self._handled)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.update()  # lets _poll and the debounce fire
            time.sleep(0.01)
            if len(self._handled) > before and self._handled[-1][0] == kind:
                return self._handled[-1][2]

        raise AssertionError(
            f"{kind} did not finish within {timeout} s; status: {self.status_text()}"
        )

    def print_preview_path(self) -> Path | None:
        """Path shown on the paper preview tab right now."""
        return self._print_label.source_path

    # ------------------------------------------------------- status / log

    def status(self, text: str, *, error: bool = False) -> None:
        self._status_var.set(text)
        self._status_label.configure(fg="#b91c1c" if error else "#1f2937")

    def status_text(self) -> str:
        return self._status_var.get()

    def readout_text(self) -> str:
        return "\n".join((self._line1.get(), self._line2.get(), self._line3.get()))

    def warning_text(self) -> str:
        return self._warning_var.get()

    def log(self, text: str) -> None:
        """Append lines to the read-only log, keeping at most the newest 500."""
        lines = text.splitlines() if text else []
        if not lines:
            return
        self._log.configure(state="normal")
        for line in lines:
            self._log.insert("end", line + "\n")
        count = int(self._log.index("end-1c").split(".")[0])
        if count > 500:
            self._log.delete("1.0", f"{count - 500}.0")
        self._log.configure(state="disabled")
        self._log.see("end")

    def log_text(self) -> str:
        return self._log.get("1.0", "end-1c")

    # ------------------------------------------------------------- generate

    def generate(self) -> None:
        """Run the full pipeline (no --mask-only) into the real output dir."""
        if self._busy:
            return
        if self.image_path is None:
            self.status("请先选择图片。", error=True)
            return
        params, errors = self.read_params()
        if errors:
            self.status("参数有误：" + "；".join(errors), error=True)
            return
        out_text = self.out_var.get().strip()
        out_dir = (
            Path(out_text).expanduser()
            if out_text
            else gui_params.default_out_dir(self.image_path)
        )
        try:
            argv = params.to_argv(self.image_path, out_dir)
        except ValueError as exc:
            self.status(f"参数有误：{exc}", error=True)
            return
        if self._preview_after is not None:
            self.after_cancel(self._preview_after)
            self._preview_after = None
        self._preview_seq += 1  # any in-flight preview result is now stale
        self._busy = True
        self._set_form_enabled(False)
        self.generate_button.state(["disabled"])
        self._last_out_dir = out_dir
        self._jobs.put(("generate", 0, argv, str(out_dir)))
        self.progress.pack(before=self._status_label)
        self._update_status_wrap()  # the bar lost the progress-bar reserve
        self.progress.start(12)
        self.status("正在生成：调用 Blender 建模，可能需要一两分钟…")
        self.log("python -m img2roller " + " ".join(argv))

    def generate_now(self, timeout: float = 300.0) -> jobs.RunOutcome:
        """Test helper: run generate and block the Tk thread until done."""
        self.generate()
        return self._wait_result("generate", timeout)

    def last_out_dir(self) -> Path | None:
        """Output directory of the most recent generate run (None before)."""
        return self._last_out_dir

    def open_output_folder(self) -> None:
        """Open the last output directory in the desktop file manager."""
        if self._last_out_dir is not None and self._last_out_dir.exists():
            jobs.open_folder(self._last_out_dir)

    def _set_form_enabled(self, enabled: bool) -> None:
        """Freeze / unfreeze every form input while a generate job runs."""
        if enabled:
            for widget in self._form_inputs:
                saved = self._saved_states.get(id(widget), ())
                # a bare state(saved) would not clear "disabled"; force it off first
                widget.state(["!disabled", *saved])
            self._saved_states = {}
            self._sync_modes()
        else:
            self._saved_states = {}
            for widget in self._form_inputs:
                self._saved_states[id(widget)] = widget.state()
                widget.state(["disabled"])

    def _show_results(self, outcome: jobs.RunOutcome) -> None:
        """Open / refresh the render tabs and the report tab after one run."""
        out = outcome.out_dir
        assert out is not None
        for i in (1, 2, 3):
            path = out / f"preview_roller_{i}.png"
            if not path.is_file():
                continue
            label = self._result_tabs.get(f"渲染 {i}")
            if label is None:
                label = ImageLabel(self._notebook, placeholder="（这一页没有图）")
                self._notebook.add(label, text=f"渲染 {i}")
                self._result_tabs[f"渲染 {i}"] = label
            label.set_image(path)
        # roller + the two handles + pins, written by a full run with handles
        # and rendering on; the page goes after the three renders and ahead of
        # the report even when that already exists from an earlier run
        assembled = out / _ASSEMBLED_PREVIEW
        if assembled.is_file():
            label = self._result_tabs.get(_ASSEMBLED_TAB)
            if label is None:
                label = ImageLabel(self._notebook, placeholder="（这一页没有图）")
                report_tab = self._result_tabs.get("报告")
                index = "end" if report_tab is None else self._notebook.index(report_tab)
                self._notebook.insert(index, label, text=_ASSEMBLED_TAB)
                self._result_tabs[_ASSEMBLED_TAB] = label
            label.set_image(assembled)
        if "报告" not in self._result_tabs:
            holder = ttk.Frame(self._notebook)
            # the Text default TkFixedFont (Courier New) has no CJK glyphs; with
            # the system's fallback font Tk paints some lines one row off
            # (overlapping lines since v0.2.0), so the report uses the window's
            # own UI font
            text = tk.Text(
                holder,
                wrap="word",
                state="disabled",
                font=tkfont.nametofont("TkDefaultFont"),
            )
            scroll = ttk.Scrollbar(holder, orient="vertical", command=text.yview)
            text.configure(yscrollcommand=scroll.set)
            text.pack(side="left", fill="both", expand=True)
            scroll.pack(side="right", fill="y")
            self._notebook.add(holder, text="报告")
            self._result_tabs["报告"] = holder
            self._report_text = text
        content = ""
        report_txt = out / "report.txt"
        if report_txt.is_file():
            try:
                content = report_txt.read_text(encoding="utf-8")
            except OSError:
                content = ""
        if not content:
            content = outcome.stdout
        report_text = self._report_text
        if report_text is not None:
            report_text.configure(state="normal")
            report_text.delete("1.0", "end")
            report_text.insert("1.0", content)
            report_text.configure(state="disabled")
        for i in (1, 2, 3):
            tab = self._result_tabs.get(f"渲染 {i}")
            if tab is not None:
                self._notebook.select(tab)
                return
        self._notebook.select(self._result_tabs["报告"])

    def result_tabs(self) -> list[str]:
        """Titles of every notebook tab, in order."""
        return [self._notebook.tab(t, "text") for t in self._notebook.tabs()]

    # ------------------------------------------------------------- teardown

    def on_close(self) -> None:
        """WM_DELETE_WINDOW handler: confirm, cancel timers, clean up, quit."""
        if self._busy and not messagebox.askyesno(
            "仍在生成", "Blender 还在建模，确定要退出吗？", parent=self
        ):
            return
        if self._preview_after is not None:
            self.after_cancel(self._preview_after)
            self._preview_after = None
        if self._poll_id is not None:
            self.after_cancel(self._poll_id)
            self._poll_id = None
        self.cleanup()
        self.winfo_toplevel().destroy()  # quit the whole window, not just this frame

    def cleanup(self) -> None:
        """Stop the worker (if alive) and delete the private preview directory.

        Only a directory whose name starts with img2roller_gui_ is deleted,
        so a caller-supplied directory of another name is never touched.
        """
        if self.preview_dir.name.startswith("img2roller_gui_"):
            shutil.rmtree(self.preview_dir, ignore_errors=True)
        if self._worker is not None and self._worker.is_alive():
            self._jobs.put(None)
            self._worker.join(timeout=2)

