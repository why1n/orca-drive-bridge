@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not defined BRIDGE_BUILD_PYTHON (
    set "BRIDGE_BUILD_PYTHON=python"
    if exist ".venv\Scripts\python.exe" set "BRIDGE_BUILD_PYTHON=.venv\Scripts\python.exe"
)
if exist "dist\OrcaDriveBridge" (
    echo Previous build exists. Move it to a safe location before rebuilding.
    exit /b 1
)
"%BRIDGE_BUILD_PYTHON%" -c "import struct,sys;sys.exit(struct.calcsize('P') != 8)" || exit /b 1
"%BRIDGE_BUILD_PYTHON%" -m PyInstaller --clean --log-level WARN build_exe.spec || exit /b 1
if not exist "dist\OrcaDriveBridge\OrcaDriveBridge.exe" exit /b 1
if not exist "dist\OrcaDriveBridge\OrcaDriveBridge-cli.exe" exit /b 1
echo Built dist\OrcaDriveBridge
