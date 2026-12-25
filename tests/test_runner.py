"""Tests for :mod:`img2roller.runner` (Blender discovery and background jobs).

The whole file skips when no Blender executable can be found on this machine.
The ``run_job`` tests drive that real Blender with tiny throwaway scripts
written into ``tmp_path`` and passed via ``script=``, so they never depend on
``img2roller/blender_job.py`` actually existing.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from img2roller import contracts, runner
from img2roller.runner import JobFailed, RunnerResult, find_blender, run_job

try:
    _BLENDER = find_blender()
except FileNotFoundError:
    _BLENDER = None

pytestmark = pytest.mark.skipif(
    _BLENDER is None, reason="no Blender executable found on this machine"
)


def _make_job(tmp_path: Path) -> contracts.JobSpec:
    """Build a minimal valid job whose outputs land inside ``tmp_path``."""
    return contracts.JobSpec(
        name="runner-test",
        body=contracts.BodySpec(),
        relief=contracts.ReliefSpec(),
        components=[],
        outputs=contracts.Outputs(stl=str(tmp_path / "out.stl")),
    )


def _write_script(tmp_path: Path, name: str, body: str) -> Path:
    """Write a throwaway in-Blender script and return its path."""
    script = tmp_path / name
    script.write_text(body, encoding="utf-8")
    return script


def test_find_blender_finds_and_validates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """find_blender returns an existing file, rejects a bad path, honours the env var."""
    found = find_blender()
    assert Path(found).is_file()

    with pytest.raises(FileNotFoundError):
        find_blender("Z:/nope/blender.exe")

    fake = tmp_path / "my_blender.exe"
    fake.write_bytes(b"")
    monkeypatch.setenv("IMG2ROLLER_BLENDER", str(fake))
    assert Path(find_blender()) == fake


def test_run_job_parses_ok_line(tmp_path: Path) -> None:
    """A script printing the OK marker yields a RunnerResult with parsed stats."""
    script = _write_script(
        tmp_path,
        "ok_job.py",
        "print('[job] hello')\n"
        "print('IMG2ROLLER_JOB_OK {\"triangles\": 3, \"warnings\": []}')\n",
    )
    result = run_job(_make_job(tmp_path), script=script)
    assert isinstance(result, RunnerResult)
    assert result.returncode == 0
    assert result.stats["triangles"] == 3
    assert result.stats["warnings"] == []
    assert result.seconds > 0


def test_run_job_raises_on_failed_line(tmp_path: Path) -> None:
    """A FAILED marker line turns into JobFailed carrying the captured output."""
    script = _write_script(
        tmp_path,
        "failed_job.py",
        "import sys\n"
        "print('IMG2ROLLER_JOB_FAILED boom')\n"
        "sys.exit(1)\n",
    )
    with pytest.raises(JobFailed) as excinfo:
        run_job(_make_job(tmp_path), script=script)
    assert "boom" in str(excinfo.value)
    assert isinstance(excinfo.value.stdout, str) and excinfo.value.stdout
    assert isinstance(excinfo.value.stderr, str)
    assert isinstance(excinfo.value.returncode, int)


def test_run_job_raises_on_crash_without_protocol(tmp_path: Path) -> None:
    """A script that crashes without any protocol line still raises JobFailed."""
    script = _write_script(tmp_path, "crash_job.py", "raise RuntimeError('kaboom')\n")
    with pytest.raises(JobFailed) as excinfo:
        run_job(_make_job(tmp_path), script=script)
    assert "kaboom" in str(excinfo.value)


def test_run_job_decodes_utf8_output(tmp_path: Path) -> None:
    """Non-ASCII script output survives the utf-8 decode of the captured stdout."""
    marker = "滚章测试通过"
    script = _write_script(
        tmp_path,
        "utf8_job.py",
        "import sys\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        "print('已生成 " + marker + " 没问题')\n"
        "print('IMG2ROLLER_JOB_OK {}')\n",
    )
    result = run_job(_make_job(tmp_path), script=script)
    assert "已生成" in result.stdout
    assert marker in result.stdout


def test_run_job_missing_default_script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """run_job without ``script=`` raises FileNotFoundError when blender_job.py is absent.

    The default script path is derived from the runner module's ``__file__``;
    this test points that attribute at a nonexistent file, so it stays valid
    whether or not the real blender_job.py has been written yet.
    """
    monkeypatch.setattr(runner, "__file__", str(tmp_path / "missing" / "blender_job.py"))
    with pytest.raises(FileNotFoundError) as excinfo:
        run_job(_make_job(tmp_path))
    assert "blender_job" in str(excinfo.value)


def test_gpu_flags_matrix() -> None:
    """None/""/default mean "let Blender choose"; vulkan passes through; junk raises."""
    assert runner.gpu_flags(None) == []
    assert runner.gpu_flags("") == []
    assert runner.gpu_flags("default") == []
    assert runner.gpu_flags("vulkan") == ["--gpu-backend", "vulkan"]
    with pytest.raises(ValueError):
        runner.gpu_flags("metal")


def test_gpu_flags_opengl_platform_dependent(monkeypatch: pytest.MonkeyPatch) -> None:
    """opengl is passed on this platform, dropped on macOS (neither backend exists)."""
    monkeypatch.setattr(runner.sys, "platform", "darwin")
    assert runner.gpu_flags("opengl") == []
    monkeypatch.setattr(runner.sys, "platform", "win32")
    assert runner.gpu_flags("opengl") == ["--gpu-backend", "opengl"]


def test_gpu_flags_accepts_case_insensitive_backend() -> None:
    """"OpenGL"/"VULKAN" are accepted and normalized to Blender's lowercase flag."""
    assert runner.gpu_flags("OpenGL") == ["--gpu-backend", "opengl"]
    assert runner.gpu_flags("VULKAN") == ["--gpu-backend", "vulkan"]
    with pytest.raises(ValueError):
        runner.gpu_flags("Metal")


