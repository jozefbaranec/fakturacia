@echo off
rem Aktualizuje Fakturaciu na Windows: scripts\update.cmd [vydanie]
setlocal
cd /d "%~dp0.."
set "PATH=%PATH%;%USERPROFILE%\.local\bin"
set "python="
for /f "delims=" %%p in ('uv python find --system 3.13') do set "python=%%p"
if not defined python (echo Python 3.13 sa nenasiel. Spusti install.cmd. & pause & exit /b 1)
rem One block: the update replaces this file, which cmd would otherwise go on reading.
(
  "%python%" scripts\update.py %*
  pause
  exit /b
)
