"""Interactive bootstrap and explicit diagnostics. No polling, mailing or job database."""
import json
import os
import re
import string
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener, getproxies

import yaml

import i18n
from i18n import t
from adapters import Drive, run, workspace
from local_settings import cli_cmd, executable, tray_cmd
from policy import AGENT_ID, ALIAS, Block, MODEL_ID, require, require_code, safe_path, small

EFFORTS = ("low", "medium", "high", "xhigh")


def detect(name):
    try:
        return executable(name + ".exe")
    except (OSError, Block):
        pass
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    program = Path(os.environ.get("ProgramFiles", Path.home().anchor + "Program Files"))
    roots = [program, local / "Programs", local, Path.home() / "scoop/apps" / name / "current"]
    paths = {"git": ["Git/cmd/git.exe", "Git/bin/git.exe", "cmd/git.exe"],
             "orca": ["orca/resources/bin/orca.exe", "resources/bin/orca.exe"],
             "rclone": ["rclone/rclone.exe", "rclone.exe"]}
    candidates = [root / path for root in roots for path in paths[name]]
    if name == "git":
        # Git for Windows often hard-links cmd/git.exe. Prefer the regular bin wrapper.
        located = shutil.which("git.exe")
        if located and Path(located).parent.name.lower() == "cmd":
            candidates.insert(0, Path(located).parents[1] / "bin/git.exe")
    if name == "rclone":
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
        for index, letter in enumerate(string.ascii_uppercase):
            drive = letter + ":\\"
            if mask & (1 << index) and ctypes.windll.kernel32.GetDriveTypeW(drive) == 3:
                candidates.extend(sorted(Path(drive).glob("rclone-v*-windows-*/rclone.exe"), reverse=True))
    for path in candidates:
        if path.is_file():
            try:
                return executable(str(path))
            except Block:
                continue
    return None


def choose_key(title, items):
    """Present numbered options (key, label) and return the internal key."""
    require(items, t("setup.no_options", title=title))
    print(title)
    for index, (_, label) in enumerate(items, 1):
        print(f"  {index}. {label}")
    while True:
        answer = input(t("setup.choose_prompt")).strip() or "1"
        if answer.isdecimal() and 1 <= int(answer) <= len(items):
            return items[int(answer) - 1][0]
        print(t("setup.choose_invalid"))


def choose(title, values):
    return choose_key(title, [(value, value) for value in values])


def folder_id(value):
    value = value.strip()
    if value.startswith("https://"):
        url = urlsplit(value)
        require(url.netloc == "drive.google.com", t("setup.folder_link_invalid"))
        match = re.search(r"/folders/([\w-]+)/?$", url.path, re.ASCII)
        require(match, t("setup.folder_no_id"))
        value = match[1]
    require(re.fullmatch(r"[\w-]{10,160}", value, re.ASCII), t("setup.folder_id_invalid"))
    return value


def check_network(proxy, *, timeout=10):
    if proxy:
        url = urlsplit(proxy)
        require(url.scheme == "http" and url.hostname and url.port and not url.username
                and not url.password and url.path in ("", "/") and not url.query and not url.fragment
                and re.fullmatch(r"http://[a-zA-Z0-9.\-:\[\]]+/?", proxy),
                t("setup.proxy_format"))
    opener = build_opener(ProxyHandler({"https": proxy} if proxy else {}))
    with opener.open("https://www.googleapis.com/discovery/v1/apis/drive/v3/rest", timeout=timeout) as response:
        require(response.status == 200, t("setup.google_unreachable"))


def proxy_address():
    proxies = getproxies()
    return proxies.get("https") or proxies.get("http") or ""


def setup_proxy(root):
    path = safe_path(root / "local_env.bat", missing=True)
    proxy = proxy_address()
    if proxy and "://" not in proxy:
        proxy = "http://" + proxy
    if path.exists():
        print(t("setup.proxy_keep_existing"))
        check_network(proxy)
        return
    # Skip asking about an HTTP proxy when direct Google HTTPS already works.
    try:
        check_network("")
        print(t("setup.proxy_direct_ok"))
        return
    except Exception:
        pass
    while True:
        print(t("setup.proxy_detected", proxy=proxy) if proxy else t("setup.proxy_not_detected"))
        value = input(t("setup.proxy_prompt")).strip()
        selected = "" if value == "-" else value or proxy
        try:
            check_network(selected)
            break
        except Exception:
            print(t("setup.proxy_failed"))
    if selected or value == "-":
        with path.open("x", encoding="utf-8") as stream:
            for key in ("HTTP_PROXY", "HTTPS_PROXY"):
                stream.write(f'set "{key}={selected}"\n')
                if selected:
                    os.environ[key] = selected
                else:
                    os.environ.pop(key, None)


