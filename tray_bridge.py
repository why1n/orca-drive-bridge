"""Windows tray entry point. The existing bridge remains the only task processor."""
import ctypes
import logging
import os
import subprocess
import threading
from contextlib import closing
from pathlib import Path

import bridge
from local_settings import inherit_proxy
from policy import Block, safe_path, small

NAME = "Orca Drive Bridge"
COLORS = {"running": "#09835D", "paused": "#BD7500", "error": "#C93842"}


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
    elif state == "error":
        draw.rounded_rectangle((84, 40, 108, 110), 9, fill="white")
        draw.ellipse((83, 123, 109, 149), fill="white")
    else:
        draw.arc((37, 65, 155, 188), 180, 360, fill="white", width=15)
        draw.line((29, 115, 163, 115), "white", 14)
        for x in (45, 147):
            draw.line((x, 63, x, 139), "white", 14)
    return img.resize((64, 64), Image.Resampling.LANCZOS)


def menu(ui, tray):
    item = ui.MenuItem
    return ui.Menu(
        item("立即刷新额度", tray.refresh),
        item(lambda _: "恢复轮询" if tray.paused else "暂停轮询", tray.toggle),
        ui.Menu.SEPARATOR,
        item("打开运行日志", lambda: tray.open("logs/bridge.log")),
        item("打开配置文件", lambda: tray.open("config.yaml")),
        item("打开项目目录", lambda: tray.open("")),
        ui.Menu.SEPARATOR,
        item("退出", tray.exit),
    )


class Tray:
    def __init__(self, root):
        self.root = root
        self.icon = None
        self.images = {key: draw_icon(key) for key in COLORS}
        self.guard = threading.RLock()
        self.interrupt = threading.Event()
        self.stopping = False
        self.paused = False
        self.failed = False
        self.poll_issue = ""
        self.quota_issue = False
        self.refreshing = False
        self.reporter = None
        self.worker = threading.Thread(target=self._run, name="bridge-poll")

    def status(self):
        if self.stopping:
            return "paused", "正在退出，等待当前操作结束"
        if self.failed:
            return "error", "后台异常，请查日志并重启"
        parts = ["已暂停轮询" if self.paused else "运行中"]
        if self.poll_issue:
            parts.append(self.poll_issue)
        if self.quota_issue:
            parts.append("额度刷新失败")
        if self.refreshing:
            parts.append("正在刷新额度")
        color = "error" if self.poll_issue or self.quota_issue else (
            "paused" if self.paused else "running")
        return color, " · ".join(parts)

    def _paint(self):
        color, text = self.status()
        if self.icon is not None:
            try:
                if self.icon.icon is not self.images[color]:
                    self.icon.icon = self.images[color]
                self.icon.title = NAME + " · " + text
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
            if self.icon:
                self.icon.notify("打开失败，请检查文件及其访问权限", NAME)

    def exit(self):
        with self.guard:
            self.stopping = True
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

    def _poll(self, app):
        interval = delay = app.cfg["poll_seconds"]
        with self.guard:
            if self.stopping:
                return
            self.reporter = app.reporter
            self.reporter.manual = True
            self.reporter.on_result = self.quota_result
            if self.refreshing:
                self.reporter.wake.set()
        with app.reporter:
            while True:
                with self.guard:
                    if self.stopping:
                        return
                    self.interrupt.clear()
                    paused = self.paused
                if paused:
                    self.interrupt.wait()
                    continue
                try:
                    app.tick()
                    states = {r[0] for r in app.db.execute(
                        "SELECT DISTINCT state FROM jobs WHERE state IN ('review','pending','ready')")}
                    if "review" in states:
                        self._issue("需人工核实")
                    elif ("pending" in states and not app.cfg["auto_dispatch"]
                          or "ready" in states and not app.cfg["auto_upload"]):
                        self._issue("需命令行确认")
                    else:
                        self._issue("")
                    delay = interval
                except Exception as exc:
                    logging.error("托盘轮询失败 %s", type(exc).__name__)
                    self._issue("轮询异常，将重试")
                    delay = min(delay * 2, 600)
                self.interrupt.wait(delay)

    def _run(self):
        try:
            # SQLite is created, used and closed on this worker thread only.
            with closing(bridge.database(self.root)) as db:
                app = bridge.Bridge(self.root, db, bridge.config(self.root))
                self._poll(app)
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
            self.exit()
            if self.worker.ident is not None:
                self.worker.join()


def main(root=bridge.ROOT):
    try:
        (root / "logs").mkdir(exist_ok=True)
        log = safe_path(root / "logs/bridge.log", missing=True)
        logging.basicConfig(filename=log, encoding="utf-8", level=logging.INFO,
                            format="%(asctime)s %(message)s")
        with bridge.locked(root):
            inherit_proxy(root)
            logging.info("托盘版启动")
            Tray(root).run()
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
