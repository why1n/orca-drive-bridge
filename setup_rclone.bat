@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo Missing virtual environment. See README.md
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 local_settings.py
set "rc=%errorlevel%"
pause
exit /b %rc%
