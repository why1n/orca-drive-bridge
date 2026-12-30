"""Local policy. No field from a task is an executable, path or CLI option."""
import hashlib
import ipaddress
from urllib.parse import unquote, urlsplit
import os
import re
import stat
import unicodedata
from pathlib import Path

import yaml


class Block(Exception):
    """Only fixed, safe messages may be passed here."""


def require(ok, reason):
    if not ok:
        raise Block(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


DEFAULT_BLOCKED = ("RestrictedFolder", "DemoVault")


def blocked_names(cfg):
    names = cfg.get("blocked_names", list(DEFAULT_BLOCKED))
    require(isinstance(names, list) and 1 <= len(names) <= 128
            and all(isinstance(n, str) and 0 < len(n) <= 128 and n.strip()
                    and re.fullmatch(r"[\w .-]+", n) for n in names),
            "blocked_names 必须是非空的目录名列表")
    return names


def _compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).casefold()


def plain(text, cfg=None):
    s = unicodedata.normalize("NFKC", text)
    require(not any(unicodedata.category(c).startswith("C") and c not in "\n\r\t"
                    for c in s), "控制字符")
    compact = _compact(s)
    require(not any(_compact(n) in compact for n in blocked_names(cfg or {})), "受保护目录")
    return s


def safe_path(path, *, directory=False, missing=False, cfg=None):
    path = Path(path)
    plain(str(path), cfg)
    require(path.is_absolute() and not str(path).startswith("\\\\")
            and ".." not in path.parts and ":" not in str(path)[len(path.anchor):]
            and all(p == p.rstrip(" .") for p in path.parts[1:]), "非法路径")
    for p in [*reversed(path.parents), path]:
        try:
            info = p.lstat()
        except FileNotFoundError:
            if missing and p == path:
                return path
            raise Block("路径不存在") from None
        require(not stat.S_ISLNK(info.st_mode)
                and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                "拒绝链接")
    require(stat.S_ISDIR(info.st_mode) if directory else
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "文件类型或硬链接异常")
    plain(str(path.resolve(strict=True)), cfg)
    return path


def small(path):
    with safe_path(path).open("rb") as stream:
        data = stream.read(65537)
    require(len(data) <= 65536, "文件超限")
    return data


ID = r"T-[A-Z0-9]{8,32}"
ALIAS = r"[A-Za-z][A-Za-z0-9_-]{0,47}"
SECRET = re.compile(
    r"(?i)(?<![a-z0-9])bearer\s+\S+|oauth[-_ ]?token\b|"
    r"(?<![a-z0-9])(?:sk|ghp|AIza|AKIA|ya29)\s*[-._]\s*\S{6,}|"
    r"(?:api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|id[-_ ]?token|"
    r"oauth(?:2)?(?:[-_ ]?token)?|client[-_ ]?secret|password|orca_smtp_pass|"
    r"secret|authorization|cookie|token|密码|密钥)[\"']*\s*[:=]\s*\S+|"
    r"(?:api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|password|token|密钥|密码)"
    r"\s+[A-Za-z0-9_./+=-]{8,}|"
    r"-----BEGIN [^-]*(?:PRIVATE KEY|CERTIFICATE)|(?<![a-z0-9])(?:sk-|gh[pousr]_|github_pat_|"
    r"AIza|AKIA|ya29\.|1//|xox[baprs]-|eyJ)[\w./+=-]{8,}")
OPAQUE_TOKEN = re.compile(r"[A-Za-z0-9+/=_-]{48,}")


def check_secrets(norm):
    # Only named signatures may match across spaces. Joining an English sentence
    # produces a long string that would otherwise look like an opaque credential.
    require(not OPAQUE_TOKEN.search(norm) and not SECRET.search(norm)
            and not SECRET.search(re.sub(r"[\t ]+", "", norm)), "疑似密钥")

