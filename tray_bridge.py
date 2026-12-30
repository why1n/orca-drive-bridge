"""Windows tray entry point. The existing bridge remains the only task processor."""
import ctypes
import sys
import json
import logging
import os
import subprocess
import threading
import time
import re
from collections import deque
from contextlib import closing, nullcontext
from pathlib import Path

import bridge
from local_settings import cli_cmd, inherit_proxy
from policy import Block, safe_path, small

NAME = "Orca Drive Bridge"
COLORS = {"running": "#09835D", "pending": "#2563EB", "paused": "#BD7500", "error": "#C93842"}
AUTH_MAIL_CODES = {"TOKEN_HTTP_400", "TOKEN_HTTP_401", "AUTH_REQUIRED", "REFRESH_FAILED", "AUTH_FAILED"}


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
        logging.warning("自定义图标不可用，使用内置托盘图标")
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
        logging.error("未捕获异常 来源=%s 分类=%s 行号=%d", origin,
                      bridge.failure(error) if not isinstance(error, Block) else "POLICY",
                      tb.tb_lineno if tb else 0)

    sys.excepthook = lambda kind, error, tb: report("主线程", error, tb)
    threading.excepthook = lambda args: report("后台线程", args.exc_value, args.exc_traceback)


def guarded(callback):
    def invoke():
        try:
            callback()
        except Exception:
            logging.warning("托盘菜单操作失败，继续运行")
    return invoke


def menu(ui, tray):
    def item(label, action):
        return ui.MenuItem(label, guarded(action))
    return ui.Menu(
        item("立即更新并上传额度快照", tray.refresh),
        item(lambda _: "恢复轮询" if tray.paused else "暂停轮询", tray.toggle),
        ui.Menu.SEPARATOR,
        item("审核待确认任务", lambda: tray.request("audit")),
        item("查看异常任务", lambda: tray.request("reviews")),
        item("重新加载配置", lambda: tray.request("reload")),
        item("运行环境体检", lambda: tray.request("doctor")),
        ui.Menu.SEPARATOR,
        item("打开运行日志", lambda: tray.open("logs/bridge.log")),
        item("打开配置文件", lambda: tray.open("config.yaml")),
        item("打开项目目录", lambda: tray.open("")),
        ui.Menu.SEPARATOR,
        item("退出", tray.exit),
    )


def review_summary(reason):
    # Old databases may contain raw messages. Never display stored text directly.
    if reason in ("CLI_FAILED", "TIMEOUT", "LOCAL_IO", "INVALID_DATA", "INTERNAL_ERROR"):
        return {"CLI_FAILED": "工具调用失败", "TIMEOUT": "调用超时", "LOCAL_IO": "本地读写失败",
                "INVALID_DATA": "返回数据无效", "INTERNAL_ERROR": "内部处理异常"}[reason]
    for keyword, summary in (("会话", "会话校验失败"), ("请求", "请求校验失败"),
                             ("发送意图", "无法确认是否已发送，请勿重复派发"),
                             ("回读", "云盘回读未确认"), ("同名冲突", "云盘存在同名冲突文件"),
                             ("来源冲突", "任务号或来源冲突，请新建任务"),
                             ("冲突", "文件或任务冲突"),
                             ("上传", "上传状态需核实"), ("路由", "云盘路由已变化"),
                             ("任务变化", "任务在派发前发生变化"), ("路径", "路径或网址未通过校验"),
                             ("网址", "网址格式无效或为内网地址"),
                             ("保护", "涉及受保护目录"), ("密钥", "疑似敏感信息"),
                             ("邮箱", "疑似邮箱"), ("源码", "摘要可能包含代码或日志"),
                             ("回复", "回复归属或格式异常"), ("受限指令", "包含受限指令或命令"),
                             ("END", "缺少唯一 END 结束行"), ("任务头", "任务头缺失或格式异常"),
                             ("字段", "任务字段无效或重复"), ("未授权", "项目、代理或工作树未授权"),
                             ("超限", "文件或内容超过大小上限"), ("控制字符", "包含非法控制字符"),
                             ("文件名", "文件名与任务号不符"), ("交接开关", "交接开关须为布尔值")):
        if keyword in (reason or ""):
            return summary
    return "需核实任务状态，详情请查本地脱敏日志。"


def format_wait(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}秒"
    minutes, _ = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}分钟"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}小时{minutes}分" if minutes else f"{hours}小时"


