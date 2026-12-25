@echo off
rem img2roller drag-and-drop launcher for the bundled runtime. ASCII only inside;
rem the file NAME stays Chinese. Same safety rules as the repo generator .bat:
rem every argument is echoed and passed INSIDE QUOTES and delayed expansion stays
rem OFF, so a dragged file named "x&calc.png" can never run as a command and
rem names containing ! stay intact.
setlocal
chcp 65001 >nul
pushd "%~dp0"

if not exist "python\python.exe" (
    echo [ERROR] python\python.exe is missing next to this script.
    echo         The bundled runtime seems broken or incomplete.
    popd
    pause
    exit /b 1
)

if "%~1"=="" (
    echo Usage: drag one or more image files ^(PNG / JPG / WebP^) onto this .cmd.
    echo Or double-click the GUI launcher in this folder instead
    echo ^(the Chinese-named .vbs file^).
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
        "python\python.exe" -X utf8 -m img2roller "%%~fA" -o "%~dp0out\%%~nA"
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
