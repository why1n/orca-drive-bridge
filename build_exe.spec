# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from shutil import copyfile
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH)
name = "OrcaDriveBridge"
hidden = ["pystray._win32", "PIL.IcoImagePlugin", *collect_submodules("winrt")]
excludes = ["pytest", "PyQt5", "PySide6"]

a_gui = Analysis([str(root / "desktop_entry.py")], pathex=[str(root)],
                 binaries=[], datas=[], hiddenimports=hidden, excludes=excludes)
a_cli = Analysis([str(root / "cli_entry.py")], pathex=[str(root)],
                 binaries=[], datas=[], hiddenimports=hidden, excludes=excludes)

pyz_gui = PYZ(a_gui.pure)
pyz_cli = PYZ(a_cli.pure)

exe_gui = EXE(pyz_gui, a_gui.scripts, [], exclude_binaries=True, name=name,
              console=False, disable_windowed_traceback=True, upx=False)
exe_cli = EXE(pyz_cli, a_cli.scripts, [], exclude_binaries=True, name=name + "-cli",
              console=True, upx=False)

bundle = COLLECT(exe_gui, a_gui.binaries, a_gui.datas,
                 exe_cli, a_cli.binaries, a_cli.datas,
                 upx=False, name=name)
for filename in ("config.example.yaml", "local_env.example.bat", "LICENSE", "README.md"):
    copyfile(root / filename, Path(DISTPATH) / name / filename)