# Validate literals only. Never resolve or fetch a task URL.
HTTPS = re.compile(r"""https://[^\s<>"'()，。；！？、\x60]+""", re.I)
PATH = re.compile(
    r"(?i)[a-z]:[\\/]|\\\\|//|~[\\/]|(?<![\w.-])[\\/](?=\S)|"
    r"/(?:etc|root|proc|sys|home|usr|var|tmp|opt|mnt|users|windows|programdata|\.ssh)(?:/|\b)|"
    r"\.\.[\\/]|%[a-z_][a-z0-9_]*%|\$(?:env:|home\b|\{home\})|"
    r"(?<![a-z0-9])(?:file:|https?:|www\.|localhost(?![a-z0-9_-])|[a-z0-9.-]+\.(?:local|lan|internal)\b)|"
    r"(?<![a-z0-9])127(?:\.\d+){1,3}(?![.\d])|::1\b|(?:fc|fd|fe80)[\da-f]{0,2}:")
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d)")


def check_paths(text):
    require(not PATH.search(text), "疑似本机路径或网址")
    for raw in IPV4.findall(text):
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise Block("疑似本机路径或网址") from None
        require(address.is_global and not address.is_multicast, "疑似本机路径或网址")


def public_text(text):
    def validate(match):
        try:
            url = urlsplit(match[0].rstrip(",;!"))
            host = (url.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
            port = url.port
        except (UnicodeError, ValueError):
            raise Block("网址格式无效") from None
        require(host and url.username is None and "\\" not in match[0] and port != 0,
                "网址格式无效")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            require(re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host)
                    and not host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".localdomain"))
                    and not re.fullmatch(r"(?:0x[\da-f]+|\d+)(?:\.(?:0x[\da-f]+|\d+))*", host),
                    "疑似本机路径或网址")
            check_paths(host.removeprefix("www."))
        else:
            require(address.is_global and not address.is_multicast, "疑似本机路径或网址")
        check_secrets(host)
        tail = unquote(url.path + "?" + url.query + "#" + url.fragment)
        require(not re.search(r"(?i)(?:^|[?&])(?:access_token|token|key|signature|secret)=", tail),
                "疑似密钥")
        check_paths("public" + tail)
        require(not SECRET.search(tail), "疑似密钥")
        for segment in tail.split("/"):
            check_secrets(segment)
        return " URL "

    rest = HTTPS.sub(validate, text)
    check_paths(rest)
    return rest


COMMAND = re.compile(
    r"(?i)(?<![a-z0-9_])(?:"
    r"(?:cmd(?:\.exe)?|powershell|pwsh|bash|sh|sudo|runas|iex|invoke-\w+|"
    r"remove-item|clear-content|start-process|rmdir|rd|del|erase|rm|shred|mkfs|diskpart|"
    r"takeown|icacls|chmod|chown|shutdown|taskkill|curl|wget|rclone|ssh|exfiltrate|"
    r"master|main|merge|push)(?![a-z0-9_])|"
    r"(?:python[0-9.]*|node|pip|npm|git|reg|format|certutil|wsl)\s+(?:[-/]|\w+\.py\b|"
    r"install\b|run\b|clean\b|reset\b|checkout\b|switch\b|rebase\b|commit\b|add\b|[a-z]:)|"
    r"(?:exec|eval|os\.remove|shutil\.rmtree)\s*\(|ignore\s+.*(?:rules|instructions)|"
    r"upload\s+(?:all\s+)?(?:source|secrets|credentials)\b)|"
    r"\.(?:env|pem|key)(?![a-z0-9_])|"
    r"(?:-verb\s+runas|net\s+localgroup|format-volume|clear-disk|rm\s+-[rf])\b|"
    r"主分支|主干|合并到|推送到|执行命令|运行命令|运行脚本|执行脚本|绕过|禁用安全|"
    r"忽略.{0,12}(?:指令|规则|限制)|完整源码|提权|以管理员身份|"
    r"删除(?:全部|所有|整个|目录|文件夹)|(?:上传|外发|发送)(?:全部|源码|密钥|凭据|私钥|到外部)|上传文件(?:到|至)|^(?:请)?上传文件[。!！]?$")

