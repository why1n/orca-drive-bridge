"""Interactive bootstrap and explicit diagnostics. No polling, mailing or job database."""
import json
import os
import re
import string
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener, getproxies

import yaml

from adapters import Drive, run, workspace
from local_settings import cli_cmd, executable, tray_cmd
from policy import ALIAS, Block, require, safe_path, small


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


def choose(title, values):
    require(values, title + "无可用选项")
    print(title)
    for index, value in enumerate(values, 1):
        print(f"  {index}. {value}")
    while True:
        answer = input("输入序号（回车选 1）> ").strip() or "1"
        if answer.isdecimal() and 1 <= int(answer) <= len(values):
            return values[int(answer) - 1]
        print("请输入列表中的序号。")


def folder_id(value):
    value = value.strip()
    if value.startswith("https://"):
        url = urlsplit(value)
        require(url.netloc == "drive.google.com", "请粘贴 Google Drive 文件夹链接")
        match = re.search(r"/folders/([\w-]+)/?$", url.path, re.ASCII)
        require(match, "链接中没有 folders/ 文件夹编号")
        value = match[1]
    require(re.fullmatch(r"[\w-]{10,160}", value, re.ASCII), "文件夹 ID 格式错误")
    return value


def check_network(proxy):
    if proxy:
        url = urlsplit(proxy)
        require(url.scheme == "http" and url.hostname and url.port and not url.username
                and not url.password and url.path in ("", "/") and not url.query and not url.fragment
                and re.fullmatch(r"http://[a-zA-Z0-9.\-:\[\]]+/?", proxy),
                "请使用 http://主机:端口 格式的代理")
    opener = build_opener(ProxyHandler({"https": proxy} if proxy else {}))
    with opener.open("https://www.googleapis.com/discovery/v1/apis/drive/v3/rest", timeout=10) as response:
        require(response.status == 200, "Google HTTPS 不可达")


def proxy_address():
    proxies = getproxies()
    return proxies.get("https") or proxies.get("http") or ""


def setup_proxy(root):
    path = safe_path(root / "local_env.bat", missing=True)
    proxy = proxy_address()
    if proxy and "://" not in proxy:
        proxy = "http://" + proxy
    if path.exists():
        print("沿用现有 local_env.bat，不修改。")
        check_network(proxy)
        return
    while True:
        print("检测到代理。" if proxy else "未发现系统代理。")
        value = input("HTTP 代理地址（回车沿用，- 直连）> ").strip()
        selected = "" if value == "-" else value or proxy
        try:
            check_network(selected)
            break
        except Exception:
            print("连接 Google 失败，请检查网络，或输入 http://主机:端口 再试。")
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
    require(packet.get("ok") is True, "请先启动 Orca 并登录")
    return packet["result"]


def installed(exe):
    rows = orca_list(exe, "installed")["agents"]
    return [row["id"] for row in rows if row["id"] in ("codex", "antigravity")]


def models(exe, agent):
    result = orca_list(exe, "models", "--agent", agent)
    require(result.get("agent") == agent, "代理模型列表不匹配")
    choices = {}
    for row in result["models"]:
        if not re.fullmatch(r"[a-zA-Z0-9][\w.-]*", row["id"]):
            continue
        levels = [e.get("value") if isinstance(e, dict) else e for e in row.get("efforts") or []]
        levels = [e for e in levels if e in ("low", "medium", "high", "xhigh")]
        if levels:
            levels.sort(key=lambda e: e != row.get("defaultEffort"))
            choices[row["id"]] = levels
    return choices


def select_agents(exe):
    agents = installed(exe)
    selected = {}
    while agents:
        name = choose("选择代理", agents)
        choices = models(exe, name)
        model = choose("选择模型", list(choices))
        level = choose("选择思考强度", choices[model])
        selected[name] = dict(model=model, effort=level)
        agents.remove(name)
        if agents and input("同时配置另一个代理？[y/N] ").strip().lower() != "y":
            break
    require(selected, "请在 Orca 中安装 Codex 或 Antigravity")
    return selected


