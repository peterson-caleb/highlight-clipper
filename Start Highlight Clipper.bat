@echo off
title Highlight Clipper
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found.
  echo Install it with:  winget install Python.Python.3.12
  echo Then close this window and start again.
  pause
  exit /b 1
)
python highlight_clipper.py %1
pause
