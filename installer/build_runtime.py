"""Assemble the self-contained runtime directory for the img2roller installer.

The installer ships a bundled CPython runtime plus img2roller itself, so end
users do not need to install Python.  Blender is intentionally NOT bundled;
users must install Blender separately and the installer reminds them to.

The script copies the interpreter from the current venv base prefix, packs
the pure-Python standard library into a zip, copies the third-party packages
img2roller needs (numpy, opencv-python-headless, Pillow) and stages the app
sources plus the launcher templates.  When everything is in place it runs an
offline smoke check with the assembled interpreter.

Usage:
    python installer/build_runtime.py [--dest installer/out/runtime]
        [--project <project root>] [--check | --no-check]

The current interpreter must be the project venv (sys.prefix differs from
sys.base_prefix): the dependencies are taken from its site-packages and the
interpreter files from its base prefix.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

MARKER_NAME = ".img2roller-runtime"
MANIFEST_NAME = "runtime-manifest.json"
LICENSE_TXT_NAME = "第三方组件与许可.txt"
LAUNCHER_NAMES = ("图形界面.vbs", "生成滚轮.cmd", "img2roller.cmd", "卸载 img2roller.cmd")
DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parent / "files"
DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[1]

#: files copied verbatim from the base prefix root (existing ones only)
ROOT_FILES = (
    "python.exe",
    "pythonw.exe",
    "python3.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)
PY_DLL_RE = re.compile(r"^python(\d)(\d+)\.dll$", re.IGNORECASE)

# Top-level Lib/ directories that never enter the embedded stdlib zip.
ZIP_EXCLUDE_TOP = frozenset(
    {"site-packages", "test", "idlelib", "turtledemo", "ensurepip", "venv"}
)
# Directory names excluded anywhere in the tree.
ZIP_EXCLUDE_ANYWHERE = frozenset({"__pycache__"})
# The one nested directory additionally dropped (tkinter own test suite).
ZIP_EXCLUDE_NESTED = ("tkinter", "test")
ZIP_EXCLUDE_SUFFIXES = (".pyc",)

#: third-party package directories copied from the venv site-packages
DEP_PACKAGE_DIRS = ("numpy", "cv2", "PIL")
#: non-package sibling directories the packages load DLLs from at runtime
#: (numpy/__init__.py adds ../numpy.libs via os.add_dll_directory)
DEP_EXTRA_DIRS = ("numpy.libs",)
DIST_INFO_PATTERNS = {
    "numpy": re.compile(r"^numpy-(.+)\.dist-info$", re.IGNORECASE),
    "opencv-python-headless": re.compile(
        r"^opencv_python_headless-(.+)\.dist-info$", re.IGNORECASE
    ),
    "pillow": re.compile(r"^pillow-(.+)\.dist-info$", re.IGNORECASE),
}


def detect_stdlib_tag(base_prefix: Path) -> str:
    """Return the XY part of pythonXY.dll found in base_prefix ("314")."""
    for entry in sorted(base_prefix.iterdir()):
        match = PY_DLL_RE.match(entry.name)
        if match:
            return match.group(1) + match.group(2)
    raise RuntimeError(f"基础解释器目录里找不到 pythonXY.dll：{base_prefix}")


def _dir_excluded(rel_parts: tuple[str, ...]) -> bool:
    """True when a directory at rel_parts (relative to Lib/) must be skipped."""
    if not rel_parts:
        return False
    if rel_parts[0] in ZIP_EXCLUDE_TOP:
        return True
    if any(part in ZIP_EXCLUDE_ANYWHERE for part in rel_parts):
        return True
    if len(rel_parts) >= 2 and rel_parts[:2] == ZIP_EXCLUDE_NESTED:
        return True
    return False


def _copy_tree_no_pycache(src: Path, dst: Path) -> None:
    """Copy a directory tree, dropping __pycache__ directories and .pyc files."""
    shutil.copytree(
        src,
        dst,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )


def _wipe_dest(dest: Path) -> None:
    """Clear dest, refusing to touch a non-empty foreign directory."""
    if not dest.exists():
        dest.mkdir(parents=True)
        return
    if not any(dest.iterdir()):
        return
    if (dest / MARKER_NAME).is_file():
        shutil.rmtree(dest)
        dest.mkdir(parents=True)
        return
    raise RuntimeError(
        f"拒绝清空 {dest.resolve()}：目录非空且缺少标记文件 {MARKER_NAME}，"
        "可能不是本脚本生成的目录。"
    )


def _write_stdlib_zip(lib_dir: Path, zip_path: Path) -> int:
    """Pack the pure-Python stdlib under lib_dir into zip_path.

    Returns the number of files written.  Top-level helper directories that
    an embedded runtime never needs (test suites, idlelib, ensurepip, ...)
    are skipped, as is every __pycache__ directory and .pyc file.
    """
    count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(lib_dir):
            rel = os.path.relpath(dirpath, lib_dir)
            rel_parts = () if rel == "." else Path(rel).parts
            dirnames[:] = sorted(d for d in dirnames if not _dir_excluded(rel_parts + (d,)))
            for fname in sorted(filenames):
                if fname.lower().endswith(ZIP_EXCLUDE_SUFFIXES):
                    continue
                source = Path(dirpath) / fname
                arcname = "/".join(rel_parts + (fname,))
                zf.write(source, arcname)
                count += 1
    return count


def _copy_dependencies(site_packages: Path, sp_dest: Path) -> dict[str, str]:
    """Copy numpy/cv2/PIL plus their dist-info dirs; return name->version.

    Also copies non-package sibling directories the packages load DLLs from
    (numpy.libs; numpy/__init__.py registers it via os.add_dll_directory).
    """
    versions: dict[str, str] = {}
    for entry in sorted(site_packages.iterdir()):
        name = entry.name
        if not entry.is_dir():
            continue
        if name in DEP_PACKAGE_DIRS or name in DEP_EXTRA_DIRS:
            _copy_tree_no_pycache(entry, sp_dest / name)
            continue
        for package, pattern in DIST_INFO_PATTERNS.items():
            match = pattern.match(name)
            if match:
                _copy_tree_no_pycache(entry, sp_dest / name)
                versions[package] = match.group(1)
                break
    return versions


def _copy_app_sources(src_pkg: Path, dst_pkg: Path) -> int:
    """Copy only the .py files of the img2roller package; return the count."""
    count = 0
    for dirpath, dirnames, filenames in os.walk(src_pkg):
        rel = os.path.relpath(dirpath, src_pkg)
        rel_parts = () if rel == "." else Path(rel).parts
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        dst_dir = dst_pkg.joinpath(*rel_parts)
        dst_dir.mkdir(parents=True, exist_ok=True)
        for fname in sorted(filenames):
            if fname.endswith(".py"):
                shutil.copy2(Path(dirpath) / fname, dst_dir / fname)
                count += 1
    return count


def _build_manifest(
    dest: Path,
    version: str,
    python_version: str,
    tag: str,
    dep_versions: dict[str, str],
) -> dict[str, object]:
    """Summarize the assembled tree: versions, file count and total bytes."""
    file_count = 0
    total_bytes = 0
    for path in dest.rglob("*"):
        if path.is_file():
            file_count += 1
            total_bytes += path.stat().st_size
    return {
        "img2roller_version": version,
        "python_version": python_version,
        "python_tag": tag,
        "stdlib_zip": f"python{tag}.zip",
        "dependencies": dict(sorted(dep_versions.items())),
        "blender_bundled": False,
        "file_count": file_count,
        "total_bytes": total_bytes,
    }


def write_manifest(root: Path, manifest: dict[str, object]) -> None:
    """Write manifest as UTF-8 JSON to <root>/runtime-manifest.json."""
    payload = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    (Path(root) / MANIFEST_NAME).write_text(payload, encoding="utf-8", newline="\n")


def compose_runtime(
    dest: Path,
    base_prefix: Path,
    site_packages: Path,
    project_root: Path,
    version: str,
    templates_dir: Path = DEFAULT_TEMPLATES_DIR,
    icon: Path | None = None,
) -> dict[str, object]:
    """Assemble the runtime tree under dest and return the manifest dict.

    dest is cleared first, but only when it does not exist, is empty, or
    carries the .img2roller-runtime marker of a previous build; anything
    else raises.  base_prefix must contain pythonXY.dll + DLLs/ + tcl/ +
    Lib/, site_packages the three runtime dependencies, project_root the
    img2roller sources and data directories.
    """
    dest = Path(dest)
    base_prefix = Path(base_prefix)
    site_packages = Path(site_packages)
    project_root = Path(project_root)
    templates_dir = Path(templates_dir)

    tag = detect_stdlib_tag(base_prefix)
    py_ver = tag[0] + "." + tag[1:]
    _wipe_dest(dest)

    python_dir = dest / "python"
    python_dir.mkdir(parents=True)
    app_dir = dest / "app"
    app_dir.mkdir(parents=True)

    # 1. interpreter binaries and the CRT runtime from the base prefix
    for name in (*ROOT_FILES, f"python{tag}.dll", "LICENSE.txt"):
        source = base_prefix / name
        if source.is_file():
            shutil.copy2(source, python_dir / name)
    if not (python_dir / "python.exe").is_file():
        raise RuntimeError(f"基础解释器目录里没有 python.exe：{base_prefix}")

    # 2. DLLs/: only .pyd extension modules and .dll support libraries
    dlls_src = base_prefix / "DLLs"
    dlls_dest = python_dir / "DLLs"
    dlls_dest.mkdir(parents=True, exist_ok=True)
    if dlls_src.is_dir():
        for entry in sorted(dlls_src.iterdir()):
            if entry.is_file() and entry.suffix.lower() in (".pyd", ".dll"):
                shutil.copy2(entry, dlls_dest / entry.name)

    # 3. tcl/: the Tcl/Tk support files tkinter needs at runtime
    tcl_src = base_prefix / "tcl"
    if tcl_src.is_dir():
        _copy_tree_no_pycache(tcl_src, python_dir / "tcl")

    # 4. the ._pth file pins sys.path: no registry, no user site-packages,
    #    and no PYTHON* environment variables are honoured any more
    zip_name = f"python{tag}.zip"
    pth_name = f"python{tag}._pth"
    pth_lines = "\n".join(
        [zip_name, ".", "DLLs", "Lib\\site-packages", "..\\app\\src"]
    ) + "\n"
    (python_dir / pth_name).write_text(pth_lines, encoding="utf-8", newline="\n")

    # 5. the standard library zip
    if _write_stdlib_zip(base_prefix / "Lib", python_dir / zip_name) == 0:
        raise RuntimeError(f"标准库目录是空的：{base_prefix / 'Lib'}")

    # 6. third-party dependencies
    sp_dest = python_dir / "Lib" / "site-packages"
    sp_dest.mkdir(parents=True, exist_ok=True)
    dep_versions = _copy_dependencies(site_packages, sp_dest)

    # 7. the app itself: sources (only .py), data directories, docs, license
    copied = _copy_app_sources(
        project_root / "src" / "img2roller", app_dir / "src" / "img2roller"
    )
    if copied == 0:
        raise RuntimeError(f"项目源码目录里没有 img2roller 的 .py 文件：{project_root / 'src'}")
    for name in ("assets", "examples", "docs"):
        source = project_root / name
        if source.is_dir():
            _copy_tree_no_pycache(source, app_dir / name)
    for name in ("README.md", "LICENSE"):
        source = project_root / name
        if source.is_file():
            shutil.copy2(source, app_dir / name)

    # 8. icon: next to the app (mirrors the repo layout) and at the root for
    #    the installer shortcuts and the uninstall registry entry
    if icon is None:
        icon = project_root / "res" / "img2roller.ico"
    icon = Path(icon)
    if not icon.is_file():
        raise RuntimeError(f"缺少图标文件 {icon}，请先运行 python installer/make_icon.py")
    (app_dir / "res").mkdir(parents=True, exist_ok=True)
    shutil.copy2(icon, app_dir / "res" / "img2roller.ico")
    shutil.copy2(icon, dest / "img2roller.ico")

    # 9. launchers, license text (versions filled in), marker file
    for name in LAUNCHER_NAMES:
        template = templates_dir / name
        if not template.is_file():
            raise RuntimeError(f"缺少启动器模板：{template}")
        shutil.copy2(template, dest / name)
    license_template = templates_dir / LICENSE_TXT_NAME
    if license_template.is_file():
        placeholders = {
            "python_version": py_ver,
            "img2roller_version": version,
            "numpy_version": dep_versions.get("numpy", "unknown"),
            "opencv_version": dep_versions.get("opencv-python-headless", "unknown"),
            "pillow_version": dep_versions.get("pillow", "unknown"),
        }
        text = license_template.read_text(encoding="utf-8") % placeholders
        (dest / LICENSE_TXT_NAME).write_text(text, encoding="utf-8", newline="\n")
    (dest / MARKER_NAME).write_text(version + "\n", encoding="utf-8", newline="\n")

    manifest = _build_manifest(dest, version, py_ver, tag, dep_versions)
    write_manifest(dest, manifest)
    return manifest


def validate_runtime(root: Path) -> list[str]:
    """Return Chinese problem descriptions for the assembled runtime tree.

    An empty list means the tree passed every static check: every required
    file is present and the tree shows no sign of bundling the Blender
    installation itself.  That means no direct child of the runtime root
    may mention "blender" and no blender*.exe file may exist anywhere;
    img2roller's own source modules such as blender_job.py never count.
    """
    root = Path(root)
    problems: list[str] = []
    py_dir = root / "python"

    tag = ""
    if py_dir.is_dir():
        for entry in sorted(py_dir.glob("python3*.dll")):
            match = PY_DLL_RE.match(entry.name)
            if match:
                tag = match.group(1) + match.group(2)
                break
    if not tag:
        problems.append("python\\python3XX.dll 缺失（找不到 pythonXY.dll）")

    required = [
        py_dir / "python.exe",
        py_dir / "pythonw.exe",
        py_dir / "DLLs" / "_tkinter.pyd",
        py_dir / "tcl",
        py_dir / "Lib" / "site-packages" / "numpy" / "__init__.py",
        py_dir / "Lib" / "site-packages" / "cv2" / "__init__.py",
        py_dir / "Lib" / "site-packages" / "PIL" / "__init__.py",
        root / "app" / "src" / "img2roller" / "cli.py",
        root / "app" / "src" / "img2roller" / "gui" / "app.py",
        root / "app" / "assets" / "pin.stl",
    ]
    if tag:
        required += [
            py_dir / f"python{tag}.dll",
            py_dir / f"python{tag}._pth",
            py_dir / f"python{tag}.zip",
        ]
    required += [root / name for name in LAUNCHER_NAMES]
    for path in required:
        if not path.exists():
            problems.append(f"缺少必需文件：{os.path.relpath(path, root)}")

    if root.is_dir():
        # The runtime must not bundle the Blender installation itself: no
        # direct child of the runtime root may mention blender, and no
        # blender*.exe (which already covers blender-launcher*.exe) may
        # exist anywhere.  img2roller's own source modules such as
        # blender_job.py are part of the app and never count.
        for entry in root.iterdir():
            if "blender" in entry.name.lower():
                problems.append(
                    f"根目录下存在名字含 blender 的直接子项，"
                    f"疑似捆绑了 Blender 安装：{entry.name}"
                )
        for path in root.rglob("*"):
            name = path.name.lower()
            if path.is_file() and name.startswith("blender") and name.endswith(".exe"):
                problems.append(
                    f"发现 blender*.exe 文件，疑似捆绑了 Blender 安装："
                    f"{os.path.relpath(path, root)}"
                )
    return problems


def _self_check_env() -> dict[str, str]:
    """Environment for the smoke-check runs.

    Drops every PYTHON*/TCL_LIBRARY/TK_LIBRARY variable and reduces PATH to
    System32 only, so the child can only find the bundled files.
    """
    env = dict(os.environ)
    for key in list(env):
        upper = key.upper()
        if upper.startswith("PYTHON") or upper in ("TCL_LIBRARY", "TK_LIBRARY"):
            del env[key]
    env["PATH"] = r"C:\Windows\System32"
    return env


def run_self_check(
    root: Path, base_prefix: Path
) -> tuple[bool, list[tuple[str, float, str]]]:
    """Run the three offline smoke checks with the bundled interpreter.

    Returns (ok, results); each result is (name, seconds, note).  Every
    child runs with -B so the checks never write bytecode caches into
    the freshly assembled runtime tree.
    """
    root = Path(root)
    base_prefix = Path(base_prefix)
    py_dir = root / "python"
    py_exe = py_dir / "python.exe"
    env = _self_check_env()
    results: list[tuple[str, float, str]] = []
    ok = True

    # (a) imports, Tcl version, and the sys.path pinned by the ._pth file
    tag = detect_stdlib_tag(py_dir)
    pth_path = py_dir / f"python{tag}._pth"
    code = "\n".join([
        "import sys, os",
        "import img2roller, img2roller.gui.app, numpy, cv2, PIL, tkinter",
        'print("tcl patchlevel:", tkinter.Tcl().eval("info patchlevel"))',
        "pth, base = sys.argv[1], sys.argv[2]",
        "here = os.path.dirname(os.path.abspath(sys.executable))",
        'raw = [l.strip() for l in open(pth, encoding="utf-8")',
        '       if l.strip() and not l.startswith("#")]',
        "assert len(raw) == 5, raw",
        "norm = lambda p: os.path.normcase(os.path.normpath(os.path.abspath(p)))",
        "expected = [norm(os.path.join(here, e)) for e in raw]",
        "actual = [norm(p) for p in sys.path]",
        "assert actual == expected, (actual, expected)",
        "base = norm(base)",
        "assert all(not a.startswith(base) for a in actual), actual",
        'print("sys.path entries:", len(actual))',
    ])
    started = time.perf_counter()
    proc = subprocess.run(
        [str(py_exe), "-X", "utf8", "-B", "-c", code, str(pth_path), str(base_prefix)],
        cwd=str(py_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    elapsed = time.perf_counter() - started
    output = (proc.stdout + proc.stderr).strip()
    if proc.returncode != 0:
        ok = False
        results.append(("imports+sys.path", elapsed, output[-2000:] or f"exit {proc.returncode}"))
    else:
        note = output.splitlines()[-1] if output else "exit 0"
        results.append(("imports+sys.path", elapsed, note))

    # (b) the CLI entry point answers --help
    started = time.perf_counter()
    proc = subprocess.run(
        [str(py_exe), "-X", "utf8", "-B", "-m", "img2roller", "--help"],
        cwd=str(root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    elapsed = time.perf_counter() - started
    output = (proc.stdout + proc.stderr).strip()
    if proc.returncode != 0:
        ok = False
        results.append(("--help", elapsed, output[-2000:] or f"exit {proc.returncode}"))
    else:
        first = next((line for line in proc.stdout.splitlines() if line.strip()), "")
        results.append(("--help", elapsed, first or "exit 0"))

    # (c) a --mask-only run on the bundled example produces report.json
    example = root / "app" / "examples" / "geometric_shapes.png"
    out_dir = Path(tempfile.mkdtemp(prefix="img2roller-selfcheck-"))
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [
                str(py_exe), "-X", "utf8", "-B", "-m", "img2roller",
                str(example), "--mask-only", "-o", str(out_dir),
            ],
            cwd=str(root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
        elapsed = time.perf_counter() - started
        reports = list(out_dir.rglob("report.json"))
        output = (proc.stdout + proc.stderr).strip()
        if proc.returncode != 0 or not reports:
            ok = False
            note = (
                f"exit {proc.returncode}, report.json found: {bool(reports)}; "
                + output[-2000:]
            )
            results.append(("--mask-only", elapsed, note))
        else:
            results.append(("--mask-only", elapsed, f"report.json -> {reports[0].name}"))
    finally:
        shutil.rmtree(out_dir, ignore_errors=True)

    return ok, results


def _tree_stats(path: Path) -> tuple[int, int]:
    """Return (total_bytes, file_count) of the file or directory path."""
    if path.is_file():
        return path.stat().st_size, 1
    size = 0
    files = 0
    for item in path.rglob("*"):
        if item.is_file():
            size += item.stat().st_size
            files += 1
    return size, files


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="组装 img2roller 安装包用的内置运行环境（不含 Blender）",
    )
    parser.add_argument("--dest", default="installer/out/runtime",
                        help="输出目录（相对路径按项目根解析）")
    parser.add_argument("--project", default=str(DEFAULT_PROJECT_ROOT), help="项目根目录")
    parser.add_argument("--check", action=argparse.BooleanOptionalAction, default=True,
                        help="组装完成后用内置解释器做自检（默认开，--no-check 关闭）")
    args = parser.parse_args(argv)

    project_root = Path(args.project).resolve()
    dest = Path(args.dest)
    if not dest.is_absolute():
        dest = project_root / dest

    if sys.prefix == sys.base_prefix:
        print("错误：请用项目的 .venv 解释器运行本脚本（当前不是虚拟环境）。", file=sys.stderr)
        return 2
    sp_candidates = [p for p in sys.path if p.endswith("site-packages")]
    if not sp_candidates:
        print("错误：sys.path 里找不到 site-packages，无法定位第三方依赖。", file=sys.stderr)
        return 2
    site_packages = Path(sp_candidates[0])

    src_dir = str(project_root / "src")
    sys.path.insert(0, src_dir)
    try:
        import img2roller
        version = img2roller.__version__
    finally:
        sys.path.remove(src_dir)
    print(f"img2roller 版本：{version}")
    print(f"基础解释器：{sys.base_prefix}")
    print(f"依赖来源：{site_packages}")

    if dest.exists() and any(dest.iterdir()) and not (dest / MARKER_NAME).is_file():
        print(
            f"错误：{dest.resolve()} 非空且缺少 {MARKER_NAME} 标记，"
            "拒绝清空（防止误删非本脚本的文件）。",
            file=sys.stderr,
        )
        return 2
    if dest.exists() and any(dest.iterdir()):
        print(f"将清空已有输出目录：{dest.resolve()}")

    started = time.perf_counter()
    try:
        manifest = compose_runtime(
            dest, Path(sys.base_prefix), site_packages, project_root, version
        )
    except RuntimeError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    print(f"组装完成，用时 {time.perf_counter() - started:.1f} 秒。")

    problems = validate_runtime(dest)
    if problems:
        print("静态检查发现问题：", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print("静态检查通过。")

    results: list[tuple[str, float, str]] = []
    if args.check:
        ok, results = run_self_check(dest, Path(sys.base_prefix))
        if not ok:
            print("自检失败：", file=sys.stderr)
            for name, seconds, note in results:
                print(f"  [{name}] {seconds:.2f}s\n    {note}", file=sys.stderr)
            return 1

    print()
    print("== 输出概览 ==")
    total_bytes = 0
    total_files = 0
    for entry in sorted(dest.iterdir()):
        size, files = _tree_stats(entry)
        total_bytes += size
        total_files += files
        suffix = "/" if entry.is_dir() else ""
        label = entry.name + suffix
        print(f"  {label:<30} {size / 1048576:10.1f} MB  {files:5d} 个文件")
    print(f"  {'总计':<30} {total_bytes / 1048576:10.1f} MB  {total_files:5d} 个文件")
    if results:
        print("== 自检 ==")
        for name, seconds, note in results:
            print(f"  {name:<18} {seconds:6.2f} 秒  {note}")
    print(f"完成：{dest.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