def remote_command(cfg, *args, timeout=100):
    conf = Path(os.environ["APPDATA"]) / "rclone/rclone.conf"
    return run([cfg["rclone"], *args, "--config", conf, "--ask-password=false", "--retries", "1"],
               timeout=timeout)


def authorize(cfg):
    remote = cfg["remote"]
    require(re.fullmatch(r"[a-zA-Z][\w-]*", remote, re.ASCII), "remote 名称无效")
    rows = remote_command(cfg, "listremotes", "--long").decode().splitlines()
    matches = [row.split() for row in rows if row.split() and
               row.split()[0].casefold() == remote.casefold() + ":"]
    if matches:
        require(matches == [[remote + ":", "drive"]], "remote 已占用，请改用其他名称")
        return
    print("将在浏览器授权 Google Drive，建议优先使用独立的 Google 专用小号作为中转网盘。")
    print("提示：默认向导不会在 rclone.conf 写入自定义 client_id；若后续启用 Gmail API，"
          "需自行准备 Google Cloud 桌面应用（Desktop app）OAuth 客户端 JSON 放到 data/gmail_client.json。"
          "Google 外部测试（Testing）模式的刷新令牌 7 天必过期，过期后需重新授权。")
    remote_command(cfg, "config", "create", remote, "drive", "scope=drive",
                   "config_is_local=true", "config_team_drive=false", "--no-output", timeout=300)


def create_folders(cfg):
    def ensure(parent, name):
        def find():
            rows = json.loads(remote_command(cfg, "lsjson", parent, "--dirs-only",
                                             "--drive-skip-shortcuts"))
            matches = [x for x in rows if x["Name"].casefold() == name.casefold()]
            require(len(matches) <= 1 and all(x["Name"] == name for x in matches), "云盘存在同名目录")
            return matches

        path = parent + name
        matches = find()
        if not matches:
            remote_command(cfg, "mkdir", path, "--drive-skip-shortcuts")
            matches = find()
        require(matches and matches[0].get("ID"), "未取得 Drive 目录 ID")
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
        data = yaml.safe_load(raw.decode("utf-8-sig"))
    except (UnicodeError, yaml.YAMLError):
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


def initialize(root):
    path = safe_path(root / "config.yaml", missing=True)
    replacing_template = path.exists() and is_empty_template(root, path)
    if path.exists() and not replacing_template:
        print(f"已有 config.yaml，保留全部设置。需要检查时运行 {cli_cmd()} --doctor。")
        return
    if replacing_template:
        print("检测到自动生成的空白模板 config.yaml，将继续首次配置向导。")
    print("首次设置 · 已有用户配置不会覆盖。Ctrl+C 可取消。")
    print("建议：优先使用独立的 Google 专用小号做中转网盘；Google 外部测试（Testing）模式刷新令牌 7 天必过期，"
          "且默认 --init 不会在 rclone.conf 写入自定义 client_id（启用 Gmail API 需自行准备 Desktop app JSON）。")
    cfg = yaml.safe_load(small(root / "config.example.yaml"))
    for tool in ("git", "rclone", "orca"):
        candidate = detect(tool)
        reply = input(f"{tool} 路径（回车使用 {candidate or '请手动填写 exe 路径'}）> ").strip().strip('"')
        require(reply or candidate, "未找到工具，请先安装")
        cfg[tool] = str(executable(reply or str(candidate), cfg))
    cfg["agents"] = select_agents(cfg["orca"])
    target = input("项目英文代号（默认 demo）> ").strip() or "demo"
    require(re.fullmatch(ALIAS, target), "项目代号请以英文字母开头")
    project = input("已在 Orca 登记的 Git 根目录 > ").strip().strip('"')
    cfg["projects"] = {target: {"path": project, "worktrees": {},
                                "allow_network": False, "allow_temp_dir": False}}
    workspace(cfg, {"target": target}, root)
    setup_proxy(root)
    cfg["remote"] = input("Drive remote 名称（回车使用 gdrive）> ").strip() or "gdrive"
    authorize(cfg)
    if choose("Drive 文件夹", ["创建或使用 Orca_Bridge/inbox 和 outbox", "粘贴已有链接或 ID"]).startswith("创建"):
        cfg["inbox_id"], cfg["outbox_id"] = create_folders(cfg)
    else:
        for side in ("inbox", "outbox"):
            cfg[side + "_id"] = folder_id(input(side + " 链接或 ID > "))
    import bridge
    bridge.validate_config(cfg, root)
    drive = Drive(cfg)
    drive.listing("in")
    drive.listing("out")
    if replacing_template:
        require(is_empty_template(root, path), "config.yaml 已被修改，停止覆盖")
        with tempfile.TemporaryDirectory(dir=root) as folder:
            tmp = Path(folder) / "config.yaml"
            with tmp.open("x", encoding="utf-8") as stream:
                yaml.safe_dump(cfg, stream, allow_unicode=True, sort_keys=False)
            tmp.replace(path)
    else:
        with path.open("x", encoding="utf-8") as stream:
            yaml.safe_dump(cfg, stream, allow_unicode=True, sort_keys=False)
    print(f"配置完成，默认人工审核。双击 {tray_cmd()} 启动（体检命令：{cli_cmd()} --doctor）。")