def test_gpu_flags_darwin_drops_both_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    """macOS has neither backend: opengl AND vulkan both become no flags."""
    monkeypatch.setattr(runner.sys, "platform", "darwin")
    assert runner.gpu_flags("opengl") == []
    assert runner.gpu_flags("vulkan") == []
    monkeypatch.setattr(runner.sys, "platform", "win32")
    assert runner.gpu_flags("vulkan") == ["--gpu-backend", "vulkan"]


def test_registry_entry_without_location_or_icon_contributes_nothing() -> None:
    """A Blender uninstall entry with empty InstallLocation AND DisplayIcon is skipped.

    The old fallback turned an empty location into ".\\blender.exe" (the
    current directory), so an unrelated blender.exe in the cwd could be picked
    up.  The per-entry logic lives in the extracted _entry_location helper.
    """
    assert runner._entry_location(lambda name: "") == ""

    icon_only = lambda name: {"DisplayIcon": r'"C:\Blender\blender.exe",0'}.get(name, "")
    assert runner._entry_location(icon_only) == r"C:\Blender"

    location_only = lambda name: {"InstallLocation": r"C:\Program Files\Blender"}.get(name, "")
    assert runner._entry_location(location_only) == r"C:\Program Files\Blender"


def test_find_blender_resolves_relative_and_home_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relative and ~ paths come back absolute and resolved.

    run_job starts Blender with the job temp directory as its cwd, so a
    relative path handed to CreateProcess (or to -P) would be resolved in the
    wrong directory; find_blender must therefore never return one.
    """
    fake = tmp_path / "my_blender.exe"
    fake.write_bytes(b"")
    monkeypatch.chdir(tmp_path)

    found = find_blender("my_blender.exe")
    assert Path(found).is_absolute()
    assert Path(found) == fake.resolve()

    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("IMG2ROLLER_BLENDER", "~/my_blender.exe")
    found_home = find_blender()
    assert Path(found_home).is_absolute()
    assert Path(found_home) == fake.resolve()


def test_run_job_accepts_relative_script_from_other_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative -P script resolves against the caller's cwd, not the job's temp cwd."""
    _write_script(tmp_path, "ok_rel_job.py", "print('IMG2ROLLER_JOB_OK {}')\n")
    monkeypatch.chdir(tmp_path)  # job temp cwd is created elsewhere by run_job
    result = run_job(_make_job(tmp_path), script="ok_rel_job.py")
    assert result.stats == {}


