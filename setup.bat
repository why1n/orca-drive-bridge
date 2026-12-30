@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" goto check
for %%P in ("py -3.12" "python" "python3" "py -3") do (
    %%~P -c "import sys;sys.exit(sys.version_info < (3,10))" >nul 2>&1
    if not errorlevel 1 (
        %%~P -m venv .venv
        if not errorlevel 1 goto check
    )
)
echo Install Python 3.10+ with pip and tkinter from python.org.
goto fail
:check
".venv\Scripts\python.exe" -c "import sys;sys.exit(sys.version_info < (3,10))"
if errorlevel 1 (
    echo Existing .venv needs Python 3.10 or later. No files were removed.
    goto fail
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
".venv\Scripts\python.exe" -X utf8 bridge.py --init || goto fail
pause
exit /b 0
:fail
echo Setup did not finish. Check the message above.
pause
exit /b 1
