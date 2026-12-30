"""Windows tray entry point. The existing bridge remains the only task processor."""
import ctypes
import sys
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import re
from collections import deque
from contextlib import closing, nullcontext
from pathlib import Path

import bridge
import i18n
import quota
import setup_tools
from i18n import t
from local_settings import cli_cmd, inherit_proxy
from policy import Block, safe_path, small

NAME = "Orca Drive Bridge"
COLORS = {"running": "#09835D", "pending": "#2563EB", "paused": "#BD7500", "error": "#C93842"}
AUTH_MAIL_CODES = {"TOKEN_HTTP_400", "TOKEN_HTTP_401", "AUTH_REQUIRED", "REFRESH_FAILED", "AUTH_FAILED"}

REASON_CODES = {
    "CLI_FAILED", "TIMEOUT", "LOCAL_IO", "INVALID_DATA", "INTERNAL_ERROR",
    "SESSION_MISMATCH", "REQUEST_MISMATCH", "SEND_UNCERTAIN", "READBACK_UNCONFIRMED",
    "DUPLICATE_NAME", "SOURCE_CONFLICT", "SNAPSHOT_CONFLICT", "UPLOAD_UNCONFIRMED",
    "ROUTE_CHANGED", "TASK_CHANGED", "SUSPECTED_PATH_OR_URL", "INVALID_URL",
    "PROTECTED_DIR", "SUSPECTED_SECRET", "SUSPECTED_EMAIL", "SOURCE_LIKE",
    "REPLY_INVALID", "RESTRICTED_COMMAND", "MISSING_END", "INVALID_HEADER",
    "INVALID_FIELD", "UNAUTHORIZED_TARGET_OR_AGENT", "UNAUTHORIZED_WORKTREE",
    "SIZE_EXCEEDED", "TASK_TOO_LARGE", "CONTROL_CHAR", "FILENAME_ID_MISMATCH",
    "INVALID_HANDOFF_FLAG",
    "CHAT_NOT_STARTED", "TURN_UNCONFIRMED", "EMPTY_RESULT", "ORCA_UNCONFIRMED",
    "PROMPT_FILE_MODIFIED", "UPLOAD_FILE_CHANGED", "SNAPSHOT_CHANGED",
    "TARGET_CHANGED", "RESULT_FORMAT_ERROR", "DRIVE_LIST_ERROR",
    "BRIDGE_DIR_FORBIDDEN", "GIT_NOT_FOUND", "GIT_ROOT_REQUIRED",
    "WORKTREE_MISMATCH", "INVALID_PATH", "PATH_NOT_FOUND", "LINK_REJECTED",
    "INVALID_FILE_TYPE",
}

LEGACY_REASON_KEYWORDS = (
    ("独立 Chat", "CHAT_NOT_STARTED"),
    ("独立轮次", "TURN_UNCONFIRMED"),
    ("结果为空", "EMPTY_RESULT"),
    ("会话", "SESSION_MISMATCH"),
    ("请求", "REQUEST_MISMATCH"),
    ("发送意图", "SEND_UNCERTAIN"),
    ("回读", "READBACK_UNCONFIRMED"),
    ("同名冲突", "DUPLICATE_NAME"),
    ("来源冲突", "SOURCE_CONFLICT"),
    ("冲突", "SNAPSHOT_CONFLICT"),
    ("上传", "UPLOAD_UNCONFIRMED"),
    ("路由", "ROUTE_CHANGED"),
    ("任务变化", "TASK_CHANGED"),
    ("路径", "SUSPECTED_PATH_OR_URL"),
    ("网址", "INVALID_URL"),
    ("保护", "PROTECTED_DIR"),
    ("密钥", "SUSPECTED_SECRET"),
    ("邮箱", "SUSPECTED_EMAIL"),
    ("源码", "SOURCE_LIKE"),
    ("回复", "REPLY_INVALID"),
    ("受限指令", "RESTRICTED_COMMAND"),
    ("END", "MISSING_END"),
    ("任务头", "INVALID_HEADER"),
    ("字段", "INVALID_FIELD"),
    ("未授权", "UNAUTHORIZED_TARGET_OR_AGENT"),
    ("超限", "SIZE_EXCEEDED"),
    ("控制字符", "CONTROL_CHAR"),
    ("文件名", "FILENAME_ID_MISMATCH"),
    ("交接开关", "INVALID_HANDOFF_FLAG"),
)


