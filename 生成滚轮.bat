@echo off
rem img2roller drag-and-drop launcher. ASCII only inside; the file NAME stays Chinese.
rem Drag one or more image files onto this .bat to generate a roller stamp per image.
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
pushd "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] No .venv found next to this script.
    echo         Run setup_env.bat first, then drag images onto this file again.
    pause
    exit /b 1
)

if "%~1"=="" (
    echo Usage: drag one or more image files ^(PNG / JPG / WebP^) onto this .bat.
    pause
    exit /b 1
)

set "COUNT=0"
for %%A in (%*) do (
    echo.
    echo === img2roller: %%~nxA ===
    ".venv\Scripts\python.exe" -m img2roller "%%~fA" -o "%~dp0out\%%~nA"
    if errorlevel 1 (
        echo [FAILED] %%~nxA - see the messages above.
    ) else (
        echo [DONE] %%~nxA
    )
    set /a COUNT+=1
)

echo.
echo All done: %COUNT% file^(s^) processed.
echo Output folder: %~dp0out  ^(one sub-folder per image^)
pause
exit /b 0
