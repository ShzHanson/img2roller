@echo off
rem img2roller graphical window launcher. ASCII only inside; the file NAME stays Chinese.
rem Starts the Tk window without a console (pythonw). Optional arguments, for example an
rem image path, are passed through to the program.
setlocal
set "PYTHONUTF8=1"
pushd "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] No .venv found next to this script.
    echo         Run setup_env.bat first, then start the window again.
    popd
    pause
    exit /b 1
)
if not exist ".venv\Scripts\pythonw.exe" (
    echo [ERROR] .venv\Scripts\pythonw.exe is missing.
    echo         Delete the .venv folder and run setup_env.bat again.
    popd
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m img2roller.gui %*
popd
exit /b 0
