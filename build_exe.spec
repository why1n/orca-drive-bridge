# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from shutil import copyfile
from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH)
name = "OrcaDriveBridge"
a = Analysis([str(root / "desktop_entry.py")], pathex=[str(root)],
             binaries=[], datas=[],
             hiddenimports=["pystray._win32", "PIL.IcoImagePlugin", *collect_submodules("winrt")],
             excludes=["pytest", "PyQt5", "PySide6"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=name,
          console=False, disable_windowed_traceback=True, upx=False)
bundle = COLLECT(exe, a.binaries, a.datas, upx=False, name=name)
for filename in ("config.example.yaml", "local_env.example.bat", "LICENSE", "README.md"):
    copyfile(root / filename, Path(DISTPATH) / name / filename)
