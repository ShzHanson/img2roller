"""Static regression tests for ``setup_env.bat`` (no pip, no network, no venv).

Actually running the setup script would create a virtual environment and hit
PyPI with pip, which no unit test may do.  These tests therefore only read the
script and check, statically, that every command line invoking the venv
interpreter (``.venv\\Scripts\\python.exe``) either sits inside the
``pushd "%~dp0"`` ... ``popd`` block -- where a relative path still resolves
against the project directory -- or spells the interpreter path with ``%~dp0``
itself, so the script works no matter which directory it was started from.
They also pin the file to pure ASCII with CRLF line endings, as required by
``.gitattributes`` for ``*.bat``.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "setup_env.bat"

#: the venv interpreter path exactly as it is spelled inside the script
VENV_PYTHON = ".venv\\Scripts\\python.exe"

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or not SCRIPT.is_file(),
    reason="setup_env.bat only exists (and only matters) on Windows",
)


def offending_lines(text: str) -> list[int]:
    """1-based line numbers of venv-python command lines that would break.

    ``inside_project`` turns on at a ``pushd`` line and off again at a
    ``popd`` line.  A line is offending when it mentions the venv interpreter
    while ``inside_project`` is false and it does not carry ``%~dp0`` itself.
    ``echo`` and ``rem`` lines are skipped: they only print text and never run
    the interpreter (the pip-failure help message mentions the path on an
    ``echo`` line outside the pushd block, which is harmless).
    """
    bad: list[int] = []
    inside_project = False
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("echo") or stripped.startswith("rem"):
            continue
        if stripped.startswith("pushd"):
            inside_project = True
        elif stripped == "popd":
            inside_project = False
        if VENV_PYTHON in line and not (inside_project or "%~dp0" in line):
            bad.append(number)
    return bad


def test_setup_env_resolves_venv_python_from_any_cwd() -> None:
    """Every venv-python command line is pushd-safe or %~dp0-prefixed; ASCII+CRLF."""
    raw = SCRIPT.read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n"), "setup_env.bat must keep CRLF endings"
    text = raw.decode("ascii")  # a non-ASCII byte raises here, which is what we want
    assert offending_lines(text) == []
    venv_lines = [n for n, line in enumerate(text.splitlines(), start=1) if VENV_PYTHON in line]
    assert len(venv_lines) >= 6  # today: lines 12, 43, 55, 58, 65, 72, 80


_OLD_BUG_LINES = [
    ":venv_ok",
    "pushd \"%~dp0\"",
    "\".venv\\Scripts\\python.exe\" -m pip install --disable-pip-version-check -e \".[dev]\"",
    "popd",
    "echo [3/4] Verifying Python dependencies ...",
    "\".venv\\Scripts\\python.exe\" -c \"import numpy, cv2, PIL; print('deps ok')\"",
    "echo [4/4] Looking for blender.exe ...",
    "\".venv\\Scripts\\python.exe\" -c \"import img2roller.runner as r; print(r.find_blender())\"",
]


def test_offending_lines_catches_the_old_bug() -> None:
    """The pre-fix structure (relative [3/4]/[4/4] commands after popd) is caught.

    The snippet mirrors the buggy script: pip runs inside pushd/popd (line 3,
    fine), while the [3/4] and [4/4] verifications on lines 6 and 8 spell the
    interpreter relatively after the popd -- exactly the defect fixed on
    lines 72 and 80 of the real script.
    """
    assert offending_lines("\n".join(_OLD_BUG_LINES)) == [6, 8]
