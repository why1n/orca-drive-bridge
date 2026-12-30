@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\pythonw.exe" (
  echo Missing .venv\Scripts\pythonw.exe. See README.md
  pause
  exit /b 1
)
start "" /b ".venv\Scripts\pythonw.exe" -X utf8 "%~dp0tray_bridge.py"
