"""Local-only launch settings used by both the tray and console."""
import os
import sys
import re
import subprocess
from pathlib import Path

import yaml

from policy import Block, plain, require, safe_path, small

def app_root():
    return Path(sys.executable if getattr(sys, "frozen", False) else __file__).absolute().parent


def cli_cmd():
    return "OrcaDriveBridge-cli.exe" if getattr(sys, "frozen", False) else "start_bridge.bat"


def tray_cmd():
    return "OrcaDriveBridge.exe" if getattr(sys, "frozen", False) else "start_bridge_tray.bat"


ROOT = app_root()


def _settings(root):
    """Only literal SET assignments. No expansion, execution or subprocess secrets."""
    path = safe_path(root / "local_env.bat", missing=True)
    if not path.exists():
        return {}
    values = {}
    for line in small(path).decode("utf-8-sig").splitlines():
        match = re.fullmatch(r'(?i)@?set[ \t]+("?)((?:https?)_proxy|orca_smtp_pass)=([^"\r\n]*)\1',
                             line.strip())
        if match:
            values[match[2].upper()] = match[3]
    return values


def smtp_password(root):
    return "".join(_settings(root).get("ORCA_SMTP_PASS", "").split())


def inherit_proxy(root):
    for name, value in _settings(root).items():
        if name in ("HTTP_PROXY", "HTTPS_PROXY"):
            os.environ[name] = value


def executable(value, cfg=None):
    require(isinstance(value, str) and value, "请填写工具路径")
    path = Path(os.path.expandvars(value))
    if not path.is_absolute():
        require(path.name == value and value.lower().endswith(".exe"), "请填绝对路径或 exe 名称")
        # No implicit search in the current project directory.
        for folder in os.get_exec_path():
            directory = Path(folder.strip('"'))
            if directory.is_absolute() and directory != ROOT and (directory / path).is_file():
                path = directory / path
                break
    plain(str(path), cfg)
    require(path.is_absolute() and not str(path).startswith("\\\\")
            and ".." not in path.parts and ":" not in str(path)[len(path.anchor):]
            and all(p == p.rstrip(" .") for p in path.parts[1:]), "非法路径")
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        raise Block("路径不存在") from None
    return safe_path(resolved, cfg=cfg)


def setup():
    inherit_proxy(ROOT)
    src = safe_path(ROOT / "config.yaml", missing=True)
    cfg = yaml.safe_load(small(src if src.exists() else ROOT / "config.example.yaml"))
    remote = cfg["remote"]
    require(re.fullmatch(r"[A-Za-z][\w-]*", remote), "remote 名称无效")
    exe = executable(cfg["rclone"], cfg)
    conf = Path(os.environ["APPDATA"]) / "rclone" / "rclone.conf"
    print(f"Create remote {remote} (type drive). Save, then quit with q.")
    subprocess.run([exe, "config", "--config", conf], check=True)
    subprocess.run([exe, "about", remote + ":", "--config", conf,
                    "--ask-password=false", "--retries", "1"], stdout=subprocess.DEVNULL, check=True)
    print("Drive connection OK.")


if __name__ == "__main__":
    try:
        setup()
    except (Block, OSError, subprocess.CalledProcessError, KeyError, yaml.YAMLError):
        raise SystemExit("Check config.yaml, rclone.exe and OAuth authorization.")
