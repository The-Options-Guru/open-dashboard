@echo off
rem Double-click to start Open Dashboard. Your browser opens on it; close this
rem window or press Ctrl+C to stop.
title Open Dashboard
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  set "PY=.venv\Scripts\python.exe"
) else (
  set "PY=python"
)

"%PY%" -m server

echo.
echo Open Dashboard stopped.
pause
