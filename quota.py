"""Read-only quota collection and fixed-schema, single-writer reporting."""
import json
import logging
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from local_settings import executable
from policy import Block, require, scan_sensitive

UTC = timezone.utc
QUOTA_AGENTS = ("codex", "antigravity")


def supported_agents(cfg=None):
    agents = (cfg or {}).get("agents", QUOTA_AGENTS)
    return [agent for agent in QUOTA_AGENTS if agent in agents]


def iso(text):
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text)


# Read only the signed-in local CLI's rate-limit windows over stdio.
def _codex_windows(stream_in, stream_out):
    def rpc(method, params, request_id=None):
        msg = {"method": method, "params": params}
        if request_id is not None:
            msg["id"] = request_id
        stream_in.write((json.dumps(msg) + "\n").encode())
        stream_in.flush()
        if request_id is not None:
            for line in stream_out:
                event = json.loads(line)
                if event.get("id") == request_id:
                    return event["result"]
            raise RuntimeError("Codex quota unavailable")

    rpc("initialize", {"clientInfo": {"name": "orca_drive_bridge", "version": "1.0"},
                       "capabilities": {"experimentalApi": True}}, "init")
    rpc("initialized", {})
    limits = rpc("account/rateLimits/read", {}, "quota")["rateLimits"]
    return [{k: limits[w][k] for k in ("windowDurationMins", "usedPercent", "resetsAt")}
            for w in ("primary", "secondary")]