def check_orca(cfg):
    exe = executable(cfg["orca"], cfg)
    agents = installed(exe)
    for name, profile in cfg["agents"].items():
        require(name in agents, "代理未安装")
        choices = models(exe, name)
        require(profile["effort"] in choices.get(profile["model"], []), "模型或强度不可用")
    for action, flags in {"launch": ["--worktree", "--surface", "--agent", "--model", "--effort"],
                          "send": ["--text"], "wait": ["--timeout"], "read": ["--limit"]}.items():
        help_text = run([exe, "agent", action, "--help"]).decode()
        require(all(flag in help_text for flag in [*flags, "--json", "--environment"]),
                "Orca 参数不兼容")


def doctor(root, emit=print):
    import bridge
    passed = True

    def check(title, hint, action):
        nonlocal passed
        try:
            value = action()
        except Exception as exc:
            passed = False
            emit(f"[失败] {title} · {bridge.failure(exc)}。{hint}")
            return None
        emit("[通过] " + title)
        return value

    def settings():
        safe_path(root / "config.yaml")
        return bridge.config(root)

    cfg = check("配置文件", "运行 --init 或核对配置与模板。", settings)
    check("代理或直连 Google HTTPS", "检查 local_env.bat 和代理端口。",
          lambda: check_network(proxy_address()))
    if cfg is None:
        emit("[跳过] 配置无效，无法检查 Drive、Git 与 Orca。")
        return False
    drive = check("rclone 与 Drive remote", "检查工具路径和 Drive 授权。", lambda: Drive(cfg))
    if drive is not None:
        check("inbox 读取", "核对 inbox_id 和读取权限。", lambda: drive.listing("in"))
        check("outbox 写入与回读", "核对 outbox_id、写入权限和可用空间。", drive.probe)
    else:
        emit("[跳过] Drive 不可用，未读写云盘。")
    for name, project in cfg["projects"].items():
        for tree in [None, *project.get("worktrees", {})]:
            task = {"target": name}
            if tree is not None:
                task["worktree"] = tree
            check("Git 仓库 " + name + ("/" + tree if tree else ""),
                  "检查 Git、仓库根目录及工作树归属。", lambda: workspace(cfg, task, root))
    check("Orca CLI、代理与模型", "启动 Orca，核对版本、模型和思考强度。", lambda: check_orca(cfg))
    return passed
