"""Local policy. No field from a task is an executable, path or CLI option."""
import hashlib
import ipaddress
from urllib.parse import unquote, urlsplit
import re
import stat
import unicodedata
from pathlib import Path

import yaml

from i18n import t


class Block(Exception):
    """Only fixed, safe messages and machine error codes may be passed here."""

    def __init__(self, reason, code=None):
        super().__init__(reason)
        self.code = code or reason


def require(ok, reason, code=None):
    if not ok:
        raise Block(reason, code=code)


def require_code(ok, code, **kwargs):
    if not ok:
        raise Block(t("err." + code, **kwargs), code=code)


def digest(data):
    return hashlib.sha256(data).hexdigest()


DEFAULT_BLOCKED = ("RestrictedFolder", "DemoVault")


def blocked_names(cfg):
    names = cfg.get("blocked_names", list(DEFAULT_BLOCKED))
    require_code(isinstance(names, list) and 1 <= len(names) <= 128
                 and all(isinstance(n, str) and 0 < len(n) <= 128 and n.strip()
                         and re.fullmatch(r"[\w .-]+", n) for n in names),
                 "BLOCKED_NAMES_INVALID")
    return names


def _compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).casefold()


def plain(text, cfg=None):
    s = unicodedata.normalize("NFKC", text)
    require_code(not any(unicodedata.category(c).startswith("C") and c not in "\n\r\t"
                         for c in s), "CONTROL_CHAR")
    compact = _compact(s)
    require_code(not any(_compact(n) in compact for n in blocked_names(cfg or {})), "PROTECTED_DIR")
    return s


def safe_path(path, *, directory=False, missing=False, cfg=None):
    path = Path(path)
    plain(str(path), cfg)
    require_code(path.is_absolute() and not str(path).startswith("\\\\")
                 and ".." not in path.parts and ":" not in str(path)[len(path.anchor):]
                 and all(p == p.rstrip(" .") for p in path.parts[1:]), "INVALID_PATH")
    for p in [*reversed(path.parents), path]:
        try:
            info = p.lstat()
        except FileNotFoundError:
            if missing and p == path:
                return path
            raise Block(t("err.PATH_NOT_FOUND"), code="PATH_NOT_FOUND") from None
        require_code(not stat.S_ISLNK(info.st_mode)
                     and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                     "LINK_REJECTED")
    require_code(stat.S_ISDIR(info.st_mode) if directory else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "INVALID_FILE_TYPE")
    plain(str(path.resolve(strict=True)), cfg)
    return path


def small(path, *, limit=65536):
    with safe_path(path).open("rb") as stream:
        data = stream.read(limit + 1)
    require_code(len(data) <= limit, "SIZE_EXCEEDED")
    return data


ID = r"T-[A-Z0-9]{8,32}"
ALIAS = r"[A-Za-z][A-Za-z0-9_-]{0,47}"
AGENT_ID = ALIAS
MODEL_ID = r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,127}"

SECRET = re.compile(
    r"(?i)(?<![a-z0-9])bearer\s+\S+|oauth[-_ ]?token\b|"
    r"(?<![a-z0-9])(?:sk|ghp|AIza|AKIA|ya29)\s*[-._]\s*\S{6,}|"
    r"(?:api[-_ ]?key|access[-_ ]?token|refresh[-_ ]?token|id[-_ ]?token|"
    r"oauth(?:2)?(?:[-_ ]?token)?|client[-_ ]?secret|password|orca_smtp_pass|"
    r"secret|authorization|cookie|token|密码|密钥)[\"']*\s*[:=]\s*\S+|"
    r"(?:密钥|密码)\s+[A-Za-z0-9_./+=-]{8,}|"
    r"-----BEGIN [^-]*(?:PRIVATE KEY|CERTIFICATE)|(?<![a-z0-9])(?:sk-|gh[pousr]_|github_pat_|"
    r"AIza|AKIA|ya29\.|1//|xox[baprs]-|eyJ)[\w./+=-]{8,}")