def codex_windows(exe):
    with subprocess.Popen([str(exe), "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as child:
        deadline = threading.Timer(35, child.kill)
        deadline.start()
        try:
            return _codex_windows(child.stdin, child.stdout)
        except Exception:
            logging.warning("tool=codex stage=rateLimits exit=%s category=NO_QUOTA_RESPONSE",
                            child.poll() if child.poll() is not None else "unknown")
            raise
        finally:
            deadline.cancel()
            child.stdin.close()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()


def quota_tool(name, cfg):
    if cfg.get(name):
        return executable(cfg[name], cfg)
    local = Path.home() / "AppData/Local"
    if name == "codex":
        versions = (local / "OpenAI/Codex/bin").glob("*/codex.exe")
        path = max(versions, key=lambda p: p.stat().st_mtime, default=None)
    else:
        path = local / "agy/bin/agy.exe"
    if path and path.exists():
        return executable(str(path), cfg)
    return executable(name + ".exe", cfg)


def quota_failure(exc):
    if isinstance(exc, Block):
        return exc.code
    if isinstance(exc, (KeyError, TypeError, ValueError)):
        return "QUOTA_INVALID_RESPONSE"
    if isinstance(exc, (OSError, subprocess.TimeoutExpired)):
        return "TOOL_UNAVAILABLE_OR_TIMEOUT"
    return "TOOL_CALL_FAILED"


def collect(cfg=None):
    from adapters import run

    cfg = cfg or {}
    enabled = supported_agents(cfg)
    if not enabled:
        return None

    def read(name):
        tool = quota_tool(name, cfg)
        if name == "codex":
            return codex_windows(tool)
        return json.loads(run([tool, "usage", "--json"], timeout=35))

    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = {name: workers.submit(read, name)
                   for name, agent in (("codex", "codex"), ("agy", "antigravity"))
                   if agent in enabled}
    now = datetime.now().astimezone()
    reports = []
    for name, future in pending.items():
        try:
            data = future.result()
            if name == "codex":
                reports.append(format_report(data, None, now))
            else:
                reports.append(format_report(None, data, now))
        except Exception as exc:
            logging.warning("quota_collect_failed tool=%s category=%s", name, quota_failure(exc))
    require(reports, "No complete quota pool available", code="QUOTA_POOL_EMPTY")
    lines = reports[0].splitlines()[:2]
    for report_data in reports:
        lines.extend(report_data.splitlines()[2:])
    return validate_report(b"\n".join(lines) + b"\n")


def _number(value, high):
    require(type(value) in (int, float) and 0 <= value <= high, "Invalid quota value")
    return value


def _utc(t):
    return t.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


POOLS = ("Codex", "AGY Gemini", "AGY Claude")
WINDOWS = ("5h", "weekly")


def format_report(codex, agy, now):
    require(now.utcoffset() is not None, "Missing timezone")
    rows = {}

    def add(pool, window, remaining, reset):
        key = (pool, window)
        require(key not in rows, "Duplicate quota pool")
        if reset is None:
            require(remaining == 100, "Missing reset time for non-full window")
        else:
            require(reset.utcoffset() is not None and reset > now, "Expired quota window")
        rows[key] = (remaining, _utc(reset) if reset else "-")

    for entry in codex or ():
        window = {300: "5h", 10080: "weekly"}[entry["windowDurationMins"]]
        stamp = entry["resetsAt"]
        require(stamp is None or type(stamp) is int, "Invalid timestamp format")
        add("Codex", window, 100 - _number(entry["usedPercent"], 100),
            datetime.fromtimestamp(stamp, UTC) if stamp is not None else None)

    if agy is not None:
        require(agy["status"] == "SUCCESS" and agy["command"]["name"] == "usage", "AGY query failed")
    for group in agy["command"]["data"]["groups"] if agy is not None else ():
        # Never interpolate provider labels, IDs, descriptions or any raw responses.
        match = re.match(r"^(Gemini|Claude)\b", group["name"], re.I)
        if not match:
            continue
        pool = "AGY Gemini" if match[1].lower() == "gemini" else "AGY Claude"
        for bucket in group["buckets"]:
            window = bucket["window"]
            if (window not in WINDOWS or bucket.get("disabled")
                    or "disabled" in str(bucket.get("description", "")).lower()):
                continue
            stamp = bucket.get("reset_time")
            add(pool, window, 100 * _number(bucket["remaining_fraction"], 1),
                iso(stamp) if stamp is not None else None)

    require(any(all((p, w) in rows for w in WINDOWS) for p in POOLS), "Incomplete quota windows")
    lines = ["Local " + now.isoformat(timespec="seconds"), "UTC " + _utc(now)]
    for pool in POOLS:
        for window in WINDOWS:
            if (pool, window) in rows:
                percent, reset = rows[pool, window]
                lines.append(f"{pool} {window} {percent:.2f}% reset {reset}")
    return validate_report(("\n".join(lines) + "\n").encode("ascii"))


# Independent final allowlist at the upload boundary. ISO times are intentional
# here, unlike arbitrary timestamps in a task transcript.
_TIME = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
_ROW = re.compile(r"(Codex|AGY Gemini|AGY Claude) (5h|weekly) "
                  r"(100\.00|[0-9]{1,2}\.[0-9]{2})% reset (" + _TIME + r"Z|-)")


def validate_report(data):
    require(type(data) is bytes and len(data) <= 1024 and data.endswith(b"\n"), "Invalid snapshot format")
    text = data.decode("ascii")
    scan_sensitive(text)
    lines = text[:-1].split("\n")
    require(4 <= len(lines) <= 8
            and re.fullmatch("Local " + _TIME + r"[+-][0-9]{2}:[0-9]{2}", lines[0])
            and re.fullmatch("UTC " + _TIME + "Z", lines[1]), "Invalid capture timestamp")
    taken = iso(lines[1][4:])
    require(taken == datetime.fromisoformat(lines[0][6:]), "Mismatched capture timestamp")
    seen = set()
    for line in lines[2:]:
        m = _ROW.fullmatch(line)
        require(m and (m[1], m[2]) not in seen, "Non-allowlisted quota field")
        seen.add((m[1], m[2]))
        require(m[3] == "100.00" if m[4] == "-" else iso(m[4]) > taken,
                "Invalid reset timestamp")
    require(any(all((p, w) in seen for w in WINDOWS) for p in POOLS), "Missing required windows")
    return data


def report(root, drive):
    if not supported_agents(getattr(drive, "cfg", None)):
        logging.info("quota_refresh_skipped reason=QUOTA_UNSUPPORTED")
        return "unsupported"
    try:
        stage = "collect"
        data = collect(drive.cfg)
        if data is None:
            logging.info("quota_refresh_skipped reason=QUOTA_UNSUPPORTED")
            return "unsupported"
        stage = "rclone_upload"
        drive.upload_quota(root, data)
    except Exception as exc:
        logging.warning("quota_refresh_failed stage=%s category=%s", stage, quota_failure(exc))
        return False
    logging.info("quota_snapshot_updated")
    return True


class Reporter:
    """One background writer even when a task finishes during a timed refresh."""
    def __init__(self, root, drive, cfg):
        self.root, self.drive = root, drive
        self.supported = bool(supported_agents(cfg))
        self.enabled = bool(cfg.get("quota_report_enabled", False)) and self.supported
        self.period = cfg.get("quota_report_interval_minutes", 15) * 60
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.thread = None
        self.manual = False
        self.on_result = None

    def __enter__(self):
        if self.enabled or self.manual:
            self.thread = threading.Thread(target=self._loop, name="quota-report")
            self.thread.start()
        return self

    def __exit__(self, *_):
        if self.thread:
            self.stop.set()
            self.wake.set()
            self.thread.join()

    def after_task(self):
        if not self.enabled:
            return
        if self.thread:
            self.wake.set()
        else:  # --once
            report(self.root, self.drive)

    def _loop(self):
        if not self.enabled:
            self.wake.wait()  # Tray allows manual refresh without enabling the timer.
        while not self.stop.is_set():
            self.wake.clear()
            ok = report(self.root, self.drive)
            if self.on_result:
                self.on_result(ok)
            if not self.stop.is_set():
                self.wake.wait(self.period if self.enabled else None)
