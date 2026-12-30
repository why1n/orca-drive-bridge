@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo Missing .venv. See README.md
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 bridge.py %*
set "rc=%errorlevel%"
if not "%rc%"=="0" if "%~1"=="" pause
exit /b %rc%