def maybe_launch_wizard(root):
    cfg_path = safe_path(root / "config.yaml", missing=True)
    if cfg_path.exists():
        return False
    choice = ctypes.windll.user32.MessageBoxW(
        None,
        "尚未检测到配置文件 config.yaml。\n是否立即打开配置向导完成首次设置？",
        NAME,
        0x24,
    )
    if choice == 6:
        if getattr(sys, "frozen", False):
            cli = root / "OrcaDriveBridge-cli.exe"
            cmd = [str(cli), "--init"] if cli.is_file() else [sys.executable, "--init"]
        else:
            exe = Path(sys.executable)
            py = exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe
            cmd = [str(py if py.is_file() else exe), "-X", "utf8", str(root / "bridge.py"), "--init"]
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
        self.poll_issue = ""
        self.pending_audit = False
        self.waiting_text = ""
        self.quota_issue = False
        self.mail_issue = ""
        self.mail_fail_count = 0
        self.mail_alerted = False
        self.refreshing = False
        self.reporter = None
        self.worker = threading.Thread(target=self._run, name="bridge-poll")

    def status(self):
        if self.stopping:
            return "paused", "正在退出，等待当前操作结束"
        if self.failed:
            return "error", "后台异常，请重新加载配置或重启"
        parts = ["已暂停轮询" if self.paused else "运行中"]
        if self.poll_issue:
            parts.append(self.poll_issue)
        if self.mail_issue:
            parts.append(self.mail_issue)
        if self.quota_issue:
            parts.append("额度刷新失败")
        if self.pending_audit:
            parts.append("待审核")
        if self.waiting_text:
            parts.append(self.waiting_text)
        if self.refreshing:
            parts.append("正在刷新额度")
        if self.poll_issue or self.quota_issue or self.mail_issue:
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
                logging.warning("托盘状态显示失败")

    def toggle(self):
        with self.guard:
            if self.stopping or self.failed:
                return
            self.paused = not self.paused
            self.interrupt.set()
            logging.info("暂停轮询" if self.paused else "恢复轮询")
            self._paint()

    def refresh(self):
        with self.guard:
            if self.stopping or self.failed or self.refreshing:
                return
            self.refreshing = True
            if self.reporter is not None:
                self.reporter.wake.set()
            self._paint()

    def quota_result(self, ok):
        with self.guard:
            self.refreshing = False
            self.quota_issue = not ok
            self._paint()

    def mail_result(self, ok, code=""):
        alert_msg = ""
        with self.guard:
            if ok:
                self.mail_fail_count = 0
                self.mail_issue = ""
                self.mail_alerted = False
            else:
                self.mail_fail_count += 1
                if code in AUTH_MAIL_CODES:
                    self.mail_issue = "Gmail授权失效，请重新授权"
                    if not self.mail_alerted:
                        self.mail_alerted = True
                        alert_msg = (f"邮件授权已失效（{code}，外部测试模式刷新令牌 7 天必过期），"
                                     f"请运行 {cli_cmd()} --auth-gmail 重新授权。")
                elif self.mail_fail_count >= 2:
                    self.mail_issue = f"邮件连续失败({self.mail_fail_count}次)"
                    if not self.mail_alerted:
                        self.mail_alerted = True
                        alert_msg = "邮件通知连续发送失败，请检查代理、配置或重新授权 Gmail。"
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
            logging.warning("打开文件或目录失败")
            self.alert("打开失败，请检查文件及其访问权限")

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
                    logging.warning("审核窗口已关闭或无法终止")
            if self.reporter is not None:
                self.reporter.stop.set()
                self.reporter.wake.set()
            self.interrupt.set()
            self._paint()

    def _issue(self, text):
        with self.guard:
            if self.poll_issue != text:
                logging.info("轮询状态 %s", text or "正常")
            self.poll_issue = text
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
            logging.warning("托盘通知失败，继续轮询")

    def dialog(self, title, body, approve=None, close_label=None):
        # The private preview travels only through an anonymous pipe. Tcl runs on
        # the child main thread; a native abort cannot tear down our SQLite worker.
        args = ([sys.executable, "--internal-dialog"] if getattr(sys, "frozen", False)
                else [sys.executable, "-I", "-B", str(self.root / "ui_dialog.py")])
        payload = [title, body, approve] if close_label is None else [title, body, approve, close_label]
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
                logging.error("审核窗口异常退出 退出码=%d，操作暂缓", child.returncode)
                self.alert("审核窗口异常，已暂缓。请重试或使用命令行。")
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
            logging.error("审核窗口启动或通信失败，操作暂缓")
            self.alert("请检查 tkinter，或使用命令行审核。")
            return "defer" if close_label is not None else False
        finally:
            with self.guard:
                self.dialog_process = None

    def reviews(self, db):
        jobs = db.execute("SELECT id,reason FROM jobs WHERE state='review' ORDER BY rowid").fetchall()
        rejected = db.execute(
            "SELECT name,task_id,reason,at FROM rejected ORDER BY id DESC LIMIT 10").fetchall()
        if not jobs and not rejected:
            self.dialog("查看异常任务", "没有待核实任务，也没有最近被拒收记录。")
            return
        for tid, reason in jobs:
            if self.stopping:
                return
            if not re.fullmatch(bridge.ID, tid):
                continue
            text = (review_summary(reason) + "\n\n请先核实 Orca 会话和云盘结果。"
                    "关闭只更新本地记录，不会取消执行、重发或补传。")
            if self.dialog(tid + " · 需核实", text, "关闭该任务"):
                bridge.close_job(self.root, db, tid, states=("review",))
                logging.info("%s 已人工关闭", tid)
        if rejected and not self.stopping:
            lines = []
            for row in rejected:
                name = row["name"] or ""
                if not re.fullmatch(f"{bridge.ID}" + r"\.txt(?:\.txt)?", name):
                    continue
                when = time.strftime("%m-%d %H:%M", time.localtime(row["at"])) if row["at"] else "-"
                lines.append(f"- [{when}] {name}：{review_summary(row['reason'])}")
            if lines:
                self.dialog("最近被拒收的任务文件",
                            "以下收件文件未通过校验被拒收（显示最近记录）：\n\n" + "\n".join(lines))

    def action(self, action, app, db):
        if action == "doctor":
            import setup_tools
            if self.dialog("运行环境体检", "将在配置中的 outbox 写入并保留一个测试文件，"
                           "并检查网络、Git 和 Orca。不会派发任务。", "运行体检"):
                lines = []
                setup_tools.doctor(self.root, lines.append)
                self.dialog("体检结果", "\n".join(lines))
        elif action == "reviews":
            self.reviews(db)
        elif action == "reload":
            safe_path(self.root / "config.yaml")
            candidate = bridge.Bridge(self.root, db, bridge.config(self.root))
            with self.guard:
                self.mail_fail_count = 0
                self.mail_issue = ""
                self.mail_alerted = False
            logging.info("配置已重新加载")
            return candidate
        elif action == "audit":
            if not app:
                self.dialog("审核待确认任务", "请先修复配置并重新加载。")
            elif not app.audit(lambda title, body: self.dialog(title, body, "批准", "作废关闭")):
                self.dialog("审核待确认任务", "没有待确认任务。")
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
            elapsed = format_wait(time.time() - since)
            waits = first["wait_count"] or 0
            if len(waiting) == 1:
                suffix = f",已等{waits}轮" if waits else ""
                waiting_text = f"等待 {first['id']} ({elapsed}{suffix})"
            else:
                waiting_text = f"等待 {len(waiting)}单 ({elapsed})"
        else:
            waiting_text = ""
        with self.guard:
            self.pending_audit = has_pending
            self.waiting_text = waiting_text
        self._issue("需人工核实" if "review" in states else "")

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
                            self.alert("已重新加载配置")
                            return candidate
                        if app:
                            self.task_status(app)
                    except Exception as exc:
                        logging.warning("托盘操作=%s 分类=%s", action, bridge.failure(exc))
                        self.dialog("操作未完成", bridge.failure(exc) + "。请检查配置和运行日志。")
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
                    logging.error("托盘轮询失败 %s", bridge.failure(exc))
                    self._issue("轮询异常，将重试")
                    delay = min(delay * 2, 600)
                next_poll = time.monotonic() + delay

    def _run(self):
        try:
            # SQLite is created, used and closed on this worker thread only.
            with closing(bridge.database(self.root)) as db:
                try:
                    app = bridge.Bridge(self.root, db, bridge.config(self.root))
                except Exception as exc:
                    logging.error("托盘启动失败 分类=%s", bridge.failure(exc))
                    app = None
                while not self.stopping:
                    app = self._poll(app, db)
        except Exception as exc:
            logging.error("托盘后台异常 %s", str(exc) if isinstance(exc, Block) else type(exc).__name__)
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
            logging.error("显示托盘图标或启动后台线程失败")
            icon.stop()

    def run(self):
        import pystray
        self.icon = pystray.Icon("orca_drive_bridge", self.images["running"],
                                 NAME + " · 正在启动", menu(pystray, self))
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
        (root / "logs").mkdir(exist_ok=True)
        log = safe_path(root / "logs/bridge.log", missing=True)
        logging.basicConfig(filename=log, encoding="utf-8", level=logging.INFO,
                            format="%(asctime)s %(message)s")
        install_hooks()
        with bridge.locked(root):
            if maybe_launch_wizard(root):
                return 0
            inherit_proxy(root)
            logging.info("托盘版启动")
            while True:
                ui = Tray(root)
                try:
                    ui.run()
                    if ui.requested_exit:
                        break
                    logging.error("托盘消息循环意外结束，正在恢复")
                except Exception:
                    logging.error("托盘 UI 异常，正在恢复")
                time.sleep(2)
            logging.info("托盘版已停止")
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Block) else type(exc).__name__
        logging.error("托盘版未能启动 %s", reason)
        ctypes.windll.user32.MessageBoxW(
            None, reason + "\n请查看 logs\\bridge.log。", NAME, 0x30)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
