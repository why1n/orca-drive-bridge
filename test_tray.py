"""Offline tray tests: real event/thread logic, no desktop, accounts or Drive."""
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import adapters
import bridge
import quota
import tray_bridge as tray
from policy import Block


class Icon:
    def __init__(self):
        self.icon = None
        self.title = ""
        self.stopped = threading.Event()

    def stop(self):
        self.stopped.set()


def test_proxy_only_reads_literal_assignments(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "old")
    monkeypatch.setenv("HTTPS_PROXY", "old")
    monkeypatch.delenv("OTHER", raising=False)
    (tmp_path / "local_env.bat").write_text(
        '@echo off\nsetlocal\nset http_proxy=proxy-one.invalid\n'
        'SET "HTTPS_PROXY=proxy-two.invalid"\nset OTHER=value\n'
        'rem set HTTP_PROXY=ignored\npython bridge.py\n', encoding="utf8")
    tray.inherit_proxy(tmp_path)
    assert tray.os.environ["HTTP_PROXY"] == "proxy-one.invalid"
    assert tray.os.environ["HTTPS_PROXY"] == "proxy-two.invalid"
    assert "OTHER" not in tray.os.environ


def test_consoleless_confirm_defers(monkeypatch):
    monkeypatch.setattr(bridge.sys, "stdin", None)
    assert not bridge.confirm("label", "content")


def test_background_commands_are_hidden(monkeypatch):
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=b"ok"))
    monkeypatch.setattr(subprocess, "run", run)
    assert adapters.run(["tool.exe", "list"]) == b"ok"
    assert run.call_args.kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert run.call_args.kwargs["shell"] is False


def test_menu_and_colors(tmp_path):
    import pystray
    app = tray.Tray(tmp_path)
    app.icon = Icon()
    menu = tray.menu(pystray, app)
    labels = [m.text for m in menu.items if m is not pystray.Menu.SEPARATOR]
    assert labels == ["立即刷新额度", "暂停轮询", "审核待确认任务", "查看异常任务",
                      "重新加载配置", "运行环境体检", "打开运行日志", "打开配置文件", "打开项目目录", "退出"]
    assert len({image.tobytes() for image in app.images.values()}) == 3
    assert app.status()[0] == "running"
    app.toggle()
    assert menu.items[1].text == "恢复轮询"
    assert app.icon.icon is app.images["paused"] and "暂停" in app.icon.title
    app.quota_result(False)
    assert app.icon.icon is app.images["error"] and "额度刷新失败" in app.icon.title
    app.quota_result(True)
    assert app.status()[0] == "paused"
    app.toggle()
    assert app.status()[0] == "running"


def test_shortcut_artwork_and_status_badges(tmp_path, monkeypatch):
    from PIL import Image, ImageColor
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    (tmp_path / "assets").mkdir()
    image = Image.new("RGBA", (256, 256), "#384582")
    image.putpixel((0, 0), (0, 0, 0, 0))
    for x in range(20):
        for y in range(20):
            image.putpixel((x, y), (0, 0, 0, 0))
    image.save(tmp_path / "assets/bridge.ico", sizes=[(n, n) for n in (16, 32, 48, 64, 128, 256)])
    with Image.open(bridge.ROOT / "assets/bridge.ico") as artwork:
        assert artwork.ico.sizes() == {(n, n) for n in (16, 32, 48, 64, 128, 256)}
        for size in artwork.ico.sizes():
            frame = artwork.ico.getimage(size)
            assert frame.mode == "RGBA" and frame.getpixel((0, 0))[3] < 20
        base = artwork.ico.getimage((256, 256)).resize((64, 64), Image.Resampling.LANCZOS)
    for state, color in tray.COLORS.items():
        icon = tray.draw_icon(state)
        assert icon.crop((0, 0, 64, 32)).tobytes() == base.crop((0, 0, 64, 32)).tobytes()
        assert icon.getpixel((50, 50)) == ImageColor.getrgb(color) + (255,)


@pytest.mark.parametrize("broken", [False, True])
def test_tray_falls_back_without_valid_artwork(tmp_path, monkeypatch, broken):
    monkeypatch.setattr(bridge, "ROOT", tmp_path)
    if broken:
        (tmp_path / "assets").mkdir()
        (tmp_path / "assets/bridge.ico").write_bytes(b"not an icon")
    for state in tray.COLORS:
        assert tray.draw_icon(state).tobytes() == tray._fallback_icon(state).tobytes()


