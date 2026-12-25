from __future__ import annotations

"""Verify a built img2roller setup executable (footer + payload contents).

Usage: python installer/verify_setup.py dist/img2roller-Setup-<版本>.exe

Reads the setup exe, locates the appended payload with build.read_footer /
build.payload_range (the same rule Installer.cs implements), opens the range
as a zip in memory and asserts the required runtime entries are present and
that Blender itself is not bundled (per the agreed rule: no top-level entry
name mentioning blender, no blender*.exe / blender-launcher*.exe anywhere;
img2roller's own blender_job.py is required and never a violation).
"""

import hashlib
import io
import fnmatch
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build  # noqa: E402  (pure helpers only)

REQUIRED_ENTRIES = [
    "python/python.exe",
    "python/pythonw.exe",
    "python/Lib/site-packages/numpy/__init__.py",
    "python/Lib/site-packages/cv2/__init__.py",
    "python/Lib/site-packages/PIL/__init__.py",
    "app/src/img2roller/__init__.py",
    "app/src/img2roller/blender_job.py",
    "app/src/img2roller/cli.py",
    "app/src/img2roller/gui/__init__.py",
    "app/src/img2roller/gui/app.py",
    "app/src/img2roller/gui/__main__.py",
    "app/assets/pin.stl",
    "图形界面.vbs",
    "生成滚轮.cmd",
    "img2roller.cmd",
    "卸载 img2roller.cmd",
]

REQUIRED_PATTERNS = [
    (re.compile(r"^python/python3\d\d\._pth$"), "python/python3XX._pth"),
    (re.compile(r"^python/python3\d\d\.zip$"), "python/python3XX.zip"),
]

# "Blender itself" must not be bundled; same rule as build_runtime.
FORBIDDEN_TOP_SUBSTRING = "blender"
FORBIDDEN_EXE_PATTERNS = ("blender*.exe", "blender-launcher*.exe")


def blender_violations(names: set[str]) -> list[str]:
    """Return payload entry names that look like bundled Blender itself.

    (1) any top-level entry (a root child) whose name mentions blender;
    (2) any file anywhere named blender*.exe / blender-launcher*.exe.
    img2roller's own sources (e.g. app/src/img2roller/blender_job.py,
    which drives the user-installed Blender) are never violations.
    """
    violations = []
    for name in sorted(names):
        base = name.rsplit("/", 1)[-1].lower()
        if "/" not in name and FORBIDDEN_TOP_SUBSTRING in base:
            violations.append(name)
        elif any(fnmatch.fnmatch(base, pattern) for pattern in FORBIDDEN_EXE_PATTERNS):
            violations.append(name)
    return violations


def verify(data: bytes) -> tuple[list[str], dict]:
    """Return (problems, stats) for the setup exe bytes."""
    stats: dict = {}
    problems: list[str] = []
    try:
        offset, end = build.payload_range(data)
    except ValueError as exc:
        return [str(exc)], stats
    stats["payload_offset"] = offset
    stats["payload_bytes"] = end - offset
    stats["total_bytes"] = len(data)
    stats["sha256"] = hashlib.sha256(data).hexdigest()
    try:
        with zipfile.ZipFile(io.BytesIO(data[offset:end])) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as exc:
        problems.append("负载不是有效的 zip：{}".format(exc))
        return problems, stats
    names = {info.filename for info in infos}
    stats["entries"] = len(infos)
    stats["uncompressed_bytes"] = sum(info.file_size for info in infos)
    for required in REQUIRED_ENTRIES:
        if required not in names:
            problems.append("缺少条目：" + required)
    for pattern, label in REQUIRED_PATTERNS:
        if not any(pattern.match(name) for name in names):
            problems.append("缺少条目（模式：{}）".format(label))
    offenders = blender_violations(names)
    if offenders:
        problems.append("负载中出现疑似捆绑 Blender 本体的条目：{}".format(
            "、".join(offenders[:5])))
    return problems, stats


def main(argv: list[str] | None = None) -> int:
    args = list(argv) if argv is not None else sys.argv[1:]
    if len(args) != 1:
        print("用法：python installer/verify_setup.py dist/img2roller-Setup-<版本>.exe")
        return 1
    path = Path(args[0])
    if not path.is_file():
        print("错误：文件不存在：{}".format(path))
        return 1
    data = path.read_bytes()
    problems, stats = verify(data)
    print("安装包：{}".format(path))
    print("整包大小：{:,} 字节".format(stats.get("total_bytes", len(data))))
    print("SHA-256：{}".format(stats.get("sha256", "-")))
    if stats:
        print("负载区间：[{:,}, {:,})，压缩后 {:,} 字节".format(
            stats["payload_offset"],
            stats["payload_offset"] + stats["payload_bytes"],
            stats["payload_bytes"]))
        print("负载条目：{} 个；解压后 {:,} 字节".format(
            stats.get("entries", 0), stats.get("uncompressed_bytes", 0)))
    if problems:
        print("校验失败：")
        for item in problems:
            print("  - " + item)
        return 1
    print("校验通过：必需条目齐全（含 blender_job.py），未发现捆绑 Blender 本体的条目。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