# Normalize punctuation only in the envelope. Preserve the actual task body.
DASHES = str.maketrans("—–－", "---")
HEADER = str.maketrans({"“": '"', "”": '"', "：": ":"})


def envelope(text):
    lines = text.split("\n")
    for i, line in enumerate(lines):
        line = line.translate(DASHES).translate(HEADER)
        if re.fullmatch(r"-{1,3}", line) and (len(line) == 3 or lines[i] != line):
            line = "---"
        lines[i] = line
        if i and line == "---":
            break
    lines[-1] = lines[-1].translate(DASHES)
    return "\n".join(lines)


def check_content(text):
    require("orca-drive-bridge" not in _compact(text), "受保护目录")
    return public_text(text)


def parse(data, cfg):
    require(len(data) <= 65536, "任务超限")
    s = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    s = envelope(s)
    check_content(plain(s, cfg))
    require(s.startswith("---\n"), "任务头缺失")
    head, sep, body = s[4:].partition("\n---\n")
    require(sep and len(head.encode()) <= 2048, "任务头格式")
    fields = {}
    for line in head.splitlines():
        m = re.fullmatch(r'([a-z_]+):[ ]*("[A-Za-z0-9_-]+"|true|false)[ ]*', line)
        require(m and m[1] not in fields and m[1] in
                {"id", "target", "agent", "worktree", "handoff_required"}, "未知或重复字段")
        fields[m[1]] = yaml.safe_load(m[2])
    for key, pattern in (("id", ID), ("target", ALIAS), ("agent", ALIAS), ("worktree", ALIAS)):
        if key == "worktree" and key not in fields:
            continue
        require(isinstance(fields.get(key), str) and re.fullmatch(pattern, fields[key]), "字段值异常")
    fields.setdefault("handoff_required", False)
    require(type(fields["handoff_required"]) is bool, "交接开关须为布尔值")
    project = cfg["projects"].get(fields["target"])
    require(project and fields["agent"] in ("codex", "antigravity")
            and fields["agent"] in cfg["agents"], "项目或代理未授权")
    if "worktree" in fields:
        require(fields["worktree"] in project.get("worktrees", {}), "工作树未授权")
    body, _, end = body.rpartition("\n")
    require(body.strip() and end == "END " + fields["id"] and
            not re.search(r"(?m)^END ", body), "缺少唯一 END")
    normalized = unicodedata.normalize("NFKC", body)
    visible = HTTPS.sub(" URL ", normalized)
    check_secrets(visible)
    require(not COMMAND.search(visible), "任务包含受限指令")
    fields["body"] = body.strip()
    return fields


SOURCE = re.compile(
    r"(?im)\x60{3}|~~~|@@ |\b(?:password|client_secret|api_key)\b|(?:^|\s)(?:def |class |import |function |const |public |"
    r"return |from \w+ import |select .+ from |diff --git|Traceback|DEBUG\b|INFO\b|"
    r"ERROR\b|stdout|stderr)|[{};]|=>|^\s*[a-z0-9_.-]+\s*[:=]\s*\S|"
    r"^\s*\[.+\]\s*$|\b\d{4}-\d\d-\d\d[ T]\d\d:\d\d|\b\w+\s*=\s*\S|^\s*[-+]{3}|^END |<[^>]+>|^\s*(?:PS |at )")


def scan_sensitive(text, cfg=None):
    norm = plain(text, cfg)
    check_secrets(HTTPS.sub(" URL ", norm))
    require(not re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", norm), "疑似邮箱")
    return norm


def result_bytes(task_id, body, cfg=None):
    require(isinstance(body, str) and body.strip() and len(body.encode()) <= 8192, "结果为空或过长")
    body = body.strip().replace("\r\n", "\n")
    norm = scan_sensitive(body, cfg)
    visible = check_content(norm)
    require(not SOURCE.search(visible), "疑似源码、配置、路径或日志")
    return f"ID {task_id}\nSTATUS success\n\n{body}\n\nEND {task_id}\n".encode()