def orca_list(exe, action, *args):
    packet = json.loads(run([exe, "agent", action, *args, "--environment", "local", "--json"]))
    require(packet.get("ok") is True, t("setup.orca_login"))
    return packet["result"]


def installed(exe):
    rows = orca_list(exe, "installed").get("agents", [])
    return [row["id"] for row in rows
            if isinstance(row, dict) and isinstance(row.get("id"), str)
            and re.fullmatch(AGENT_ID, row["id"])]


def models(exe, agent):
    result = orca_list(exe, "models", "--agent", agent)
    require(result.get("agent") == agent, t("setup.orca_models_mismatch"))
    choices = {}
    for row in result.get("models", []):
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        if not re.fullmatch(MODEL_ID, row["id"]):
            continue
        levels = [e.get("value") if isinstance(e, dict) else e for e in row.get("efforts") or []]
        levels = [e for e in levels if e in EFFORTS]
        if levels:
            levels.sort(key=lambda e: e != row.get("defaultEffort"))
        choices[row["id"]] = levels
    return choices


def select_agents(exe):
    while True:
        try:
            agents = installed(exe)
        except Exception as exc:
            print(f"{exc}")
            agents = []
        if agents:
            break
        print(t("setup.no_agents_found"))
        input(t("setup.retry_prompt"))
    selected = {}
    while agents:
        name = choose(t("setup.choose_agent"), agents)
        try:
            choices = models(exe, name)
        except Exception:
            choices = {}
        profile = {}
        if choices:
            model_keys = list(choices)
            model = choose(t("setup.choose_model"), model_keys)
            profile["model"] = model
            if choices[model]:
                profile["effort"] = choose(t("setup.choose_effort"), choices[model])
        selected[name] = profile
        agents.remove(name)
        if agents and input(t("setup.add_another_agent")).strip().lower() != "y":
            break
    require_code(selected, "AGENTS_REQUIRED")
    return selected


def remote_command(cfg, *args, timeout=100):
    conf = Path(os.environ["APPDATA"]) / "rclone/rclone.conf"
    return run([cfg["rclone"], *args, "--config", conf, "--ask-password=false", "--retries", "1"],
               timeout=timeout)


def authorize(cfg):
    remote = cfg["remote"]
    require_code(re.fullmatch(r"[a-zA-Z][\w-]*", remote, re.ASCII), "REMOTE_INVALID")
    rows = remote_command(cfg, "listremotes", "--long").decode().splitlines()
    matches = [row.split() for row in rows if row.split() and
               row.split()[0].casefold() == remote.casefold() + ":"]
    if matches:
        require(matches == [[remote + ":", "drive"]], t("setup.remote_taken"))
        return
    print(t("setup.auth_drive_notice"))
    print(t("setup.auth_gmail_optional_notice"))
    remote_command(cfg, "config", "create", remote, "drive", "scope=drive",
                   "config_is_local=true", "config_team_drive=false", "--no-output", timeout=300)


def create_folders(cfg):
    def ensure(parent, name):
        def find():
            rows = json.loads(remote_command(cfg, "lsjson", parent, "--dirs-only",
                                             "--drive-skip-shortcuts"))
            matches = [x for x in rows if x["Name"].casefold() == name.casefold()]
            require(len(matches) <= 1 and all(x["Name"] == name for x in matches),
                    t("setup.drive_dup_dir"))
            return matches

        path = parent + name
        matches = find()
        if not matches:
            remote_command(cfg, "mkdir", path, "--drive-skip-shortcuts")
            matches = find()
        require(matches and matches[0].get("ID"), t("setup.drive_no_id"))
        return path + "/", folder_id(matches[0]["ID"])

    base, _ = ensure(cfg["remote"] + ":", "Orca_Bridge")
    return tuple(ensure(base, name)[1] for name in ("inbox", "outbox"))


