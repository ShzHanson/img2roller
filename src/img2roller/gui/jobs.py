"""Background execution layer for the GUI: run ``img2roller.cli.main`` in-process.

The GUI is a thin shell over the command line: the window builds an ``argv``,
calls :func:`run_cli` from ONE worker thread and shows the returned
:class:`RunOutcome` (captured streams, exit code, parsed ``report.json``).
Keeping ``cli.main`` as the single entry point guarantees the GUI behaves
exactly like ``python -m img2roller``.

Threading note: ``cli.main`` prints on the process-global ``sys.stdout`` /
``sys.stderr``, so both are swapped for :class:`io.StringIO` buffers for the
duration of the call.  Nothing else in the process may print while a
:func:`run_cli` call is running (the window serializes runs on one worker
thread).  This module must stay importable WITHOUT tkinter.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from img2roller import cli, runner

__all__ = [
    "RunOutcome",
    "run_cli",
    "blender_path",
    "preview_image",
    "estimate_triangles",
    "gui_terms",
    "open_folder",
]

#: stderr prefix that cli.py's ``_err`` puts on every error line
_ERR_PREFIX = "错误："


@dataclass
class RunOutcome:
    """One cli.main() run: its streams, its exit code and (on success) report.json."""

    exit_code: int
    stdout: str
    stderr: str
    #: text after "错误：" of every such stderr line, in order
    error_lines: list[str] = field(default_factory=list)
    out_dir: Path | None = None
    #: parsed report.json, only set when exit_code == 0 and the file exists
    report: dict | None = None
    seconds: float = 0.0

    def main_error(self) -> str:
        """The message to show the user when exit_code != 0."""
        if self.error_lines:
            return self.error_lines[0]
        lines = [ln for ln in self.stderr.splitlines() if ln.strip()]
        return lines[-1] if lines else f"退出码 {self.exit_code}"


# ------------------------------------------------------------------- running


def run_cli(argv: list[str], out_dir: Path) -> RunOutcome:
    """Run cli.main(argv) in the calling thread with both streams captured.

    cli.main reconfigures / prints on the global sys.stdout and sys.stderr,
    so they are swapped for StringIO objects for the duration of the call (the
    window calls this from ONE worker thread; nothing else may print meanwhile).
    Never raises for anything cli.main raises:

      - SystemExit (argparse calls sys.exit(2) on an unparsable argv) ->
        exit_code = exc.code when it is an int, else 2;

      - any other BaseException -> traceback into stderr, exit_code = 4.

    On exit code 0 the <out_dir>/report.json is parsed into the report field; if
    it is missing or not valid JSON, exit_code becomes 4 and a Chinese error
    line "没有生成 report.json" / "report.json 无法解析" is appended to
    error_lines.
    """
    started = time.monotonic()
    out = io.StringIO()
    err = io.StringIO()
    outcome = RunOutcome(exit_code=4, stdout="", stderr="")
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            outcome.exit_code = cli.main(argv)
    except SystemExit as exc:  # argparse calls sys.exit(2) on an unparsable argv
        outcome.exit_code = exc.code if isinstance(exc.code, int) else 2
    except BaseException:  # the GUI must survive anything the pipeline throws
        outcome.exit_code = 4
        traceback.print_exc(file=err)
    outcome.stdout = out.getvalue()
    outcome.stderr = err.getvalue()
    outcome.error_lines = [
        line[len(_ERR_PREFIX):]
        for line in outcome.stderr.splitlines()
        if line.startswith(_ERR_PREFIX)
    ]
    out_dir_path = Path(out_dir)
    outcome.out_dir = out_dir_path
    if outcome.exit_code == 0:
        outcome.exit_code, outcome.report, message = _load_report(out_dir_path)
        if message:
            outcome.error_lines.append(message)
    outcome.seconds = time.monotonic() - started
    return outcome


def _load_report(out_dir: Path) -> tuple[int, dict | None, str]:
    """Parse the <out_dir>/report.json a successful cli.main() run has written.

    Returns ``(0, report, "")`` on success, otherwise ``(4, None, message)``
    with a Chinese user-facing message.
    """
    report_path = out_dir / "report.json"
    if not report_path.is_file():
        return 4, None, "没有生成 report.json"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 4, None, "report.json 无法解析"
    return 0, report, ""


# ------------------------------------------------------------- environment


def blender_path() -> str | None:
    """Absolute path of blender.exe, or None when none can be found (never raises)."""
    try:
        return runner.find_blender()
    except Exception:  # find_blender raises FileNotFoundError when nothing turns up
        return None


# ------------------------------------------------------- report conveniences


def _report_file(outcome: RunOutcome, key: str) -> Path | None:
    """Absolute path of one entry of ``report["outputs"][key]``, or None."""
    if outcome.report is None or outcome.out_dir is None:
        return None
    outputs = outcome.report.get("outputs")
    if not isinstance(outputs, dict):
        return None
    rel = outputs.get(key)
    if not isinstance(rel, str) or not rel:
        return None
    return outcome.out_dir / rel


def preview_image(outcome: RunOutcome) -> Path | None:
    """Path of the paper preview PNG (report outputs.preview_print) if that file exists."""
    path = _report_file(outcome, "preview_print")
    if path is not None and path.is_file():
        return path
    return None


def estimate_triangles(outcome: RunOutcome) -> int | None:
    """Triangles the relief will roughly need: ink pixels of debug/surface_mask.png
    times 3.3, the same formula as cli.py (np.count_nonzero(mask) * 33 // 10).
    Returns None when the report or the mask file is unavailable.
    """
    path = _report_file(outcome, "surface_mask")
    if path is None or not path.is_file():
        return None
    try:
        mask = np.asarray(Image.open(path).convert("L"))
    except (OSError, ValueError):  # unreadable / truncated PNG
        return None
    return int(np.count_nonzero(mask) * 33 // 10)


# ------------------------------------------------- cli wording translation


#: CLI option names -> how the same setting is spelled in the window
_GUI_TERMS: tuple[tuple[str, str], ...] = (
    ("--relief-mode", "凸起方式"),
    ("--min-island-mm2", "“碎点面积”"),
    ("--min-line-mm", "“最细线宽”"),
    ("--width-mm", "“固定宽度”"),
    ("--height-mm", "“固定高度”"),
    ("--auto-body", "“放不下时自动加大滚筒”"),
    ("--threshold", "“阈值”"),
    ("--bg-color", "“背景色”"),
    ("--ink-color", "“上墨颜色”"),
    ("--color-tol", "“颜色容差”"),
    ("--repeat", "“绕圈份数”"),
    ("--margin-mm", "“轴向边距”"),
    ("--radius", "“半径”"),
    ("--length", "“长度”"),
    ("--relief", "“凸起高”"),
    ("--handle-fit", "“握把配合”"),
    ("--no-handles", "“不生成配套握把”"),
    ("--dilate-mm", "“加粗”"),
    ("--erode-mm", "“变细”"),
    ("--blur", "“阈值前模糊 σ”"),
    ("--invert", "“反相”"),
    ("--mode", "“上墨方式”"),
    ("--blender", "“blender.exe 路径”"),
    ("--ink-rgb", "“油墨颜色”"),
    ("--fit", "“适配滚筒”"),
)
#: whole phrases that would read wrong after a bare name swap
_GUI_PHRASES: tuple[tuple[str, str], ...] = (
    ("加 --invert 反相", "勾选 --invert"),
    ("加 --auto-body", "勾选 --auto-body"),
    ("加 --no-handles", "勾选 --no-handles"),
    ("如 --threshold", "如把--threshold设为"),
    ("可加 --min-line-mm", "可把--min-line-mm设为"),
    ("可加 --min-island-mm2", "可把--min-island-mm2设为"),
)


def gui_terms(text: str) -> str:
    """Rewrite the CLI option names in a cli.main message into the window's field names.

    The window shows the CLI's own Chinese errors and warnings verbatim; only the
    option names are translated so a user who never opened a terminal understands
    which control to change.  Text without option names is returned unchanged.
    """
    for old, new in _GUI_PHRASES:
        text = text.replace(old, new)
    for flag, name in _GUI_TERMS:
        text = text.replace(flag, name)
    # the swap keeps the spaces the flag had around it; a quoted field name
    # must read tightly attached to its verb (减小“固定宽度”或, not 减小 “固定宽度” 或)
    return text.replace(" “", "“").replace("” ", "”")


# ------------------------------------------------------------- shell sugar


def open_folder(path: Path) -> None:
    """Open a folder in the desktop file manager (os.startfile on Windows)."""
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    else:
        subprocess.run(["xdg-open", str(path)], check=False)
