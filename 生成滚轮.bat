@echo off
rem img2roller drag-and-drop launcher. ASCII only inside; the file NAME stays Chinese.
rem Drag one or more image files onto this .bat to generate a roller stamp per image.
rem Every file name is echoed and passed INSIDE QUOTES and delayed expansion stays OFF:
rem a dragged file named "x&calc.png" must never let cmd re-parse part of its name
rem as a command, and names containing ! must stay intact.
rem The folder test appends \* (a quoted trailing backslash alone also matches files).
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
pushd "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] No .venv found next to this script.
    echo         Run setup_env.bat first, then drag images onto this file again.
    popd
    pause
    exit /b 1
)

if "%~1"=="" (
    echo Usage: drag one or more image files ^(PNG / JPG / WebP^) onto this .bat.
    popd
    pause
    exit /b 1
)

set /a COUNT=0
set /a FAILED=0
for %%A in (%*) do (
    echo.
    echo === img2roller: "%%~nxA" ===
    if exist "%%~fA\*" (
        echo [SKIPPED] "%%~nxA" is a folder, not a picture.
        set /a FAILED+=1
    ) else if not exist "%%~fA" (
        echo [SKIPPED] "%%~nxA" not found.
        set /a FAILED+=1
    ) else (
        ".venv\Scripts\python.exe" -m img2roller "%%~fA" -o "%~dp0out\%%~nA"
        if errorlevel 1 (
            echo [FAILED] "%%~nxA" - see the messages above.
            set /a FAILED+=1
        ) else (
            echo [DONE] "%%~nxA"
        )
    )
    set /a COUNT+=1
)

echo.
echo All done: %COUNT% file^(s^) processed, %FAILED% failed.
echo Output folder: %~dp0out  ^(one sub-folder per image^)
popd
if %FAILED% GTR 0 (
    pause
    exit /b 1
)
pause
exit /b 0
