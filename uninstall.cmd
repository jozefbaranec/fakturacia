@echo off
rem Windows blocks .ps1 files by default; Bypass applies to this run only.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1"
set "code=%errorlevel%"
pause
exit /b %code%
