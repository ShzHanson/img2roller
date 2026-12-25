from __future__ import annotations

"""Fast tests for installer/build.py pure helpers.

No compiling, no real runtime directory: these only exercise the payload
footer format shared between installer/build.py and installer/Installer.cs.
"""

import struct
import sys
from pathlib import Path

INSTALLER_DIR = Path(__file__).resolve().parents[1] / "installer"
sys.path.insert(0, str(INSTALLER_DIR))

import build  # noqa: E402


def test_footer_round_trip():
    exe = b"MZ" + b"\x00" * 100
    payload = b"PK\x03\x04abcd"
    data = build.append_payload(exe, payload)
    assert build.read_footer(data) == (102, b"IMG2ROL1")
    assert len(data) == 102 + len(payload) + 16


def test_footer_survives_trailing_bytes():
    exe = b"MZ" + b"\x00" * 100
    payload = b"PK\x03\x04abcd"
    data = build.append_payload(exe, payload) + b"\x00" * 5000
    # Simulates a certificate table appended by Authenticode signing.
    assert build.read_footer(data) == (102, b"IMG2ROL1")


def test_corrupt_setup_is_rejected():
    no_magic = b"MZ" + b"\x00" * 100
    try:
        build.read_footer(no_magic)
    except ValueError:
        pass
    else:
        raise AssertionError("没有魔数时应抛出 ValueError")
    zero_offset = b"MZ" + b"\x00" * 100 + struct.pack("<Q", 0) + b"IMG2ROL1"
    try:
        build.read_footer(zero_offset)
    except ValueError:
        pass
    else:
        raise AssertionError("偏移为 0 时应抛出 ValueError")
    huge_offset = b"MZ" + b"\x00" * 100 + struct.pack("<Q", 10 ** 9) + b"IMG2ROL1"
    try:
        build.read_footer(huge_offset)
    except ValueError:
        pass
    else:
        raise AssertionError("偏移大于文件长度时应抛出 ValueError")


def test_installer_cs_uses_same_magic_and_names():
    cs = (INSTALLER_DIR / "Installer.cs").read_text(encoding="utf-8")
    assert "IMG2ROL1" in cs
    assert "pythonw.exe" in cs
    assert "-m img2roller.gui" in cs
    assert "Uninstall\\img2roller" in cs
    # csc from .NET Framework 4 only speaks C# 5: no string interpolation.
    assert '$"' not in cs


def test_uninstall_script_is_ascii_crlf_and_precise():
    raw = (INSTALLER_DIR / "files" / "卸载 img2roller.cmd").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")          # no BOM
    assert raw.count(b"\n") == raw.count(b"\r\n")        # CRLF only
    text = raw.decode("ascii")                            # pure ASCII content
    assert "chcp 65001 >nul" in text                       # the list is UTF-8
    assert "Remove-Item -LiteralPath" in text               # UTF-8-safe deletion
    assert "IMG2ROLLER_DIR" in text and "IMG2ROLLER_LIST" in text
    assert "Get-Process -Name python,pythonw" in text       # refuse while running
    assert "goto still-running" in text and "goto locked" in text
    assert "if exist \"%~dp0python\\\" goto locked" in text  # verify after delete
    assert "img2roller is still RUNNING" in text
    assert text.count("exit /b 1") >= 2                     # both refusal paths
    assert '(goto) 2>nul & del /f /q "%~f0"' in text       # self-delete
    # the fallback for /f loop deletes exact listed paths only - no wildcards
    fallback = [l for l in text.splitlines() if "for /f" in l and "del /f /q" in l]
    assert len(fallback) == 1 and "*" not in fallback[0]
    assert "for /d %%D in" in text                         # .staging-/.old- stay
    assert 'del /f /q "%~dp0uninstall-list.txt"' in text   # list removed last
    # no wildcard deletes: user files (*.txt/*.cmd/*.vbs) must never go
    for wildcard in ('"%~dp0*.txt"', '"%~dp0*.vbs"', '"%~dp0*.cmd"'):
        assert wildcard not in text




def test_installer_r6_r7_r8_markers():
    cs = (INSTALLER_DIR / "Installer.cs").read_text(encoding="utf-8")
    # R6: step-1 failures roll back, and the message matches reality
    assert cs.count("RollBack(oldDir, dir)") >= 2
    assert "可能正在运行" not in cs
    assert "正在使用该目录中的文件" in cs
    # R7: only-installer-owned leftovers (out/, .staging-*, .old-* dirs) pass;
    #     out/ is matched case-insensitively (R9c)
    assert 'string.Equals(name, "out", StringComparison.OrdinalIgnoreCase)' in cs
    # R8: the uninstall list covers the installer-owned root files
    for name in ("图形界面.vbs", "img2roller.ico", "runtime-manifest.json",
                 ".img2roller-runtime", "第三方组件与许可.txt"):
        assert name in cs