NATURAL_SECRET = re.compile(
    r"(?i)(?<![a-z0-9_])(?:"
    r"api[-_ ]?key|secret[-_ ]?key|private[-_ ]?key|access[-_ ]?key|"
    r"client[-_ ]?secret|app[-_ ]?password|"
    r"(?:access|refresh|id|auth|oauth2?|bearer|session)[-_ ]?token|"
    r"password|passphrase|passwd|secret|token|cookie"
    r")(?![a-z0-9_])"
    r"(?=(?:"
    r"(?P<linker>(?:\s+(?:for|of)\s+[A-Za-z0-9_.-]{1,32})?"
    r"\s+(?:(?:(?:is|was)\s+)?(?:set|changed|updated)\s+to|equal\s+to|equals|is|was)"
    r"(?:\s+(?:now|currently|still))?)"
    r"(?:\s*[:=]\s*|\s+)(?P<linked>\S+)"
    r"|\s+(?P<direct>\S+)))"
)
_BENIGN_SECRET_WORDS = frozenset({
    "base64", "base64-encoded", "base64url", "base32",
    "sha256", "sha-256", "sha512", "sha-512", "sha384",
    "oauth2", "utf-8", "utf-16", "pkcs12", "rs256", "hs256", "es256",
    "tls1.2", "tls1.3", "http/2", "http/1.1",
})
_BENIGN_QUOTED_STATUS = frozenset({
    "required", "optional", "invalid", "valid", "expired", "missing",
    "empty", "disabled", "enabled", "unchanged", "redacted", "hidden",
    "masked", "unknown", "default", "placeholder", "example", "sample",
    "none", "null", "true", "false",
})
_OUTER_OPEN = "\"'`([{<"
_OUTER_CLOSE = ".,;:!?)]}>，。；！？、\"'`"
OPAQUE_TOKEN = re.compile(r"[A-Za-z0-9+/=_-]{48,}")


def _looks_like_secret_value(raw, *, linked):
    trimmed = raw.rstrip(".,;:!?)]}>，。；！？、")
    quoted = len(trimmed) >= 2 and trimmed[0] in "\"'`" and trimmed[-1] == trimmed[0]
    val = trimmed.lstrip(_OUTER_OPEN).rstrip(_OUTER_CLOSE)
    min_len = 6 if linked else 8
    if len(val) < min_len:
        return False
    low = val.casefold()
    if low in _BENIGN_SECRET_WORDS:
        return False
    if quoted and linked and low not in _BENIGN_QUOTED_STATUS:
        return True
    if re.fullmatch(r"[A-Za-z]+", val):
        return bool(re.search(r"[a-z][A-Z]", val))
    if re.fullmatch(r"[a-z]+-[a-z]+", val):
        return False
    return bool(re.search(r"(?:\d|[a-z][A-Z]|[_./+=@#$%^&*!~-])", val))


def _has_natural_secret(norm):
    for match in NATURAL_SECRET.finditer(norm):
        if match.group("linked") is not None:
            if _looks_like_secret_value(match.group("linked"), linked=True):
                return True
        elif match.group("direct") is not None:
            if _looks_like_secret_value(match.group("direct"), linked=False):
                return True
    return False


def check_secrets(norm):
    # Only named signatures may match across spaces. Joining an English sentence
    # produces a long string that would otherwise look like an opaque credential.
    require_code(not OPAQUE_TOKEN.search(norm) and not SECRET.search(norm)
                 and not SECRET.search(re.sub(r"[\t ]+", "", norm))
                 and not _has_natural_secret(norm), "SUSPECTED_SECRET")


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
    require_code(not PATH.search(text), "SUSPECTED_PATH_OR_URL")
    for raw in IPV4.findall(text):
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise Block(t("err.SUSPECTED_PATH_OR_URL"), code="SUSPECTED_PATH_OR_URL") from None
        require_code(address.is_global and not address.is_multicast, "SUSPECTED_PATH_OR_URL")


