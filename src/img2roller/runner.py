"""Locate a Blender executable and run the in-Blender job from plain Python.

The runner never imports ``bpy``.  It finds ``blender.exe``, launches the
in-Blender script ``blender_job.py`` in background mode with a JSON job file
written from a :class:`~img2roller.contracts.JobSpec`, and parses the stdout
line protocol ``IMG2ROLLER_JOB_OK <json>`` / ``IMG2ROLLER_JOB_FAILED <reason>``.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import contracts

__all__ = ["JobFailed", "RunnerResult", "find_blender", "gpu_flags", "run_job"]

#: Fixed Blender options: background mode, no user preferences or add-ons,
#: no auto-execution of scripts embedded in .blend files.
_BLENDER_FLAGS = ("-b", "--factory-startup", "--disable-autoexec")

#: stdout markers printed by the in-Blender job script.
_OK_MARKER = "IMG2ROLLER_JOB_OK"
_FAILED_MARKER = "IMG2ROLLER_JOB_FAILED"

#: How many trailing output lines error messages embed.
_TAIL_LINES = 30

#: On Windows, keep the Blender console window from popping up; 0 elsewhere.
_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class JobFailed(RuntimeError):
    """Raised when the Blender run produced no usable success line.

    Carries the decoded streams and the exit code so callers can inspect what
    actually happened; ``str()`` embeds the tail of the output for debugging.
    """

    def __init__(
        self,
        message: str,
        *,
        stdout: str = "",
        stderr: str = "",
        returncode: int = -1,
    ) -> None:
        super().__init__(message)
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


@dataclass
class RunnerResult:
    """Outcome of one successful Blender job run."""

    returncode: int
    stdout: str
    stderr: str
    seconds: float
    #: the JSON object that followed the last ``IMG2ROLLER_JOB_OK`` marker
    stats: dict[str, Any]


def _tail(text: str, lines: int = _TAIL_LINES) -> str:
    """Return the last ``lines`` lines of ``text`` (for error messages)."""
    return "\n".join(text.splitlines()[-lines:])


def _decode_stream(value: bytes | str | None) -> str:
    """Decode a captured subprocess stream with ``errors="replace"``."""
    if not value:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _entry_location(read: Any) -> str:
    """Install directory advertised by one uninstall-registry entry.

    ``read(name)`` returns one string value of the entry (or ``""``).  An
    entry that advertises neither ``InstallLocation`` nor ``DisplayIcon``
    yields ``""`` and contributes nothing: the previous fallback turned an
    empty location into ``.\\blender.exe``, i.e. a ``blender.exe`` sitting in
    whatever the current directory happens to be.
    """
    location = read("InstallLocation").strip()
    if not location:
        icon = read("DisplayIcon").strip()
        if icon:
            location = str(Path(icon.split(",")[0].strip().strip('"')).parent)
    return location


def _registry_candidates() -> list[str]:
    """blender.exe paths advertised in the Windows uninstall registry.

    Scans ``HKLM``/``HKCU`` under both the native and the ``WOW6432Node``
    uninstall views; entries whose ``DisplayName`` starts with ``Blender``
    contribute ``<InstallLocation>\\blender.exe`` (falling back to the
    directory of ``DisplayIcon``; entries with neither are skipped).  Best
    effort: missing registry access or non-Windows platforms contribute
    nothing.
    """
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []

    def read_str(key: Any, name: str) -> str:
        try:
            value, _value_type = winreg.QueryValueEx(key, name)
        except OSError:
            return ""
        return value if isinstance(value, str) else ""

    found: list[str] = []
    views = (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
    )
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in views:
            try:
                uninstall = winreg.OpenKey(hive, view)
            except OSError:
                continue
            with uninstall:
                index = 0
                while True:
                    try:
                        entry_name = winreg.EnumKey(uninstall, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        entry = winreg.OpenKey(uninstall, entry_name)
                    except OSError:
                        continue
                    with entry:
                        if not read_str(entry, "DisplayName").startswith("Blender"):
                            continue
                        location = _entry_location(lambda name: read_str(entry, name))
                        if location:
                            found.append(str(Path(location) / "blender.exe"))
    return found


def _glob_candidates() -> list[str]:
    """blender.exe paths under the default Windows installation folder."""
    return sorted(glob.glob(r"C:\Program Files\Blender Foundation\*\blender.exe"))


def find_blender(explicit: str | None = None) -> str:
    """Find a blender executable; existence check only, never launched.

    Search order:
      1. ``explicit`` -- must be an existing file (``~`` is expanded),
         else ``FileNotFoundError``;
      2. environment variables ``IMG2ROLLER_BLENDER`` then ``BLENDER_PATH``
         (only honoured when they point at an existing file; ``~`` expanded);
      3. ``shutil.which("blender")``;
      4. the Windows uninstall registry (HKLM and HKCU, both views);
      5. ``C:\\Program Files\\Blender Foundation\\*\\blender.exe``.

    Returns an absolute, resolved path as a string (relative inputs are
    resolved against the caller's current directory).  Raises
    ``FileNotFoundError`` when nothing usable turns up.
    """
    if explicit is not None:
        explicit_path = Path(explicit).expanduser()
        if explicit_path.is_file():
            return str(explicit_path.resolve())
        raise FileNotFoundError(f"Blender executable not found at the given path: {explicit}")

    candidates: list[str] = []
    for var in ("IMG2ROLLER_BLENDER", "BLENDER_PATH"):
        value = os.environ.get(var)
        if value and value.strip():
            candidates.append(value.strip())
    which = shutil.which("blender")
    if which:
        candidates.append(which)
    candidates.extend(_registry_candidates())
    candidates.extend(_glob_candidates())

    for candidate in candidates:
        candidate_path = Path(candidate).expanduser()
        if candidate and candidate_path.is_file():
            return str(candidate_path.resolve())
    raise FileNotFoundError(
        "Could not find blender.exe automatically.  Pass the path explicitly "
        "(--blender <path>) or set the IMG2ROLLER_BLENDER environment variable "
        "to the blender executable.\n"
        "未找到 blender.exe：请用命令行参数 --blender 或环境变量 IMG2ROLLER_BLENDER 指定路径。"
    )


def gpu_flags(backend: str | None) -> list[str]:
    """Blender options that select the GPU backend.

    Blender 5 defaults to Vulkan; on integrated graphics that can lose the
    device on a big mesh (measured: Intel Iris Xe, Blender 5.3, 1.7 M
    triangles: empty or half-drawn previews at >= 1280x960,
    ``VK_ERROR_DEVICE_LOST``) while OpenGL renders the same frames complete.
    Blender falls back to its default backend where the requested one is
    unavailable.  The backend is accepted case-insensitively ("OpenGL" works).
    macOS has neither backend, so nothing is passed there for either value.
    """
    if backend in (None, "", "default"):
        return []
    normalized = backend.strip().lower()
    if normalized not in ("opengl", "vulkan"):
        raise ValueError(f"unknown gpu backend: {backend!r}")
    if sys.platform == "darwin":
        return []
    return ["--gpu-backend", normalized]


def run_job(
    job: contracts.JobSpec,
    *,
    blender: str | None = None,
    timeout: float = 900.0,
    script: str | Path | None = None,
    gpu_backend: str | None = "opengl",
) -> RunnerResult:
    """Run ``script`` inside background Blender for ``job`` and parse its stats.

    Writes the job as JSON into a temporary directory, invokes::

        blender -b --factory-startup --disable-autoexec [--gpu-backend opengl] -P <script> -- <job.json>

    and decodes both output streams as UTF-8 (with ``errors="replace"``).  The
    subprocess runs with the job JSON's directory as its working directory, so
    the ``script`` and ``blender`` inputs are resolved to absolute paths
    against the *caller's* working directory before the command is built.
    Nothing from the parent environment whose name starts with ``PYTHON`` is
    passed to Blender (a poisoned ``PYTHONPATH`` must not reach Blender's own
    interpreter).

    Success is decided solely by the protocol line ``IMG2ROLLER_JOB_OK <json>``:
    the JSON payload of the last such line becomes ``RunnerResult.stats``.  If
    Blender exits non-zero *after* printing that line the run still counts as
    successful, but the exit code is reported in ``RunnerResult.returncode``
    for callers that care.  Raises ``FileNotFoundError`` when the script file
    is missing (the in-Blender ``blender_job.py`` may not exist yet),
    ``TimeoutError`` when ``timeout`` seconds elapse (the message embeds the
    tail of whatever Blender printed), and :class:`JobFailed` when no success
    line is printed, its JSON cannot be parsed, or the payload is not a JSON
    object.
    """
    if script is None:
        script = Path(__file__).with_name("blender_job.py")
    script_path = Path(script).expanduser()
    if not script_path.is_file():
        raise FileNotFoundError(
            f"Blender job script not found: {script_path}.  It is provided by the "
            "img2roller.blender_job module, which has not been written yet."
        )
    script_path = script_path.resolve()
    blender_exe = str(Path(find_blender(blender)).expanduser().resolve())
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PYTHON")}

    with tempfile.TemporaryDirectory(prefix="img2roller_job_") as tmp:
        job_json = Path(tmp) / "job.json"
        job.write_json(job_json)
        command = [
            blender_exe,
            *_BLENDER_FLAGS,
            *gpu_flags(gpu_backend),
            "-P",
            str(script_path),
            "--",
            str(job_json),
        ]
        started = time.monotonic()
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                timeout=timeout,
                creationflags=_CREATION_FLAGS,
                cwd=str(job_json.parent),
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            details = [f"Blender job did not finish within {timeout} seconds."]
            stdout_tail = _tail(_decode_stream(exc.stdout))
            stderr_tail = _tail(_decode_stream(exc.stderr))
            if stdout_tail:
                details.append("--- last stdout lines ---")
                details.append(stdout_tail)
            if stderr_tail:
                details.append("--- last stderr lines ---")
                details.append(stderr_tail)
            raise TimeoutError("\n".join(details)) from exc
        seconds = time.monotonic() - started

    stdout = completed.stdout.decode("utf-8", errors="replace")
    stderr = completed.stderr.decode("utf-8", errors="replace")

    ok_payload: str | None = None
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith(_OK_MARKER):  # keep the last occurrence
            ok_payload = stripped[len(_OK_MARKER):].strip()
    if ok_payload is None:
        failed_line = ""
        for line in stdout.splitlines():
            stripped = line.strip()
            if stripped.startswith(_FAILED_MARKER):
                failed_line = stripped
        details = [
            f"Blender job failed (returncode={completed.returncode}); "
            f"no '{_OK_MARKER}' line was printed to stdout."
        ]
        if failed_line:
            details.append(failed_line)
        details.append("--- last stdout lines ---")
        details.append(_tail(stdout))
        details.append("--- last stderr lines ---")
        details.append(_tail(stderr))
        raise JobFailed(
            "\n".join(details),
            stdout=stdout,
            stderr=stderr,
            returncode=completed.returncode,
        )
    try:
        stats = json.loads(ok_payload)
    except json.JSONDecodeError as exc:
        raise JobFailed(
            f"Could not parse the JSON after '{_OK_MARKER}': {ok_payload!r} ({exc})\n"
            f"--- last stdout lines ---\n{_tail(stdout)}",
            stdout=stdout,
            stderr=stderr,
            returncode=completed.returncode,
        ) from exc
    if not isinstance(stats, dict):
        raise JobFailed(
            f"The payload after '{_OK_MARKER}' is not a JSON object: {ok_payload!r}\n"
            f"--- last stdout lines ---\n{_tail(stdout)}",
            stdout=stdout,
            stderr=stderr,
            returncode=completed.returncode,
        )

    return RunnerResult(
        returncode=completed.returncode,
        stdout=stdout,
        stderr=stderr,
        seconds=seconds,
        stats=stats,
    )