def test_run_job_accepts_relative_blender_path_from_other_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A relative blender path resolves against the caller's cwd, not the job's temp cwd.

    The caller's cwd is put on the same drive as the real Blender (os.path.relpath
    cannot cross drives) but stays far away from run_job's temp job directory.
    """
    script = _write_script(tmp_path, "ok_job.py", "print('IMG2ROLLER_JOB_OK {}')\n")
    drive = Path(_BLENDER).anchor
    relative = os.path.relpath(_BLENDER, drive)
    monkeypatch.chdir(drive)
    result = run_job(_make_job(tmp_path), script=script, blender=relative)
    assert result.stats == {}


def test_run_job_timeout_message_contains_output_tail(tmp_path: Path) -> None:
    """TimeoutError embeds the tail of what Blender printed before being killed."""
    script = _write_script(
        tmp_path,
        "slow_job.py",
        "import time\n"
        "print('TIMEOUT_TAIL_CANARY_12345', flush=True)\n"
        "time.sleep(60)\n",
    )
    with pytest.raises(TimeoutError) as excinfo:
        run_job(_make_job(tmp_path), script=script, timeout=8.0)
    message = str(excinfo.value)
    assert "did not finish within" in message
    assert "TIMEOUT_TAIL_CANARY_12345" in message


def test_run_job_rejects_non_object_ok_payload(tmp_path: Path) -> None:
    """An OK marker whose JSON payload is not an object raises JobFailed."""
    script = _write_script(
        tmp_path,
        "list_job.py",
        "print('IMG2ROLLER_JOB_OK [1, 2, 3]')\n",
    )
    with pytest.raises(JobFailed) as excinfo:
        run_job(_make_job(tmp_path), script=script)
    assert "not a JSON object" in str(excinfo.value)
    assert "[1, 2, 3]" in str(excinfo.value)


#: In-Blender probe shared by the poison tests: it reports every environment
#: variable Blender actually received whose name starts with ``PYTHON`` or
#: whose name/value carries the poison marker, then the standard OK line.
_POISON_PROBE = (
    "import json, os\n"
    "seen = sorted(k for k, v in os.environ.items()\n"
    "              if k.upper().startswith('PYTHON') or 'IMG2ROLLER_POISON_TEST' in k + v)\n"
    "print('POISONLEAK ' + json.dumps(seen))\n"
    "print('IMG2ROLLER_JOB_OK {}')\n"
)


def _poison_seen(stdout: str) -> list[str]:
    """Parse the ``POISONLEAK <json>`` line the probe printed inside Blender."""
    for line in stdout.splitlines():
        if line.startswith("POISONLEAK "):
            return json.loads(line[len("POISONLEAK "):])
    raise AssertionError(f"no POISONLEAK line in Blender stdout:\n{stdout[-2000:]}")


def test_run_job_does_not_leak_python_env_to_blender(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A poisoned PYTHONPATH must never reach Blender's own interpreter.

    The control variable proves the probe really reads Blender's environment:
    its name carries the poison marker but is not ``PYTHON*``, so the runner
    keeps it -- if the probe reported nothing at all, this test would pass
    vacuously even for a runner that never strips.  The reported list must
    therefore be exactly the control variable, with no ``PYTHON*`` name in it.
    """
    script = _write_script(tmp_path, "envprobe_job.py", _POISON_PROBE)
    poison = tmp_path / "IMG2ROLLER_POISON_TEST" / "poisoned"
    monkeypatch.setenv("PYTHONPATH", str(poison))
    monkeypatch.setenv("IMG2ROLLER_POISON_TEST_CONTROL", "1")
    result = run_job(_make_job(tmp_path), script=script)
    assert _poison_seen(result.stdout) == ["IMG2ROLLER_POISON_TEST_CONTROL"]


def test_poison_probe_detects_a_leaking_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe above must catch a runner that skips the PYTHON* stripping.

    ``leaking_run`` wraps the real ``subprocess.run`` in memory (no source
    file is touched) and copies the caller's PYTHONPATH into the stripped
    environment dict, so Blender sees it.  Together with the clean-runner
    test this proves the probe is sensitive: a leaking runner is reported,
    a clean one is not, so the test above cannot pass vacuously.
    """
    script = _write_script(tmp_path, "envprobe_job.py", _POISON_PROBE)
    poison = tmp_path / "IMG2ROLLER_POISON_TEST" / "poisoned"
    monkeypatch.setenv("PYTHONPATH", str(poison))
    monkeypatch.setenv("IMG2ROLLER_POISON_TEST_CONTROL", "1")

    real_run = runner.subprocess.run

    def leaking_run(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("env") is not None and "PYTHONPATH" in os.environ:
            kwargs["env"]["PYTHONPATH"] = os.environ["PYTHONPATH"]
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", leaking_run)
    result = run_job(_make_job(tmp_path), script=script)
    seen = _poison_seen(result.stdout)
    assert "PYTHONPATH" in seen
    assert "IMG2ROLLER_POISON_TEST_CONTROL" in seen


def _argv_from_stdout(stdout: str) -> list[str]:
    """Parse the ``ARGV <json>`` line a probe script printed inside Blender."""
    for line in stdout.splitlines():
        if line.startswith("ARGV "):
            return json.loads(line[len("ARGV "):])
    raise AssertionError(f"no ARGV line in Blender stdout:\n{stdout[-2000:]}")


def test_run_job_passes_gpu_backend_by_default(tmp_path: Path) -> None:
    """run_job injects ``--gpu-backend opengl`` by default and omits it for None.

    The probe script echoes Blender's own sys.argv, so the assertion sees the
    real command line the runner built.
    """
    script = _write_script(
        tmp_path,
        "argv_job.py",
        "import json, sys\n"
        "print('ARGV ' + json.dumps(sys.argv))\n"
        "print('IMG2ROLLER_JOB_OK {}')\n",
    )
    job = _make_job(tmp_path)

    argv_default = _argv_from_stdout(run_job(job, script=script).stdout)
    assert "--gpu-backend" in argv_default
    assert argv_default[argv_default.index("--gpu-backend") + 1] == "opengl"

    argv_none = _argv_from_stdout(run_job(job, script=script, gpu_backend=None).stdout)
    assert "--gpu-backend" not in argv_none
