"""Unit tests for installer/build_runtime.py and the launcher templates.

The compose/validate tests run against tiny fake trees built in tmp_path;
the real CPython installation, the venv and the network are never touched.
The template tests only read installer/files as bytes, and the icon test
only reads res/img2roller.ico.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTALLER_DIR = PROJECT_ROOT / "installer"
FILES_DIR = INSTALLER_DIR / "files"
ICON_PATH = PROJECT_ROOT / "res" / "img2roller.ico"

if str(INSTALLER_DIR) not in sys.path:
    sys.path.insert(0, str(INSTALLER_DIR))

import build_runtime  # noqa: E402  (installer dir inserted into sys.path above)

CMD_NAMES = ("生成滚轮.cmd", "img2roller.cmd", "卸载 img2roller.cmd")


def _has_chinese(text: str) -> bool:
    """True when text contains at least one CJK character."""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _make_fake_base(root: Path) -> Path:
    """A minimal stand-in for the CPython base prefix (C:\\Python314)."""
    base = root / "fake-base"
    for rel in (
        "python.exe",
        "pythonw.exe",
        "python314.dll",
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "DLLs/_tkinter.pyd",
        "DLLs/a.txt",  # must NOT be copied (only .pyd/.dll files are)
        "tcl/tk9.0/x",
        "Lib/os.py",
        "Lib/tkinter/__init__.py",
        "Lib/test/junk.py",  # excluded from the stdlib zip
        "Lib/site-packages/junk.py",
        "Lib/__pycache__/x.pyc",
    ):
        path = base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    return base


def _make_fake_site_packages(root: Path) -> Path:
    """A minimal stand-in for the venv site-packages."""
    sp = root / "fake-site-packages"
    for rel in (
        "numpy/__init__.py",
        "numpy.libs/libopenblas.dll",  # numpy loads DLLs from this sibling dir
        "cv2/__init__.py",
        "cv2/cv2.pyd",
        "PIL/__init__.py",
        "PIL/Image.py",
        "numpy-2.5.5.dist-info/METADATA",
        "pytest/__init__.py",  # must NOT be copied into the runtime
    ):
        path = sp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    return sp


def _make_fake_project(root: Path) -> Path:
    """A minimal stand-in for the roller-stamp project tree."""
    proj = root / "fake-project"
    for rel in (
        "src/img2roller/cli.py",
        "src/img2roller/blender_job.py",  # own module: may mention blender
        "src/img2roller/gui/app.py",
        "src/img2roller/__pycache__/x.pyc",  # must NOT be copied
        "assets/pin.stl",
        "examples/a.png",
        "docs/a.png",
        "README.md",
        "LICENSE",
        "res/img2roller.ico",
    ):
        path = proj / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    return proj


def _make_fake_templates(root: Path) -> Path:
    """Launcher templates so the test does not depend on installer/files."""
    tpl = root / "fake-templates"
    tpl.mkdir()
    for name in build_runtime.LAUNCHER_NAMES:
        (tpl / name).write_bytes(b"launcher\r\n")
    return tpl


def test_compose_runtime_on_a_fake_tree(tmp_path: Path) -> None:
    """compose_runtime lays out the whole tree correctly; validate agrees."""
    base = _make_fake_base(tmp_path)
    site_packages = _make_fake_site_packages(tmp_path)
    project = _make_fake_project(tmp_path)
    templates = _make_fake_templates(tmp_path)
    dest = tmp_path / "runtime"

    manifest = build_runtime.compose_runtime(
        dest,
        base,
        site_packages,
        project,
        "9.9.9",
        templates_dir=templates,
        icon=project / "res" / "img2roller.ico",
    )

    pth = dest / "python" / "python314._pth"
    assert pth.read_text(encoding="utf-8").splitlines() == [
        "python314.zip",
        ".",
        "DLLs",
        "Lib\\site-packages",
        "..\\app\\src",
    ]

    with zipfile.ZipFile(dest / "python" / "python314.zip") as zf:
        names = zf.namelist()
    assert "os.py" in names
    assert "tkinter/__init__.py" in names
    assert not any(n.startswith("test/") for n in names)
    assert not any(n.startswith("site-packages/") for n in names)
    assert not any("__pycache__" in n for n in names)

    sp = dest / "python" / "Lib" / "site-packages"
    assert (sp / "numpy" / "__init__.py").is_file()
    assert (sp / "numpy.libs" / "libopenblas.dll").is_file()
    assert (sp / "cv2" / "cv2.pyd").is_file()
    assert (sp / "PIL" / "Image.py").is_file()
    assert (sp / "numpy-2.5.5.dist-info" / "METADATA").is_file()
    assert not (sp / "pytest").exists()

    assert (dest / "python" / "DLLs" / "_tkinter.pyd").is_file()
    assert not (dest / "python" / "DLLs" / "a.txt").exists()

    assert (dest / "app" / "src" / "img2roller" / "cli.py").is_file()
    assert (dest / "app" / "src" / "img2roller" / "blender_job.py").is_file()
    assert (dest / "app" / "src" / "img2roller" / "gui" / "app.py").is_file()
    assert not (dest / "app" / "src" / "img2roller" / "__pycache__").exists()
    assert (dest / "app" / "assets" / "pin.stl").is_file()
    assert (dest / "app" / "res" / "img2roller.ico").is_file()

    for name in build_runtime.LAUNCHER_NAMES:
        assert (dest / name).is_file()
    assert (dest / "img2roller.ico").is_file()
    marker = dest / build_runtime.MARKER_NAME
    assert marker.read_text(encoding="utf-8").strip() == "9.9.9"
    assert (dest / build_runtime.MANIFEST_NAME).is_file()
    assert manifest["img2roller_version"] == "9.9.9"
    assert manifest["dependencies"]["numpy"] == "2.5.5"

    assert build_runtime.validate_runtime(dest) == []

    (dest / "python" / "python.exe").unlink()
    problems = build_runtime.validate_runtime(dest)
    assert problems
    assert all(_has_chinese(p) for p in problems)
    assert any("python.exe" in p for p in problems)

    (dest / "blender_x").mkdir()
    problems = build_runtime.validate_runtime(dest)
    assert any("blender" in p.lower() for p in problems)

    # the rule targets a bundled Blender installation, not img2roller's own
    # sources: blender_job.py above passes, blender*.exe anywhere is flagged
    (dest / "blender.exe").write_bytes(b"")
    assert any("Blender" in p for p in build_runtime.validate_runtime(dest))
    (dest / "blender.exe").unlink()

    (dest / "python" / "blender-launcher.exe").write_bytes(b"")
    assert any("Blender" in p for p in build_runtime.validate_runtime(dest))


def test_templates_are_ascii_and_crlf() -> None:
    """The .cmd launchers are ASCII/CRLF; the .vbs drives the GUI entry point."""
    for name in CMD_NAMES:
        raw = (FILES_DIR / name).read_bytes()
        text = raw.decode("ascii")  # raises on the first non-ASCII byte
        assert raw.count(b"\n") == raw.count(b"\r\n"), f"{name} must keep CRLF"
        assert text.strip(), name

    vbs_raw = (FILES_DIR / "图形界面.vbs").read_bytes()
    vbs = vbs_raw.decode("ascii")
    assert "pythonw.exe" in vbs
    assert "-m img2roller.gui" in vbs
    assert "\\\\python" not in vbs  # single backslashes only in paths
    assert '"\\python\\pythonw.exe"' in vbs

    gen_lines = (FILES_DIR / "生成滚轮.cmd").read_bytes().decode("ascii").split("\r\n")
    pushd_idx = next(i for i, l in enumerate(gen_lines) if 'pushd "%~dp0"' in l)
    popd_last = max(i for i, l in enumerate(gen_lines) if l.strip() == "popd")
    guarded = [l for l in gen_lines if "python\\python" in l and "%~dp0" not in l]
    assert guarded, "生成滚轮.cmd should call python\\python.exe"
    for i, line in enumerate(gen_lines):
        if "python\\python" in line and "%~dp0" not in line:
            assert pushd_idx < i < popd_last, line


def test_uninstall_keeps_the_out_folder() -> None:
    """The uninstaller must not wipe user results: no recursive wipe; out kept."""
    text = (FILES_DIR / "卸载 img2roller.cmd").read_bytes().decode("ascii")
    assert 'rd /s /q "%INST%"' not in text
    assert 'rmdir /s /q "%INST%"' not in text
    assert 'rmdir "%INST%"' in text
    assert 'if exist "%~dp0out\\' in text
    assert "KEPT" in text
    assert ".staging-*" in text and ".old-*" in text


def test_icon_is_a_valid_ico() -> None:
    """res/img2roller.ico exists, has the ICO magic and at least 3 sizes."""
    raw = ICON_PATH.read_bytes()
    assert raw[:4] == b"\x00\x00\x01\x00"
    entries = int.from_bytes(raw[4:6], "little")
    assert entries >= 3