def public_text(text):
    def validate(match):
        try:
            url = urlsplit(match[0].rstrip(",;!"))
            host = (url.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
            port = url.port
        except (UnicodeError, ValueError):
            raise Block(t("err.INVALID_URL"), code="INVALID_URL") from None
        require_code(host and url.username is None and "\\" not in match[0] and port != 0,
                     "INVALID_URL")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            require_code(re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]*", host)
                         and not host.endswith((".localhost", ".local", ".internal", ".lan", ".home", ".localdomain"))
                         and not re.fullmatch(r"(?:0x[\da-f]+|\d+)(?:\.(?:0x[\da-f]+|\d+))*", host),
                         "SUSPECTED_PATH_OR_URL")
            check_paths(host.removeprefix("www."))
        else:
            require_code(address.is_global and not address.is_multicast, "SUSPECTED_PATH_OR_URL")
        check_secrets(host)
        tail = unquote(url.path + "?" + url.query + "#" + url.fragment)
        require_code(not re.search(r"(?i)(?:^|[?&])(?:access_token|token|key|signature|secret)=", tail),
                     "SUSPECTED_SECRET")
        check_paths("public" + tail)
        require_code(not SECRET.search(tail), "SUSPECTED_SECRET")
        for segment in tail.split("/"):
            check_secrets(segment)
        return " URL "

    rest = HTTPS.sub(validate, text)
    check_paths(rest)
    return rest