def draw_icon(state):
    """Use the desktop artwork with a high-contrast bottom-right status badge."""
    from PIL import Image, ImageDraw
    try:
        art = bridge.ROOT / "assets/bridge.ico"
        if not art.exists():
            return _fallback_icon(state)
        with Image.open(safe_path(art), formats=["ICO"]) as source:
            if (256, 256) not in source.ico.sizes():
                raise ValueError("Missing full-size artwork")
            img = source.ico.getimage((256, 256)).convert("RGBA")
    except (Block, OSError, ValueError, SyntaxError):
        logging.warning("Custom icon unavailable; using fallback icon")
        return _fallback_icon(state)

    draw = ImageDraw.Draw(img)
    draw.ellipse((145, 145, 255, 255), fill="#242735")
    draw.ellipse((149, 149, 251, 251), fill="white")
    draw.ellipse((159, 159, 241, 241), fill=COLORS[state])
    return img.resize((64, 64), Image.Resampling.LANCZOS)


def _fallback_icon(state):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (192, 192))
    draw = ImageDraw.Draw(img)
    draw.ellipse((4, 4, 187, 187), fill=COLORS[state], outline="white", width=6)
    if state == "paused":
        for x in (60, 108):
            draw.rounded_rectangle((x, 53, x + 24, 139), 5, fill="white")
    elif state == "pending":
        draw.ellipse((46, 46, 146, 146), outline="white", width=14)
        draw.line((96, 66, 96, 102), fill="white", width=12)
        draw.line((96, 102, 124, 114), fill="white", width=12)
    elif state == "error":
        draw.rounded_rectangle((84, 40, 108, 110), 9, fill="white")
        draw.ellipse((83, 123, 109, 149), fill="white")
    else:
        draw.arc((37, 65, 155, 188), 180, 360, fill="white", width=15)
        draw.line((29, 115, 163, 115), "white", 14)
        for x in (45, 147):
            draw.line((x, 63, x, 139), "white", 14)
    return img.resize((64, 64), Image.Resampling.LANCZOS)


def install_hooks():
    def report(origin, error, tb):
        # Never format the exception, stack, filenames, locals or thread names.
        while tb and tb.tb_next:
            tb = tb.tb_next
        logging.error("unhandled_exception origin=%s category=%s line=%d", origin,
                      bridge.failure_code(error) if not isinstance(error, Block) else "POLICY",
                      tb.tb_lineno if tb else 0)

    sys.excepthook = lambda kind, error, tb: report("main_thread", error, tb)
    threading.excepthook = lambda args: report("worker_thread", args.exc_value, args.exc_traceback)


def guarded(callback):
    def invoke():
        try:
            callback()
        except Exception:
            logging.warning("tray_menu_action_failed")
    return invoke


def menu(ui, tray):
    def item(label, action):
        return ui.MenuItem(label, guarded(action))
    return ui.Menu(
        item(lambda _: t("tray.menu.status"), lambda: tray.request("status")),
        item(lambda _: t("tray.menu.audit"), lambda: tray.request("audit")),
        item(lambda _: t("tray.menu.reviews"), lambda: tray.request("reviews")),
        ui.Menu.SEPARATOR,
        item(lambda _: t("tray.menu.resume") if tray.paused else t("tray.menu.pause"), tray.toggle),
        item(lambda _: t("tray.menu.sample"), lambda: tray.request("sample")),
        item(lambda _: t("tray.menu.doctor"), lambda: tray.request("doctor")),
        item(lambda _: t("tray.menu.reload"), lambda: tray.request("reload")),
        ui.Menu.SEPARATOR,
        item(lambda _: t("tray.menu.quota"), tray.refresh),
        item(lambda _: t("meta.switch_label"), tray.switch_language),
        ui.Menu.SEPARATOR,
        item(lambda _: t("tray.menu.open_log"), lambda: tray.open("logs/bridge.log")),
        item(lambda _: t("tray.menu.open_config"), lambda: tray.open("config.yaml")),
        item(lambda _: t("tray.menu.open_folder"), lambda: tray.open("")),
        ui.Menu.SEPARATOR,
        item(lambda _: t("tray.menu.exit"), tray.exit),
    )