def test_editor_and_directory(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/bridge.log").touch()
    (tmp_path / "config.yaml").touch()
    editor, explorer = Mock(), Mock()
    monkeypatch.setattr(tray.subprocess, "Popen", editor)
    monkeypatch.setattr(tray.os, "startfile", explorer)
    app = tray.Tray(tmp_path)
    app.open("logs/bridge.log")
    app.open("config.yaml")
    app.open("")
    assert [c.args[0][-1] for c in editor.call_args_list] == [
        str(tmp_path / "logs/bridge.log"), str(tmp_path / "config.yaml")]
    assert all(c.kwargs["shell"] is False for c in editor.call_args_list)
    explorer.assert_called_once_with(str(tmp_path))


def test_duplicate_launch_never_runs_ui(tmp_path, monkeypatch):
    alert, ui = Mock(), Mock()
    monkeypatch.setattr(tray.ctypes.windll.user32, "MessageBoxW", alert)
    monkeypatch.setattr(tray.Tray, "run", ui)
    with bridge.locked(tmp_path):
        assert tray.main(tmp_path) == 1
    ui.assert_not_called()
    assert "已有实例" in alert.call_args.args[1]


@pytest.fixture
def offline(tmp_path, monkeypatch):
    cfg = dict(auto_upload=True, auto_dispatch=True, poll_seconds=60,
               quota_report_enabled=False, remote="demo", inbox_id="unused", outbox_id="unused")
    monkeypatch.setattr(bridge, "config", lambda root: cfg)
    monkeypatch.setattr(bridge, "Drive", lambda cfg: object())
    monkeypatch.setattr(quota, "report", lambda *a: pytest.fail("unexpected quota call"))
    with bridge.locked(tmp_path):
        app = tray.Tray(tmp_path)
        app.icon = Icon()
        try:
            yield app, cfg
        finally:
            app.exit()
            if app.worker.ident:
                app.worker.join(4)
                assert not app.worker.is_alive() and app.icon.stopped.is_set()
    with bridge.locked(tmp_path):
        pass


def test_pause_resume_and_async_quota_when_timer_disabled(offline, monkeypatch):
    app, _ = offline
    polled, started, release, finished = [threading.Event() for _ in range(4)]
    calls = []

    def report(*args):
        calls.append(threading.get_ident())
        started.set()
        release.wait(3)
        finished.set()
        return True

    monkeypatch.setattr(bridge.Bridge, "tick", lambda self: polled.set())
    monkeypatch.setattr(quota, "report", report)
    app.toggle()
    app.worker.start()
    try:
        app.refresh()
        assert started.wait(3) and not finished.is_set()
        assert not polled.is_set() and app.paused
        app.refresh()  # coalesce repeated menu clicks
        app.toggle()
        assert polled.wait(3) and len(calls) == 1
        assert calls[0] not in (app.worker.ident, threading.get_ident())
    finally:
        release.set()
    assert finished.wait(3)


@pytest.mark.parametrize("state,expected", [
    ("review", "需人工核实"), ("pending", "待审核"), ("ready", "待审核"),
    ("error", "轮询异常")])
def test_status_from_real_worker(offline, monkeypatch, state, expected, caplog):
    app, cfg = offline
    cfg.update(auto_dispatch=False, auto_upload=False)
    changed = threading.Event()

    def tick(bridge_app):
        if state == "error":
            raise RuntimeError("private-data")
        bridge_app.db.execute("INSERT INTO jobs(id,state) VALUES (?,?)", ("T-00000000", state))

    original = app._issue

    def issue(text):
        original(text)
        changed.set()

    monkeypatch.setattr(bridge.Bridge, "tick", tick)
    monkeypatch.setattr(app, "_issue", issue)
    app.worker.start()
    assert changed.wait(3)
    assert app.status()[0] == "error" and expected in app.icon.title
    assert "private-data" not in caplog.text


def test_exit_waits_for_inflight_operation_and_holds_lock(offline, monkeypatch):
    app, _ = offline
    started, release = threading.Event(), threading.Event()

    def tick(self):
        started.set()
        release.wait(3)

    monkeypatch.setattr(bridge.Bridge, "tick", tick)
    app.worker.start()
    try:
        assert started.wait(3)
        app.exit()
        assert "退出" in app.icon.title and not app.icon.stopped.is_set()
        with pytest.raises(Block):
            with bridge.locked(app.root):
                pytest.fail("lock released too early")
    finally:
        release.set()
    assert app.icon.stopped.wait(3)


def test_setup_failure_keeps_exit_available(offline, monkeypatch):
    app, _ = offline
    painted = threading.Event()
    original = app._paint

    def paint():
        original()
        painted.set()

    monkeypatch.setattr(app, "_paint", paint)
    monkeypatch.setattr(bridge, "config", Mock(side_effect=Block("配置异常")))
    app.worker.start()
    assert painted.wait(3)
    assert app.status()[0] == "error" and "重启" in app.icon.title
    app.refresh()
    assert not app.refreshing
    app.exit()
    assert app.icon.stopped.wait(3)


def test_review_window_keeps_old_errors_private_and_closes_one(offline, monkeypatch):
    app, cfg = offline
    db = bridge.database(app.root)
    seen = []
    try:
        db.executemany("INSERT INTO jobs(id,state,reason) VALUES(?, 'review', ?)",
                       [("T-00000001", "private-token 会话不匹配"), ("T-00000002", "private-data")])

        def decide(title, body, label):
            seen.append((title, body, label))
            return "00000001" in title

        monkeypatch.setattr(app, "dialog", decide)
        app.action("reviews", None, db)
        assert [r[0] for r in db.execute("SELECT state FROM jobs ORDER BY id")] == ["closed", "review"]
        assert "private" not in str(seen) and "会话" in str(seen)
        assert all(label == "关闭该任务" for _, _, label in seen)
    finally:
        db.close()


def test_queued_audit_runs_on_worker_while_paused(offline, monkeypatch):
    app, _ = offline
    done = threading.Event()
    shown = []

    def audit(self, ask):
        self.db.execute("SELECT 1")
        assert not ask("测试任务", "仅供预览")
        done.set()
        return 1

    monkeypatch.setattr(bridge.Bridge, "audit", audit)
    monkeypatch.setattr(app, "dialog", lambda *args: shown.append(args) or False)
    app.toggle()
    app.worker.start()
    app.request("audit")
    assert done.wait(4)
    assert shown == [("测试任务", "仅供预览", "批准")] and app.paused


def test_worker_reloads_and_keeps_good_config_on_error(offline, monkeypatch):
    app, cfg = offline
    (app.root / "config.yaml").touch()
    first, second, failed = threading.Event(), threading.Event(), threading.Event()
    seen = []

    def tick(job):
        seen.append(job.cfg["poll_seconds"])
        if seen[-1] == 15:
            second.set()
        else:
            first.set()

    monkeypatch.setattr(bridge.Bridge, "tick", tick)
    monkeypatch.setattr(app, "dialog", lambda *args: failed.set())
    app.worker.start()
    assert first.wait(3)
    old = app.reporter
    monkeypatch.setattr(bridge, "config", Mock(side_effect=ValueError("private")))
    app.request("reload")
    assert failed.wait(3) and old is app.reporter
    monkeypatch.setattr(bridge, "config", lambda root: dict(cfg, poll_seconds=15))
    app.request("reload")
    assert second.wait(4) and seen[-1] == 15
    assert app.reporter is not old and not old.thread.is_alive()


def test_tray_doctor_requires_explicit_click(offline, monkeypatch):
    import setup_tools
    app, _ = offline
    run = Mock()
    monkeypatch.setattr(setup_tools, "doctor", run)
    monkeypatch.setattr(app, "dialog", Mock(side_effect=[False, True, False]))
    app.action("doctor", None, None)
    run.assert_not_called()
    app.action("doctor", None, None)
    run.assert_called_once()


def test_hooks_redact_message_and_thread(offline, monkeypatch, caplog):
    import sys
    monkeypatch.setattr(sys, "excepthook", None)
    monkeypatch.setattr(threading, "excepthook", None)
    tray.install_hooks()
    secret = "secret-exception-details"
    error = RuntimeError(secret)
    sys.excepthook(RuntimeError, error, None)
    threading.excepthook(SimpleNamespace(exc_value=error, exc_traceback=None))
    assert "主线程" in caplog.text and "后台线程" in caplog.text and secret not in caplog.text


@pytest.mark.parametrize("code,output,approved", [(0, b"APPROVED", True), (0, b"", False),
                                                  (0x80000003, b"APPROVED", False)])
def test_isolated_dialog_requires_clean_approval(offline, monkeypatch, code, output, approved):
    from unittest.mock import MagicMock
    app, _ = offline
    proc = MagicMock(returncode=code)
    proc.communicate.return_value = (output, b"")
    start = Mock(return_value=proc)
    monkeypatch.setattr(subprocess, "Popen", start)
    assert app.dialog("demo", "private-preview", "批准") is approved
    assert "private-preview" not in str(start.call_args)
    assert b"private-preview" in proc.communicate.call_args.args[0]
    assert app.dialog_process is None and not app.stopping


def test_notification_and_menu_failure_are_contained(offline, caplog):
    app, _ = offline
    app.icon.notify = Mock(side_effect=RuntimeError("sensitive detail"))
    app.alert("test")
    tray.guarded(Mock(side_effect=RuntimeError("sensitive detail")))()
    assert not app.stopping and "sensitive detail" not in caplog.text
    assert "通知失败" in caplog.text and "菜单操作失败" in caplog.text