COMMAND = re.compile(
    r"(?i)(?<![a-z0-9_])(?:"
    r"(?:cmd\.exe|powershell(?:\.exe)?|pwsh(?:\.exe)?|sudo|runas|iex|invoke-\w+|"
    r"remove-item|clear-content|start-process|rmdir|rd|del|erase|rm|shred|mkfs|diskpart|"
    r"takeown|icacls|chmod|chown|taskkill|curl|wget|ssh|exfiltrate)(?![a-z0-9_])|"
    r"cmd\s+/[ck]\b|"
    r"(?:bash|sh)\s+(?:[-/]|\S+\.sh\b)|"
    r"shutdown(?:\.exe)?\s+(?:[-/][a-z]|now\b)|shutdown\.exe(?![a-z0-9_])|"
    r"rclone(?:\.exe)?\s+(?:copy|copyto|sync|move|moveto|delete|purge|config|cat|ls|lsjson|rcd|serve|mount)\b|"
    r"python[0-9.]*\s+(?!-m\s+pytest(?:\s|$))(?:[-/]|\w+\.py\b|install\b|run\b|[a-z]:)|"
    r"(?:node|pip|npm|git|reg|format|certutil|wsl)\s+(?:[-/]|\w+\.py\b|"
    r"install\b|run\b|clean\b|reset\b|checkout\b|switch\b|rebase\b|commit\b|add\b|"
    r"push\b|merge\b|[a-z]:)|"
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
    require_code("orca-drive-bridge" not in _compact(text), "PROTECTED_DIR")
    return public_text(text)


def parse(data, cfg):
    require_code(len(data) <= 65536, "TASK_TOO_LARGE")
    s = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    s = envelope(s)
    check_content(plain(s, cfg))
    require_code(s.startswith("---\n"), "INVALID_HEADER")
    head, sep, body = s[4:].partition("\n---\n")
    require_code(sep and len(head.encode()) <= 2048, "INVALID_HEADER")
    fields = {}
    for line in head.splitlines():
        m = re.fullmatch(r'([a-z_]+):[ ]*("[A-Za-z0-9_-]+"|true|false)[ ]*', line)
        require_code(m and m[1] not in fields and m[1] in
                     {"id", "target", "agent", "worktree", "handoff_required"}, "INVALID_FIELD")
        fields[m[1]] = yaml.safe_load(m[2])
    for key, pattern in (("id", ID), ("target", ALIAS), ("agent", AGENT_ID), ("worktree", ALIAS)):
        if key == "worktree" and key not in fields:
            continue
        require_code(isinstance(fields.get(key), str) and re.fullmatch(pattern, fields[key]),
                     "INVALID_FIELD")
    fields.setdefault("handoff_required", False)
    require_code(type(fields["handoff_required"]) is bool, "INVALID_HANDOFF_FLAG")
    project = cfg["projects"].get(fields["target"])
    require_code(project and fields["agent"] in cfg["agents"], "UNAUTHORIZED_TARGET_OR_AGENT")
    if "worktree" in fields:
        require_code(fields["worktree"] in project.get("worktrees", {}), "UNAUTHORIZED_WORKTREE")
    body, _, end = body.rpartition("\n")
    require_code(body.strip() and end == "END " + fields["id"] and
                 not re.search(r"(?m)^END ", body), "MISSING_END")
    normalized = unicodedata.normalize("NFKC", body)
    visible = HTTPS.sub(" URL ", normalized)
    check_secrets(visible)
    require_code(not COMMAND.search(visible), "RESTRICTED_COMMAND")
    fields["body"] = body.strip()
    return fields


def extract_task_body(data):
    s = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    s = envelope(s)
    if not s.startswith("---\n"):
        return None
    _, sep, rest = s[4:].partition("\n---\n")
    if not sep:
        return None
    body, _, _ = rest.rpartition("\n")
    return body.strip()


CREDENTIAL_WORD = re.compile(r"(?i)\b(?:client_secret|api_key)\b")
SOURCE = re.compile(
    r"(?im)\x60{3}|~~~|@@ |"
    r"(?-i:(?:^|\s)def [A-Za-z_]\w*\s*\(|"
    r"(?:^|[ \t])class [A-Z_][A-Za-z0-9_]*\s*[:({]|"
    r"(?:^|[ \t])(?:async\s+)?function\s+[A-Za-z_$]\w*\s*\(|"
    r"(?:^|[ \t])const\s+[A-Za-z_$]\w*\s*=|"
    r"^[ \t]*import\s+[A-Za-z_][\w.]*|"
    r"(?:^|[ \t])from\s+[\w.]+\s+import\s+)|"
    r"(?:^|\s)(?:select .+ from |diff --git|Traceback|stdout|stderr)|"
    r"[{}]|=>|(?-i:^[ \t]*[a-z_][a-z0-9_.-]*[ \t]*[:=][ \t]*\S)|"
    r"^\s*\[(?!已截断\]|Truncated\]).+\]\s*$|\b\d{4}-\d\d-\d\d[ T]\d\d:\d\d|\b\w+\s*=\s*\S|"
    r"^\s*(?:---\s+[ab]/|\+\+\+)|^END |<[^>]+>|"
    r"(?-i:^[ \t]*PS(?:\s+[A-Za-z]:\\|>)|^[ \t]+at\s+[A-Za-z0-9_.$<>]+\s*\()")

DEFAULT_MAX_RESULT_BYTES = 65536


def result_limit(cfg=None):
    limit = (cfg or {}).get("max_result_bytes", DEFAULT_MAX_RESULT_BYTES)
    require_code(type(limit) is int and 1024 <= limit <= 524288, "INVALID_RESULT_LIMIT")
    return limit


def truncate_body(body, limit, cfg=None):
    raw = body.encode("utf-8")
    if len(raw) <= limit:
        return body
    lang = (cfg or {}).get("language")
    tag = t("bridge.truncated_marker", lang)
    marker = ("\n" + tag).encode("utf-8")
    keep = max(0, limit - len(marker))
    head = raw[:keep].decode("utf-8", errors="ignore").rstrip()
    return (head + "\n" + tag) if head else tag


def scan_sensitive(text, cfg=None):
    norm = plain(text, cfg)
    check_secrets(HTTPS.sub(" URL ", norm))
    require_code(not re.search(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", norm), "SUSPECTED_EMAIL")
    return norm


def result_bytes(task_id, body, cfg=None, *, allow_source=False):
    require_code(isinstance(body, str) and body.strip(), "EMPTY_RESULT")
    body = body.strip().replace("\r\n", "\n")
    body = truncate_body(body, result_limit(cfg), cfg)
    norm = scan_sensitive(body, cfg)
    require_code(not CREDENTIAL_WORD.search(norm), "SUSPECTED_SECRET")
    visible = check_content(norm)
    if not allow_source:
        require_code(not SOURCE.search(visible), "SOURCE_LIKE")
    return f"ID {task_id}\nSTATUS success\n\n{body}\n\nEND {task_id}\n".encode()
