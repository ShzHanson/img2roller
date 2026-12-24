"""Tests for :mod:`img2roller.runner` (Blender discovery and background jobs).

The whole file skips when no Blender executable can be found on this machine.
The ``run_job`` tests drive that real Blender with tiny throwaway scripts
written into ``tmp_path`` and passed via ``script=``, so they never depend on
``img2roller/blender_job.py`` actually existing.
"""
from __future__ import annotations

import json
from pathlib import Path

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
