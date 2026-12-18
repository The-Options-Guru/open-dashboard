@echo off
rem Double-click to start the tape recorder's scheduler. Leave the window open;
rem it records every weekday 09:20-16:05 ET. Close the window or Ctrl+C to stop.
title Open Dashboard - tape recorder
cd /d "%~dp0"

if exist "..\.venv\Scripts\python.exe" (
  set "PY=..\.venv\Scripts\python.exe"
) else if exist ".venv\Scripts\python.exe" (
  set "PY=.venv\Scripts\python.exe"
) else (
  set "PY=python"
)

"%PY%" scheduler.py %*

echo.
echo Scheduler exited. Check the logs folder if this was unexpected.
pause
