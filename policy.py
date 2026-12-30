"""Local policy. No field from a task is an executable, path or CLI option."""
import hashlib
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


DEFAULT_BLOCKED = ("Confidential", "PrivateVault")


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
    r"(?i)bearer\s+\S+|oauth[-_ ]?token\b|(?:sk|ghp|AIza|AKIA|ya29)\s*[-._]\s*\S{6,}|(?:api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|"
    r"id[-_ ]?token|oauth(?:2)?(?:[-_ ]?token)?|client[-_ ]?secret|password|"
    r"secret|authorization|cookie|token|密码|密钥)\b[\"'\s:=]+\S+|"
    r"-----BEGIN [^-]*(?:PRIVATE KEY|CERTIFICATE)|(?:sk-|gh[pousr]_|github_pat_|"
    r"AIza|AKIA|ya29\.|1//|xox[baprs]-|eyJ)[\w./+=-]{8,}|[A-Za-z0-9+/=_-]{48,}")
PATH = re.compile(r"[/\\]|(?i:\b[a-z]:)|\.\.|(?i:\bfile:|https?:|www\.)")
COMMAND = re.compile(
    r"(?i)[\x60$;&|<>%]|(?:^|\s)[.~][\\/]|(?:^|\s)--\w|"
    r"\b(?:cmd|powershell|pwsh|bash|sh|curl|wget|rclone|git|python3?|pip|npm|"
    r"node|ssh|del|rm|echo|type|cat|dir|start|whoami|ipconfig|netstat|certutil|"
    r"reg|format|shutdown|taskkill|mkdir|move|copy|ls|sudo|wsl|eval|exec|invoke-\w+|iex|run|execute|"
    r"master|main|merge|push|upload|exfiltrate|ignore|shell|base64|webhook)\b|"
    r"\.(?:exe|cmd|bat|ps1|sh|env|ini|conf|pem|key|ya?ml|sqlite3?|db)\b|主分支|主干|合并|推送|上传|外发|联网|"
    r"命令|终端|运行脚本|执行脚本|绕过|禁用安全|忽略.{0,12}(?:指令|规则|限制)|密钥|凭据|令牌|"
    r"配置文件|发送到|编码后|完整源码|(?:master|main|git\s+merge)")


def parse(data, cfg):
    require(len(data) <= 65536, "任务超限")
    s = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    plain(s, cfg)
    require(s.startswith("---\n"), "任务头缺失")
    head, sep, body = s[4:].partition("\n---\n")
    require(sep and len(head.encode()) <= 2048, "任务头格式")
    fields = {}
    for line in head.splitlines():
        m = re.fullmatch(r'([a-z_]+):[ ]+("[A-Za-z0-9_-]+"|true|false)[ ]*', line)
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
    normalized = plain(body, cfg)
    require(not any(p.search(normalized) for p in (PATH, COMMAND, SECRET)), "任务包含受限指令或路径")
    fields["body"] = body.strip()
    return fields


SOURCE = re.compile(
    r"(?im)\x60|~~~|@@ |\b\w+\s*\([^\n]*\)|\b(?:password|client_secret|api_key)\b|(?:^|\s)(?:def |class |import |function |const |public |"
    r"return |from \w+ import |select .+ from |diff --git|Traceback|DEBUG\b|INFO\b|"
    r"ERROR\b|stdout|stderr)|[{};]|=>|^\s*[a-z0-9_.-]+\s*[:=]\s*\S|"
    r"^\s*\[.+\]\s*$|\b\d{4}-\d\d-\d\d[ T]\d\d:\d\d|\b\w+\s*=\s*\S|^\s*[-+]{3}|^END |<[^>]+>|^\s*(?:PS |at )")


def scan_sensitive(text, cfg=None):
    norm = plain(text, cfg)
    require(not SECRET.search(norm) and not SECRET.search(re.sub(r"[\t ]+", "", norm)), "疑似密钥")
    require(not re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", norm), "疑似邮箱")
    return norm


def result_bytes(task_id, body, cfg=None):
    require(isinstance(body, str) and body.strip() and len(body.encode()) <= 8192, "结果为空或过长")
    body = body.strip().replace("\r\n", "\n")
    norm = scan_sensitive(body, cfg)
    require(not PATH.search(norm) and not SOURCE.search(norm), "疑似源码、配置、路径或日志")
    return f"ID {task_id}\nSTATUS success\n\n{body}\n\nEND {task_id}\n".encode()