def review_summary(reason, lang=None):
    # Prioritize fixed error codes; keep legacy Chinese keyword fallback for old SQLite databases.
    if reason in REASON_CODES:
        return t("reason." + reason, lang)
    text = reason or ""
    for keyword, code in LEGACY_REASON_KEYWORDS:
        if keyword in text:
            return t("reason." + code, lang)
    return t("reason.UNKNOWN", lang)


def format_wait(seconds, lang=None):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return t("tray.wait.sec", lang, n=seconds)
    minutes, _ = divmod(seconds, 60)
    if minutes < 60:
        return t("tray.wait.min", lang, n=minutes)
    hours, minutes = divmod(minutes, 60)
    return t("tray.wait.hm", lang, h=hours, m=minutes) if minutes else t("tray.wait.h", lang, h=hours)


def persist_language(root, lang):
    """Safely update or insert the top-level language line in config.yaml."""
    path = safe_path(root / "config.yaml", missing=True)
    if not path.exists():
        return False
    raw = small(path).decode("utf-8-sig")
    eol = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    replaced = False
    for index, line in enumerate(lines):
        if re.match(r"^[ \t]*language[ \t]*:", line):
            lines[index] = f"language: {lang}"
            replaced = True
            break
    if not replaced:
        lines.insert(0, f"language: {lang}")
    updated = eol.join(lines) + eol
    with tempfile.TemporaryDirectory(dir=root) as folder:
        tmp = Path(folder) / "config.yaml"
        with tmp.open("x", encoding="utf-8") as stream:
            stream.write(updated)
        tmp.replace(path)
    return True


