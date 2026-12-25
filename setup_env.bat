@echo off
rem img2roller one-shot environment setup for Windows. ASCII only.
rem Idempotent: safe to run again, an existing .venv is reused.
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

echo === img2roller environment setup ===
echo.

rem ---- [1/4] virtual environment -------------------------------------------
if exist "%~dp0.venv\Scripts\python.exe" (
    echo [1/4] Found existing .venv, reusing it.
    goto venv_ok
)

echo [1/4] Creating virtual environment .venv ...
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -m venv "%~dp0.venv"
    if errorlevel 1 goto venv_fail
    goto venv_ok
)
where python >nul 2>nul
if not errorlevel 1 (
    python -m venv "%~dp0.venv"
    if errorlevel 1 goto venv_fail
    goto venv_ok
)
echo ERROR: Python was not found. Install Python 3.11 or newer from
echo        https://www.python.org/downloads/ and tick "Add python.exe to
echo        PATH" in the installer, then run this script again.
exit /b 1

:venv_fail
echo ERROR: could not create the .venv virtual environment.
exit /b 1

:venv_ok

rem ---- verify the venv interpreter is new enough ---------------------------
rem (%~dp0 so this works no matter which directory the script was started from)
"%~dp0.venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
    echo ERROR: the .venv was created with an older Python. img2roller needs Python 3.11 or newer.
    echo        Delete the .venv folder, install a newer Python and run this script again.
    exit /b 1
)

rem ---- [2/4] install the project (editable) + dependencies -----------------
echo [2/4] Installing img2roller and dependencies ...
pushd "%~dp0"
if defined PIP_INDEX_URL (
    echo        Using PIP_INDEX_URL from your environment.
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -e ".[dev]"
) else (
    echo        Using mirror: https://pypi.tuna.tsinghua.edu.cn/simple
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple -e ".[dev]"
)
if errorlevel 1 (
    popd
    echo ERROR: pip install failed. Check your network, or set the
    echo        PIP_INDEX_URL environment variable to a reachable mirror.
    echo        If pip itself is missing, run:
    echo        .venv\Scripts\python.exe -m ensurepip --upgrade
    exit /b 1
)
popd

rem ---- [3/4] verify Python dependencies ------------------------------------
echo [3/4] Verifying Python dependencies ...
"%~dp0.venv\Scripts\python.exe" -c "import numpy, cv2, PIL; print('deps ok')"
if errorlevel 1 (
    echo ERROR: numpy / OpenCV / Pillow did not import correctly.
    exit /b 1
)

rem ---- optional: tkinter for the graphical window (warning only, not fatal) -------
"%~dp0.venv\Scripts\python.exe" -c "import tkinter" >nul 2>nul
if errorlevel 1 (
    echo WARNING: this Python ships without tkinter, so the graphical window will
    echo          not start. Reinstall Python 3.11 or newer from python.org ^(tcl/tk is
    echo          ticked by default in its installer^). The command line and the
    echo          drag-and-drop launcher are not affected.
)
rem ---- [4/4] verify Blender (warning only, not fatal) ----------------------
echo [4/4] Looking for blender.exe ...
"%~dp0.venv\Scripts\python.exe" -c "import img2roller.runner as r; print(r.find_blender())"
if errorlevel 1 (
    echo WARNING: blender.exe was not found automatically. STL modeling will
    echo          not work until you install Blender ^(any recent version,
    echo          the project is tested with 5.3.1^) or set the environment
    echo          variable IMG2ROLLER_BLENDER to the full path of blender.exe.
)

echo.
echo === Setup done. ===
echo Next step: drag one or more images onto the launcher .bat in this
echo folder (the .bat with the Chinese name), or read README.md for the
echo command-line usage and all options.
exit /b 0
