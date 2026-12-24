"""Black-box tests for the drag-and-drop launcher ``生成滚轮.bat``.

The launcher used to echo every dragged file name UNQUOTED, so a file named
``x&calc.png`` let cmd run ``calc`` and an ``&`` also broke the FOR loop for
all following files.  These tests drive the real launcher with adversarially
named images and assert the names stay inside quotes (never re-parsed as
commands) while every valid image still reaches ``[DONE]``.

Skips on non-Windows and whenever the project ``.venv`` does not sit next to
the repo root, because the launcher is a thin wrapper around that interpreter.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "生成滚轮.bat"
VENV_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"

pytestmark = [
    pytest.mark.skipif(sys.platform != "win32", reason="the launcher is a Windows .bat"),
    pytest.mark.skipif(not LAUNCHER.is_file(), reason="launcher .bat not found in the repo root"),
    pytest.mark.skipif(not VENV_PYTHON.is_file(), reason="no .venv next to the repo root"),
]

#: Adversarial input names.  Everything is prefixed ``zz_launcher_`` so the
#: output folders the launcher creates under ``<repo>/out/<file name>/`` can
#: never collide with real user outputs, and the cleanup below can never
#: delete anything it did not create itself.
ATTACK_NAMES = [
    "zz_launcher_plain.png",
    "zz_launcher_amp&and.png",
    "zz_launcher_paren(1)test.png",
    "zz_launcher_x&echo PWNED&calc&y.png",
]


def _make_png(path: Path) -> None:
    """Write a tiny valid 32x32 PNG with a black square."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (32, 32), "white")
    ImageDraw.Draw(img).rectangle([8, 8, 23, 23], fill="black")
    img.save(path)


def _run_launcher(paths: list[Path]) -> subprocess.CompletedProcess[bytes]:
    """Run the launcher on ``paths`` and return the completed process.

    The arguments must reach the .bat as ONE quoted command-line string:
    list-form ``subprocess.run`` leaves ``x&echo ...&y.png`` unquoted
    (``list2cmdline`` only quotes on space/tab/quote) and ``cmd /c`` would
    then split the command line at the bare ``&`` before the .bat ever ran.
    The whole /c argument gets an extra outer quote pair, because cmd /C
    otherwise strips the FIRST quote (of a quoted launcher path) and the LAST
    quote of the line, which re-exposes every ``&`` in between.
    """
    quoted = " ".join(f'"{part}"' for part in [str(LAUNCHER), *[str(p) for p in paths]])
    cmdline = f'cmd /c "{quoted}"'
    return subprocess.run(
        cmdline,
        stdin=subprocess.DEVNULL,  # the launcher ends with pause
        capture_output=True,
        timeout=240,
        cwd=str(ROOT),  # the launcher pushd's to its own directory anyway
    )


def _cleanup_output_dirs() -> None:
    """Delete exactly the output folders this test's four files produced."""
    out_dir = ROOT / "out"
    for name in ATTACK_NAMES:
        for folder in (out_dir / name, out_dir / Path(name).stem):
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)


def test_launcher_survives_hostile_file_names(tmp_path: Path) -> None:
    """Hostile names are echoed/quoted verbatim, never executed, all reach [DONE]."""
    paths = []
    for name in ATTACK_NAMES:
        path = tmp_path / name
        _make_png(path)
        paths.append(path)

    proc = _run_launcher(paths)
    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    lines = stdout.splitlines()

    try:
        for name in ATTACK_NAMES:
            assert f'[DONE] "{name}"' in lines, (
                f"no [DONE] line for {name!r}\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
            )

        assert not [ln for ln in lines if ln.startswith(("[FAILED]", "[SKIPPED]"))], (
            f"unexpected FAILED/SKIPPED lines\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
        )
        assert "4 file(s) processed, 0 failed." in stdout
        assert proc.returncode == 0

        # A bare "PWNED" line would mean cmd executed the "echo PWNED" part of
        # the hostile name; the name may only appear as quoted echo data.
        assert "PWNED" not in {ln.strip() for ln in lines}

        # The echo must not have been redirected either: nothing named PWNED
        # may appear in the project root.
        strays = [entry.name for entry in ROOT.iterdir() if "PWNED" in entry.name]
        assert strays == []
    finally:
        _cleanup_output_dirs()