def maybe_launch_wizard(root):
    cfg_path = safe_path(root / "config.yaml", missing=True)
    if cfg_path.exists() and not setup_tools.is_empty_template(root, cfg_path):
        return False
    choice = ctypes.windll.user32.MessageBoxW(
        None,
        t("tray.wizard.prompt"),
        NAME,
        0x24,
    )
    if choice == 6:
        if getattr(sys, "frozen", False):
            cli = root / "OrcaDriveBridge-cli.exe"
            cmd = [str(cli), "--init", "--pause"] if cli.is_file() else [sys.executable, "--init", "--pause"]
        else:
            exe = Path(sys.executable)
            py = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
            cmd = [str(py if py.is_file() else exe), "-X", "utf8", str(root / "cli_entry.py"), "--init", "--pause"]
        subprocess.Popen(cmd, cwd=str(root), shell=False,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    return True


class Tray:
    def __init__(self, root):
        self.root = root
        self.icon = None
        self.dialog_process = None
        self.images = {key: draw_icon(key) for key in COLORS}
        self.guard = threading.RLock()
        self.interrupt = threading.Event()
        self.actions = deque()
        self.stopping = False
        self.requested_exit = False
        self.paused = False
        self.failed = False
        self.poll_issue_key = ""
        self.pending_audit = False
        self.waiting_info = None
        self.quota_issue = False
        self.mail_issue_kind = ""
        self.mail_fail_count = 0
        self.mail_alerted = False
        self.refreshing = False
        self.manual_quota_pending = False
        self.reporter = None
        self.worker = threading.Thread(target=self._run, name="bridge-poll")

    def _waiting_text(self):
        if not self.waiting_info:
            return ""
        count, tid, elapsed_sec, waits = self.waiting_info
        elapsed = format_wait(elapsed_sec)
        if count == 1:
            suffix = t("tray.status.waiting_rounds", count=waits) if waits else ""
            return t("tray.status.waiting_one", tid=tid, elapsed=elapsed, suffix=suffix)
        return t("tray.status.waiting_many", count=count, elapsed=elapsed)

    def _mail_issue_text(self):
        if self.mail_issue_kind == "auth":
            return t("tray.mail.auth_expired")
        if self.mail_issue_kind == "fail":
            return t("tray.mail.fail_count", count=self.mail_fail_count)
        return ""

    def status(self):
        if self.stopping:
            return "paused", t("tray.status.stopping")
        if self.failed:
            return "error", t("tray.status.failed")
        parts = [t("tray.status.paused") if self.paused else t("tray.status.running")]
        poll_text = t(self.poll_issue_key) if self.poll_issue_key else ""
        mail_text = self._mail_issue_text()
        if poll_text:
            parts.append(poll_text)
        if mail_text:
            parts.append(mail_text)
        if self.quota_issue:
            parts.append(t("tray.status.quota_failed"))
        if self.pending_audit:
            parts.append(t("tray.status.pending"))
        wait_text = self._waiting_text()
        if wait_text:
            parts.append(wait_text)
        if self.refreshing:
            parts.append(t("tray.status.refreshing_quota"))
        if poll_text or self.quota_issue or mail_text:
            color = "error"
        elif self.pending_audit:
            color = "pending"
        elif self.paused:
            color = "paused"
        else:
            color = "running"
        return color, " · ".join(parts)

    def _paint(self):
        color, text = self.status()
        if self.icon is not None:
            try:
                if self.icon.icon is not self.images[color]:
                    self.icon.icon = self.images[color]
                self.icon.title = (NAME + " · " + text)[:120]
            except Exception:
                logging.warning("tray_paint_failed")

    def toggle(self):
        with self.guard:
            if self.stopping or self.failed:
                return
            self.paused = not self.paused
            self.interrupt.set()
            logging.info("polling_paused" if self.paused else "polling_resumed")
            self._paint()

    def switch_language(self):
        new_lang = "zh-CN" if i18n.get_language() == "en" else "en"
        i18n.set_language(new_lang)
        saved = False
        try:
            saved = persist_language(self.root, new_lang)
        except Exception:
            logging.warning("persist_language_failed")
        with self.guard:
            self._paint()
            if self.icon is not None and hasattr(self.icon, "update_menu"):
                try:
                    self.icon.update_menu()
                except Exception:
                    logging.warning("tray_menu_update_failed")
        self.alert(t("tray.alert.lang_switched") if saved else t("tray.alert.lang_save_warn"))

    def refresh(self):
        with self.guard:
            if self.stopping or self.failed or self.refreshing:
                return
            self.refreshing = True
            self.manual_quota_pending = True
            if self.reporter is not None:
                self.reporter.wake.set()
            self._paint()

    def quota_result(self, ok):
        notify_unsupported = False
        with self.guard:
            self.refreshing = False
            was_manual = self.manual_quota_pending
            self.manual_quota_pending = False
            if ok == "unsupported":
                self.quota_issue = False
                notify_unsupported = was_manual
            else:
                self.quota_issue = not ok
            self._paint()
        if notify_unsupported:
            self.alert(t("tray.quota.unsupported_alert"))

    def mail_result(self, ok, code=""):
        alert_msg = ""
        with self.guard:
            if ok:
                self.mail_fail_count = 0
                self.mail_issue_kind = ""
                self.mail_alerted = False
            else:
                self.mail_fail_count += 1
                if code in AUTH_MAIL_CODES:
                    self.mail_issue_kind = "auth"
                    if not self.mail_alerted:
                        self.mail_alerted = True
                        alert_msg = t("tray.mail.auth_alert", code=code, cmd=cli_cmd())
                elif self.mail_fail_count >= 2:
                    self.mail_issue_kind = "fail"
                    if not self.mail_alerted:
                        self.mail_alerted = True
                        alert_msg = t("tray.mail.fail_alert")
            self._paint()
        if alert_msg:
            self.alert(alert_msg)

    def open(self, relative):
        try:
            path = safe_path(self.root / relative, directory=not relative)
            if relative:
                editor = Path(os.environ["SystemRoot"]) / "System32/notepad.exe"
                subprocess.Popen([str(editor), str(path)], shell=False)
            else:
                os.startfile(str(path))
        except Exception:
            logging.warning("open_path_failed")
            self.alert(t("tray.alert.open_failed"))

    def exit(self):
        self.requested_exit = True
        self.stop()

    def stop(self):
        with self.guard:
            self.stopping = True
            if self.dialog_process:
                try:
                    self.dialog_process.terminate()
                except OSError:
                    logging.warning("dialog_terminate_failed")
            if self.reporter is not None:
                self.reporter.stop.set()
                self.reporter.wake.set()
            self.interrupt.set()
            self._paint()

    def _issue(self, key):
        with self.guard:
            if self.poll_issue_key != key:
                logging.info("poll_status=%s", key or "ok")
            self.poll_issue_key = key
            self._paint()

    def request(self, action):
        with self.guard:
            if not self.stopping and action not in self.actions:
                self.actions.append(action)
                self.interrupt.set()

    def alert(self, message):
        try:
            if self.icon and hasattr(self.icon, "notify"):
                self.icon.notify(message, NAME)
        except Exception:
            logging.warning("tray_notify_failed")

    def dialog(self, title, body, approve=None, close_label=None):
        # The private preview travels only through an anonymous pipe. Tcl runs on
        # the child main thread; a native abort cannot tear down our SQLite worker.
        args = ([sys.executable, "--internal-dialog"] if getattr(sys, "frozen", False)
                else [sys.executable, "-I", "-B", str(self.root / "ui_dialog.py")])
        cancel_label = t("dialog.defer") if (approve or close_label) else t("dialog.ok")
        payload = [title, body, approve, close_label, cancel_label]
        try:
            with self.guard:
                if self.stopping:
                    return "defer" if close_label is not None else False
                child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, shell=False,
                                         creationflags=subprocess.CREATE_NO_WINDOW)
                self.dialog_process = child
            with child:
                output, _ = child.communicate(json.dumps(payload).encode("ascii"))
            if child.returncode and not self.stopping:
                logging.error("dialog_abnormal_exit code=%d", child.returncode)
                self.alert(t("tray.alert.dialog_error"))
            if close_label is not None:
                if not self.stopping and child.returncode == 0:
                    if approve and output == b"APPROVED":
                        return "approve"
                    if output == b"CLOSED":
                        return "close"
                return "defer"
            return bool(approve and not self.stopping and child.returncode == 0
                        and output == b"APPROVED")
        except Exception:
            logging.error("dialog_launch_failed")
            self.alert(t("tray.alert.tk_error"))
            return "defer" if close_label is not None else False
        finally:
            with self.guard:
                self.dialog_process = None

    def reviews(self, db):
        jobs = db.execute("SELECT id,reason FROM jobs WHERE state='review' ORDER BY rowid").fetchall()
        rejected = db.execute(
            "SELECT name,task_id,reason,at FROM rejected ORDER BY id DESC LIMIT 10").fetchall()
        if not jobs and not rejected:
            self.dialog(t("tray.menu.reviews"), t("tray.dialog.no_exceptions"))
            return
        for tid, reason in jobs:
            if self.stopping:
                return
            if not re.fullmatch(bridge.ID, tid):
                continue
            text = t("tray.dialog.review_body", summary=review_summary(reason))
            if self.dialog(t("tray.dialog.review_title", tid=tid), text, t("dialog.close_task")):
                bridge.close_job(self.root, db, tid, states=("review",))
                logging.info("%s closed_manually", tid)
        if rejected and not self.stopping:
            lines = []
            for row in rejected:
                name = row["name"] or ""
                if not re.fullmatch(f"{bridge.ID}" + r"\.txt(?:\.txt)?", name):
                    continue
                when = time.strftime("%m-%d %H:%M", time.localtime(row["at"])) if row["at"] else "-"
                lines.append(f"- [{when}] {name}: {review_summary(row['reason'])}")
            if lines:
                self.dialog(t("tray.dialog.rejected_title"),
                            t("tray.dialog.rejected_body", lines="\n".join(lines)))

    def show_status(self, app, db):
        if not app:
            self.dialog(t("tray.dialog.status_title"), t("tray.dialog.status_not_loaded"))
            return
        counts = {s: 0 for s in ("pending", "waiting", "ready", "review")}
        for state, total in db.execute(
            "SELECT state, COUNT(*) FROM jobs WHERE state IN ('pending','waiting','ready','review') GROUP BY state"
        ).fetchall():
            counts[state] = total
        _, summary_state = self.status()
        agents_str = ", ".join(app.cfg["agents"].keys())
        projects_str = ", ".join(app.cfg["projects"].keys())
        quota_supported = bool(quota.supported_agents(app.cfg))
        quota_str = (
            t("tray.status_val.enabled_interval",
              minutes=app.cfg.get("quota_report_interval_minutes", 15))
            if app.cfg.get("quota_report_enabled") and quota_supported
            else (t("tray.status_val.unsupported") if not quota_supported
                  else t("tray.status_val.disabled"))
        )
        mail_str = (
            t("tray.status_val.mail_enabled", mode=app.cfg.get("notify_email_mode", "gmail_api"))
            if app.cfg.get("notify_email_enabled")
            else t("tray.status_val.disabled")
        )
        body = t(
            "tray.dialog.status_body",
            state=summary_state,
            language=t("meta.name"),
            auto_dispatch=t("common.on") if app.cfg["auto_dispatch"] else t("common.off"),
            auto_upload=t("common.on") if app.cfg["auto_upload"] else t("common.off"),
            agents=agents_str,
            projects=projects_str,
            pending=counts["pending"],
            waiting=counts["waiting"],
            ready=counts["ready"],
            review=counts["review"],
            quota=quota_str,
            mail=mail_str,
        )
        self.dialog(t("tray.dialog.status_title"), body)

    def show_sample(self, app):
        if not app:
            self.dialog(t("tray.dialog.sample_title"), t("tray.dialog.sample_no_config"))
            return
        target = next(iter(app.cfg["projects"].keys()), "demo")
        agent = next(iter(app.cfg["agents"].keys()), "codex")
        body = t("tray.dialog.sample_body", target=target, agent=agent)
        self.dialog(t("tray.dialog.sample_title"), body)

    def action(self, action, app, db):
        if action == "status":
            self.show_status(app, db)
        elif action == "sample":
            self.show_sample(app)
        elif action == "doctor":
            if self.dialog(t("tray.menu.doctor"), t("tray.dialog.doctor_body"), t("dialog.run_doctor")):
                lines = []
                setup_tools.doctor(self.root, lines.append)
                self.dialog(t("tray.dialog.doctor_result"), "\n".join(lines))
        elif action == "reviews":
            self.reviews(db)
        elif action == "reload":
            safe_path(self.root / "config.yaml")
            candidate = bridge.Bridge(self.root, db, bridge.config(self.root))
            with self.guard:
                self.mail_fail_count = 0
                self.mail_issue_kind = ""
                self.mail_alerted = False
                if self.icon is not None and hasattr(self.icon, "update_menu"):
                    try:
                        self.icon.update_menu()
                    except Exception:
                        pass
            logging.info("config_reloaded")
            return candidate
        elif action == "audit":
            if not app:
                self.dialog(t("tray.menu.audit"), t("tray.dialog.audit_fix_config"))
            elif not app.audit(lambda title, body: self.dialog(
                    title, body, t("dialog.approve"), t("dialog.close_discard"))):
                self.dialog(t("tray.menu.audit"), t("tray.dialog.audit_empty"))
        return None

    def task_status(self, app):
        states = {r[0] for r in app.db.execute(
            "SELECT DISTINCT state FROM jobs WHERE state IN ('review','pending','ready')")}
        has_pending = bool(
            ("pending" in states and not app.cfg["auto_dispatch"])
            or ("ready" in states and not app.cfg["auto_upload"])
            or app.db.execute("SELECT 1 FROM jobs WHERE (held=1 OR soft_warn=1) AND "
                              "state IN ('pending','ready') LIMIT 1").fetchone()
        )
        waiting = app.db.execute(
            "SELECT id, waiting_since, wait_count FROM jobs WHERE state='waiting' ORDER BY rowid"
        ).fetchall()
        if waiting:
            first = waiting[0]
            since = first["waiting_since"] or time.time()
            waiting_info = (len(waiting), first["id"], time.time() - since, first["wait_count"] or 0)
        else:
            waiting_info = None
        with self.guard:
            self.pending_audit = has_pending
            self.waiting_info = waiting_info
        self._issue("tray.status.review_needed" if "review" in states else "")

    def _poll(self, app, db):
        interval = delay = app.cfg["poll_seconds"] if app else 60
        with self.guard:
            if self.stopping:
                return
            self.failed = app is None
            self.reporter = app.reporter if app else None
            if app:
                app.on_mail_result = self.mail_result
                self.reporter.manual = True
                self.reporter.on_result = self.quota_result
                if self.refreshing:
                    self.reporter.wake.set()
            self._paint()
        next_poll = 0
        with app.reporter if app else nullcontext():
            while True:
                with self.guard:
                    if self.stopping:
                        return
                    self.interrupt.clear()
                    action = self.actions.popleft() if self.actions else None
                    paused = self.paused
                if action:
                    try:
                        candidate = self.action(action, app, db)
                        if candidate:
                            self._issue("")
                            self.alert(t("tray.alert.reloaded"))
                            return candidate
                        if app:
                            self.task_status(app)
                    except Exception as exc:
                        logging.warning("tray_action=%s category=%s", action, bridge.failure_code(exc))
                        self.dialog(t("tray.dialog.action_failed_title"),
                                    t("tray.dialog.action_failed_body", reason=bridge.failure(exc)))
                    continue
                if paused or not app:
                    self.interrupt.wait()
                    next_poll = 0
                    continue
                remaining = next_poll - time.monotonic()
                if remaining > 0:
                    self.interrupt.wait(remaining)
                    continue
                try:
                    app.tick()
                    self.task_status(app)
                    delay = interval
                except Exception as exc:
                    logging.error("tray_poll_failed category=%s", bridge.failure_code(exc))
                    self._issue("tray.status.poll_error")
                    delay = min(delay * 2, 600)
                next_poll = time.monotonic() + delay

    def _run(self):
        try:
            # SQLite is created, used and closed on this worker thread only.
            with closing(bridge.database(self.root)) as db:
                try:
                    app = bridge.Bridge(self.root, db, bridge.config(self.root))
                except Exception as exc:
                    logging.error("tray_startup_failed category=%s", bridge.failure_code(exc))
                    app = None
                while not self.stopping:
                    app = self._poll(app, db)
        except Exception as exc:
            logging.error("tray_worker_error %s", exc.code if isinstance(exc, Block) else type(exc).__name__)
            with self.guard:
                self.failed = True
                self._paint()
            # Keep the menu available for diagnostics until the user exits.
            while not self.stopping:
                self.interrupt.wait()
                self.interrupt.clear()
        finally:
            if self.icon is not None:
                self.icon.stop()

    def ready(self, icon):
        try:
            icon.visible = True
            self.worker.start()
        except Exception:
            logging.error("tray_ready_failed")
            icon.stop()

    def run(self):
        import pystray
        self.icon = pystray.Icon("orca_drive_bridge", self.images["running"],
                                 NAME + " · " + t("tray.status.starting"), menu(pystray, self))
        try:
            self.icon.run(setup=self.ready)
        finally:
            with self.guard:
                self.icon = None
            self.stop()
            if self.worker.ident is not None:
                self.worker.join()


def main(root=bridge.ROOT):
    try:
        i18n.set_language(i18n.detect_language(root))
        (root / "logs").mkdir(exist_ok=True)
        log = safe_path(root / "logs/bridge.log", missing=True)
        logging.basicConfig(filename=log, encoding="utf-8", level=logging.INFO,
                            format="%(asctime)s %(message)s")
        install_hooks()
        with bridge.locked(root):
            if maybe_launch_wizard(root):
                return 0
            inherit_proxy(root)
            logging.info("tray_started")
            while True:
                ui = Tray(root)
                try:
                    ui.run()
                    if ui.requested_exit:
                        break
                    logging.error("tray_loop_ended_unexpectedly")
                except Exception:
                    logging.error("tray_ui_error_recovering")
                time.sleep(2)
            logging.info("tray_stopped")
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Block) else type(exc).__name__
        logging.error("tray_failed_to_start %s", exc.code if isinstance(exc, Block) else reason)
        ctypes.windll.user32.MessageBoxW(
            None, t("tray.startup_error_hint", reason=reason), NAME, 0x30)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
