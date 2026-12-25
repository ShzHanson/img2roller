@echo off
rem img2roller command-line launcher for the bundled runtime. ASCII only inside.
rem No setlocal on purpose: the calling shell keeps img2roller's exit code.
"%~dp0python\python.exe" -X utf8 -m img2roller %*
