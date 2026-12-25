@echo off
rem Uninstall helper for the bundled img2roller runtime.  Pure ASCII, CRLF.
rem Steps: refuse while img2roller still runs from this install (checked by
rem executable path prefix, so other Python installs are irrelevant); remove
rem runtime trees, listed files, then Start Menu/shortcuts/registry once
rem python\ and app\ are really gone; delete uninstall-list.txt last and
rem self-delete at the very end.
rem USER DATA IS PRESERVED: the "out" folder is kept and the final "rmdir"
rem is deliberately NOT recursive.  Paths reach PowerShell through
rem IMG2ROLLER_* environment variables so quotes/specials stay safe.  The
rem UTF-8 list is read by PowerShell (cmd code pages mangle non-ASCII
rem paths); a pure-ASCII fallback loop covers ASCII-named entries.
setlocal
chcp 65001 >nul
set "INST=%~dp0"
if "%INST:~-1%"=="\" set "INST=%INST:~0,-1%"
set "IMG2ROLLER_DIR=%INST%"
set "IMG2ROLLER_LIST=%INST%\uninstall-list.txt"

echo [1/6] Checking whether img2roller is still running ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { $run = @(Get-Process -Name python,pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($env:IMG2ROLLER_DIR + '\python\', [StringComparison]::OrdinalIgnoreCase) }); if ($run.Count -gt 0) { exit 1 } exit 0 } catch { exit 2 }" >nul 2>&1
if "%ERRORLEVEL%"=="1" goto still-running

echo [2/6] Removing the runtime trees (python, app, leftovers) ...
rd /s /q "%~dp0python" 2>nul
rd /s /q "%~dp0app" 2>nul
for /d %%D in ("%~dp0.staging-*" "%~dp0.old-*") do rd /s /q "%%~D" 2>nul
del /f /q "%~dp0img2roller.ico" 2>nul
del /f /q "%~dp0runtime-manifest.json" 2>nul
del /f /q "%~dp0.img2roller-runtime" 2>nul

echo [3/6] Deleting files from uninstall-list.txt (shortcuts come later) ...
if exist "%~dp0uninstall-list.txt" (
    rem cmd code pages mangle non-ASCII paths; PowerShell reads UTF-8 reliably
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-Content -LiteralPath $env:IMG2ROLLER_LIST -Encoding UTF8 | Where-Object { -not $_.ToLower().EndsWith('.lnk') } | ForEach-Object { Remove-Item -LiteralPath $_ -Force -ErrorAction SilentlyContinue }" >nul 2>&1
    rem fallback for pure-ASCII entries when PowerShell is unavailable (no wildcards)
    for /f "usebackq eol= delims=" %%L in ("%~dp0uninstall-list.txt") do if /i not "%%~xL"==".lnk" del /f /q "%%~L" 2>nul
)

echo [4/6] Verifying the runtime is gone ...
if exist "%~dp0python\" goto locked
if exist "%~dp0app\" goto locked

echo [5/6] Removing Start Menu folder, shortcuts and registry entry ...
rd /s /q "%APPDATA%\Microsoft\Windows\Start Menu\Programs\img2roller" 2>nul
if exist "%~dp0uninstall-list.txt" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-Content -LiteralPath $env:IMG2ROLLER_LIST -Encoding UTF8 | Where-Object { $_.ToLower().EndsWith('.lnk') } | ForEach-Object { Remove-Item -LiteralPath $_ -Force -ErrorAction SilentlyContinue }" >nul 2>&1
)
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\img2roller" /f >nul 2>&1

echo [6/6] Removing the uninstall list itself ...
del /f /q "%~dp0uninstall-list.txt" 2>nul

echo.
if exist "%~dp0out\" (
    echo NOTE: your generated results in the "out" folder are KEPT:
    echo     %INST%\out
    echo Delete that folder yourself when you no longer need it.
) else (
    echo Everything that belongs to img2roller will be removed now.
    echo Files you placed in this folder yourself are NOT touched.
)
echo Press any key to finish ...
pause >nul

if exist "%~dp0out\" (
    (goto) 2>nul & del /f /q "%~f0"
)
(goto) 2>nul & del /f /q "%~f0" & rmdir "%INST%" 2>nul
goto :eof

:still-running
echo.
echo img2roller is still RUNNING - close the GUI and any generation jobs, then run uninstall again.
echo Press any key to exit ...
pause >nul
exit /b 1

:locked
echo.
echo img2roller runtime files are still LOCKED (img2roller may be RUNNING) - close it and run uninstall again.
echo Press any key to exit ...
pause >nul
exit /b 1