def is_empty_template(root, path):
    try:
        raw = small(path)
    except (Block, OSError):
        return False
    example = safe_path(root / "config.example.yaml", missing=True)
    if example.exists():
        try:
            if raw == small(example):
                return True
        except (Block, OSError):
            pass
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeError:
        return False
    if not text.strip():
        return True
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    if not isinstance(data, dict):
        return False
    if data.get("inbox_id") or data.get("outbox_id"):
        return False
    projects = data.get("projects")
    if not projects:
        return True
    if isinstance(projects, dict) and list(projects.keys()) == ["demo"]:
        demo = projects["demo"]
        return (isinstance(demo, dict)
                and demo.get("path") == r"%USERPROFILE%\Projects\demo"
                and not demo.get("worktrees"))
    return False


def launch_tray(root):
    if getattr(sys, "frozen", False):
        exe = root / "OrcaDriveBridge.exe"
        cmd = [str(exe)] if exe.is_file() else [sys.executable]
    else:
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        cmd = [str(pyw if pyw.is_file() else exe), "-X", "utf8", str(root / "tray_bridge.py")]
    subprocess.Popen(cmd, cwd=str(root), shell=False,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _prompt_tool(tool, cfg):
    while True:
        candidate = detect(tool)
        placeholder = str(candidate) if candidate else t("setup.tool_missing_placeholder")
        if not candidate:
            print(t(f"setup.tool_install_hint_{tool}"))
        reply = input(t("setup.tool_prompt", tool=tool, candidate=placeholder)).strip().strip('"')
        chosen = reply or (str(candidate) if candidate else "")
        try:
            require_code(chosen, "TOOL_PATH_REQUIRED")
            return str(executable(chosen, cfg))
        except Exception as exc:
            print(t("setup.tool_invalid", reason=str(exc)))
            print(t(f"setup.tool_install_hint_{tool}"))


def _prompt_project(cfg, root):
    while True:
        target = input(t("setup.project_alias_prompt")).strip() or "demo"
        if re.fullmatch(ALIAS, target):
            break
        print(t("setup.project_alias_invalid"))
    while True:
        project = input(t("setup.project_path_prompt")).strip().strip('"')
        cfg["projects"] = {target: {"path": project, "worktrees": {},
                                    "allow_network": False, "allow_temp_dir": False}}
        try:
            workspace(cfg, {"target": target}, root)
            return target
        except Exception as exc:
            print(t("setup.project_path_invalid", reason=str(exc)))


def _prompt_remote(cfg):
    while True:
        cfg["remote"] = input(t("setup.remote_prompt")).strip() or "gdrive"
        try:
            authorize(cfg)
            return
        except Exception as exc:
            print(t("setup.remote_failed", reason=str(exc)))


def _prompt_folders(cfg):
    mode = choose_key(t("setup.folder_title"), [
        ("auto", t("setup.folder_auto")),
        ("manual", t("setup.folder_manual")),
    ])
    if mode == "auto":
        cfg["inbox_id"], cfg["outbox_id"] = create_folders(cfg)
        return
    while True:
        ids = {}
        for side in ("inbox", "outbox"):
            while True:
                raw = input(t("setup.folder_input_prompt", side=side))
                try:
                    ids[side] = folder_id(raw)
                    break
                except Exception as exc:
                    print(t("setup.folder_invalid", reason=str(exc)))
        if ids["inbox"] != ids["outbox"]:
            cfg["inbox_id"], cfg["outbox_id"] = ids["inbox"], ids["outbox"]
            return
        print(t("setup.folder_same_error"))


def initialize(root):
    path = safe_path(root / "config.yaml", missing=True)
    replacing_template = path.exists() and is_empty_template(root, path)
    if path.exists() and not replacing_template:
        i18n.set_language(i18n.detect_language(root))
        print(t("setup.existing_config", cmd=cli_cmd()))
        return
    lang = choose_key("Language / 语言", [("en", "English (default)"), ("zh-CN", "简体中文")])
    i18n.set_language(lang)
    if replacing_template:
        print(t("setup.blank_template"))
    print(t("setup.banner"))
    print(t("setup.account_tip"))
    cfg = yaml.safe_load(small(root / "config.example.yaml"))
    cfg["language"] = lang
    for tool in ("git", "rclone", "orca"):
        cfg[tool] = _prompt_tool(tool, cfg)
    cfg["agents"] = select_agents(cfg["orca"])
    _prompt_project(cfg, root)
    setup_proxy(root)
    _prompt_remote(cfg)
    _prompt_folders(cfg)
    import bridge
    bridge.validate_config(cfg, root)
    drive = Drive(cfg)
    drive.listing("in")
    drive.listing("out")
    if replacing_template:
        require(is_empty_template(root, path), t("setup.config_modified"))
        with tempfile.TemporaryDirectory(dir=root) as folder:
            tmp = Path(folder) / "config.yaml"
            with tmp.open("x", encoding="utf-8") as stream:
                yaml.safe_dump(cfg, stream, allow_unicode=True, sort_keys=False)
            tmp.replace(path)
    else:
        with path.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(cfg, stream, allow_unicode=True, sort_keys=False)
    print(t("setup.done"))
    print(t("setup.done_commands", tray_cmd=tray_cmd(), cli_cmd=cli_cmd()))
    try:
        start_now = input(t("setup.launch_tray_prompt")).strip().lower()
    except EOFError:
        start_now = "n"
    if start_now in ("", "y", "yes"):
        launch_tray(root)
        print(t("setup.tray_overflow_hint"))


def check_orca(cfg):
    exe = executable(cfg["orca"], cfg)
    agents = installed(exe)
    need_model_flag = False
    need_effort_flag = False
    for name, profile in cfg["agents"].items():
        require(name in agents, t("setup.agent_not_installed"))
        model = profile.get("model")
        effort = profile.get("effort")
        if model:
            need_model_flag = True
            choices = models(exe, name)
            require(model in choices, t("setup.model_or_effort_unavailable"))
            if effort:
                need_effort_flag = True
                require(effort in choices[model], t("setup.model_or_effort_unavailable"))
        elif effort:
            need_effort_flag = True
    launch_flags = ["--worktree", "--surface", "--agent"]
    if need_model_flag:
        launch_flags.append("--model")
    if need_effort_flag:
        launch_flags.append("--effort")
    for action, flags in {"launch": launch_flags,
                          "send": ["--text"], "wait": ["--timeout"], "read": ["--limit"]}.items():
        help_text = run([exe, "agent", action, "--help"]).decode()
        require(all(flag in help_text for flag in [*flags, "--json", "--environment"]),
                t("setup.orca_flags_incompatible"))


def doctor(root, emit=print):
    import bridge
    i18n.set_language(i18n.detect_language(root))
    passed = True

    def check(title, hint, action):
        nonlocal passed
        try:
            value = action()
        except Exception as exc:
            passed = False
            emit(t("doctor.fail", title=title, reason=bridge.failure(exc), hint=hint))
            return None
        emit(t("doctor.pass", title=title))
        return value

    def settings():
        safe_path(root / "config.yaml")
        return bridge.config(root)

    cfg = check(t("doctor.check.config"), t("doctor.hint.config"), settings)
    check(t("doctor.check.network"), t("doctor.hint.network"),
          lambda: check_network(proxy_address()))
    if cfg is None:
        emit(t("doctor.skip_config"))
        return False
    drive = check(t("doctor.check.rclone"), t("doctor.hint.rclone"), lambda: Drive(cfg))
    if drive is not None:
        check(t("doctor.check.inbox"), t("doctor.hint.inbox"), lambda: drive.listing("in"))
        check(t("doctor.check.outbox"), t("doctor.hint.outbox"), drive.probe)
    else:
        emit(t("doctor.skip_drive"))
    for name, project in cfg["projects"].items():
        for tree in [None, *project.get("worktrees", {})]:
            task = {"target": name}
            if tree is not None:
                task["worktree"] = tree
            label = name + ("/" + tree if tree else "")
            check(t("doctor.check.git", name=label),
                  t("doctor.hint.git"), lambda task=task: workspace(cfg, task, root))
    check(t("doctor.check.orca"), t("doctor.hint.orca"), lambda: check_orca(cfg))
    return passed
