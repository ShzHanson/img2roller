"""Static regression tests for the GUI release wiring (no window, no pip, no Blender).

These tests pin the pieces that make ``图形界面.bat`` safe and the GUI installable:

  * the launcher .bat stays pure ASCII with CRLF endings (as ``.gitattributes``
    requires for ``*.bat``) and only invokes the venv interpreter from inside its
    own ``pushd "%~dp0"`` ... ``popd`` region, so it works from any working directory;
  * ``pyproject.toml`` and ``img2roller.__version__`` tell the same version, the
    windowed entry point ``img2roller-gui`` is declared (a ``gui-scripts`` entry
    starts without a console window, unlike ``console_scripts``), and the classic
    ``img2roller`` console script survives;
  * ``setup_env.bat`` gained the optional tkinter check;
  * ``img2roller.gui.__main__`` is importable and exposes ``main`` (the entry the
    launcher runs via ``pythonw -m img2roller.gui``), without calling it.

Nothing here opens a Tk window or runs pip; the file is safe to run in parallel
with other test modules.
"""
from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "图形界面.bat"
SETUP_SCRIPT = ROOT / "setup_env.bat"

#: the venv interpreter path prefix exactly as it is spelled inside the launcher;
#: deliberately without ``.exe`` so both ``python.exe`` and ``pythonw.exe`` match
VENV_PYTHON = ".venv\\Scripts\\python"

pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="the .bat launchers only exist (and only matter) on Windows",
)


def offending_launcher_lines(text: str) -> list[int]:
    """1-based line numbers of venv-python command lines that would break.

    Same idea as ``offending_lines`` in ``tests/test_setup_script.py``: a
    relative ``.venv\\Scripts\\python...`` invocation only resolves against the
    project directory while the launcher is inside its own ``pushd "%~dp0"``
    ... ``popd`` region (or spells ``%~dp0`` itself).  A ``popd`` inside a
    parenthesised ``if (...)`` error branch is followed by ``exit /b``, so the
    script never reaches later lines and only a depth-0 ``popd`` ends the
    protected region.  ``echo`` / ``rem`` lines only print text and are skipped.
    """
    bad: list[int] = []
    inside_project = False
    depth = 0
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("echo") or stripped.startswith("rem"):
            continue
        if stripped.startswith("pushd"):
            inside_project = True
        elif stripped == "popd" and depth == 0:
            inside_project = False
        if stripped.endswith("("):
            depth += 1
        elif stripped == ")":
            depth -= 1
        if VENV_PYTHON in line and not (inside_project or "%~dp0" in line):
            bad.append(number)
    return bad


def test_gui_launcher_is_ascii_crlf_and_safe() -> None:
    """Launcher stays ASCII+CRLF and only runs the venv python inside pushd."""
    if not LAUNCHER.is_file():
        pytest.skip("图形界面.bat not found in the repo root")
    raw = LAUNCHER.read_bytes()
    text = raw.decode("ascii")  # a non-ASCII byte raises here, which is what we want
    assert raw.count(b"\r\n") == raw.count(b"\n"), (
        "图形界面.bat must keep CRLF endings"
    )
    assert "-m img2roller.gui" in text, "the launcher must start the gui module"
    assert "pythonw.exe" in text, "the launcher must use the windowless interpreter"
    assert offending_launcher_lines(text) == []
    # the checker is not vacuous: a relative interpreter line after the final
    # popd (outside the protected region) is exactly the bug class it exists for
    broken = f'pushd "%~dp0"\npopd\n"{VENV_PYTHON}w.exe" -m img2roller.gui\n'
    assert offending_launcher_lines(broken) == [3]


def test_version_is_consistent() -> None:
    """pyproject project.version and img2roller.__version__ say the same thing."""
    with open(ROOT / "pyproject.toml", "rb") as fh:
        project = tomllib.load(fh)["project"]
    import img2roller

    assert project["version"] == img2roller.__version__


def test_gui_entry_point_is_declared() -> None:
    """The windowed img2roller-gui entry exists and the console one survives."""
    with open(ROOT / "pyproject.toml", "rb") as fh:
        project = tomllib.load(fh)["project"]
    assert project["gui-scripts"] == {"img2roller-gui": "img2roller.gui:main"}
    assert project["scripts"]["img2roller"] == "img2roller.cli:main"


def test_setup_env_checks_tkinter() -> None:
    """setup_env.bat carries the optional (warning-only) tkinter availability check."""
    if not SETUP_SCRIPT.is_file():
        pytest.skip("setup_env.bat not found in the repo root")
    text = SETUP_SCRIPT.read_bytes().decode("ascii")
    assert "import tkinter" in text


def test_gui_module_is_importable_as_script_entry() -> None:
    """img2roller.gui.__main__ imports and exposes a callable main (not called)."""
    from img2roller.gui import __main__ as m

    assert callable(m.main)
