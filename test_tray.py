"""Offline tray tests: real event/thread logic, no desktop, accounts or Drive."""
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import adapters
import bridge
import i18n
import quota
import tray_bridge as tray
from policy import Block


@pytest.fixture(autouse=True)
def _reset_language():
    i18n.set_language("en")
    yield
    i18n.set_language("en")


class Icon:
    def __init__(self):
        self.icon = None
        self.title = ""
        self.stopped = threading.Event()
        self.menu_updates = 0

    def stop(self):
        self.stopped.set()

    def update_menu(self):
        self.menu_updates += 1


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
    assert labels == [
        "View Status", "Review Pending Tasks", "View Exceptions & Rejections",
        "Pause Polling", "Create Sample Task Template", "Run Environment Check", "Reload Config",
        "Update & Upload Quota Snapshot", "Language: 简体中文",
        "Open Log File", "Open Config File", "Open App Folder", "Exit",
    ]
    # Quota snapshot is placed after status/review/exceptions/controls.
    assert labels.index("Update & Upload Quota Snapshot") > labels.index("Reload Config")
    assert len({image.tobytes() for image in app.images.values()}) == 4
    assert app.status()[0] == "running"
    app.toggle()
    assert menu.items[4].text == "Resume Polling"
    assert app.icon.icon is app.images["paused"] and "Paused" in app.icon.title
    app.quota_result(False)
    assert app.icon.icon is app.images["error"] and "Quota refresh failed" in app.icon.title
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
    assert "already running" in alert.call_args.args[1].lower()


@pytest.fixture
def offline(tmp_path, monkeypatch):
    cfg = dict(language="en", auto_upload=True, auto_dispatch=True, poll_seconds=60,
               quota_report_enabled=False, remote="demo", inbox_id="unused", outbox_id="unused",
               agents={"codex": {"model": "gpt-6.3-astra", "effort": "medium"}},
               projects={"demo": {"path": str(tmp_path), "worktrees": {}}})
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


@pytest.mark.parametrize("state,expected,color", [
    ("review", "Needs manual review", "error"),
    ("pending", "Pending review", "pending"),
    ("ready", "Pending review", "pending"),
    ("error", "Poll error", "error"),
])
def test_status_from_real_worker(offline, monkeypatch, state, expected, color, caplog):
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
    assert app.status()[0] == color and expected in app.icon.title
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
        assert "Exiting" in app.icon.title and not app.icon.stopped.is_set()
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
    monkeypatch.setattr(bridge, "config", Mock(side_effect=Block("Config invalid")))
    app.worker.start()
    assert painted.wait(3)
    assert app.status()[0] == "error" and "restart" in app.icon.title.lower()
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
        assert "private" not in str(seen) and "session" in str(seen).lower()
        assert all(label == "Close Task" for _, _, label in seen)
    finally:
        db.close()


def test_queued_audit_runs_on_worker_while_paused(offline, monkeypatch):
    app, _ = offline
    done = threading.Event()
    shown = []

    def audit(self, ask):
        self.db.execute("SELECT 1")
        assert not ask("Test task", "Preview only")
        done.set()
        return 1

    monkeypatch.setattr(bridge.Bridge, "audit", audit)
    monkeypatch.setattr(app, "dialog", lambda *args: shown.append(args) or False)
    app.toggle()
    app.worker.start()
    app.request("audit")
    assert done.wait(4)
    assert shown == [("Test task", "Preview only", "Approve", "Close / Discard")] and app.paused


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
    assert "main_thread" in caplog.text and "worker_thread" in caplog.text and secret not in caplog.text


@pytest.mark.parametrize("code,output,approved", [(0, b"APPROVED", True), (0, b"", False),
                                                  (0x80000003, b"APPROVED", False)])
def test_isolated_dialog_requires_clean_approval(offline, monkeypatch, code, output, approved):
    from unittest.mock import MagicMock
    app, _ = offline
    proc = MagicMock(returncode=code)
    proc.communicate.return_value = (output, b"")
    start = Mock(return_value=proc)
    monkeypatch.setattr(subprocess, "Popen", start)
    assert app.dialog("demo", "private-preview", "Approve") is approved
    assert "private-preview" not in str(start.call_args)
    assert b"private-preview" in proc.communicate.call_args.args[0]
    assert app.dialog_process is None and not app.stopping


def test_notification_and_menu_failure_are_contained(offline, caplog):
    app, _ = offline
    app.icon.notify = Mock(side_effect=RuntimeError("sensitive detail"))
    app.alert("test")
    tray.guarded(Mock(side_effect=RuntimeError("sensitive detail")))()
    assert not app.stopping and "sensitive detail" not in caplog.text
    assert "tray_notify_failed" in caplog.text and "tray_menu_action_failed" in caplog.text


@pytest.mark.parametrize("code,output,expected", [
    (0, b"APPROVED", "approve"),
    (0, b"CLOSED", "close"),
    (0, b"", "defer"),
    (1, b"CLOSED", "defer"),
])
def test_isolated_dialog_three_buttons(offline, monkeypatch, code, output, expected):
    from unittest.mock import MagicMock
    app, _ = offline
    proc = MagicMock(returncode=code)
    proc.communicate.return_value = (output, b"")
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=proc))
    assert app.dialog("demo", "preview", "Approve", "Close / Discard") == expected


def test_reviews_shows_recent_rejected_files(offline, monkeypatch):
    app, _ = offline
    db = bridge.database(app.root)
    shown = []
    try:
        db.execute("INSERT INTO rejected(name,task_id,reason,at) VALUES(?,?,?,?)",
                   ("T-00000009.txt", "T-00000009", "任务包含受限指令", 1700000000.0))
        monkeypatch.setattr(app, "dialog", lambda *args: shown.append(args) or False)
        app.action("reviews", None, db)
        assert len(shown) == 1
        assert "Rejected" in shown[0][0]
        assert "T-00000009.txt" in shown[0][1] and "restricted command" in shown[0][1].lower()
    finally:
        db.close()


def test_waiting_duration_shown_with_green_icon(offline):
    app, cfg = offline
    db = bridge.database(app.root)
    try:
        db.execute(
            "INSERT INTO jobs(id,state,waiting_since,wait_count) VALUES('T-00000008','waiting',?,2)",
            (tray.time.time() - 185,))
        fake_bridge = SimpleNamespace(db=db, cfg=cfg)
        app.task_status(fake_bridge)
        color, text = app.status()
        assert color == "running"
        assert "T-00000008" in text and "3m" in text and "2 polls" in text
    finally:
        db.close()


def test_tray_mail_failure_alerts_and_recovery(offline, monkeypatch):
    app, _ = offline
    alerts = []
    monkeypatch.setattr(app, "alert", alerts.append)

    # First transient non-auth error: does not alarm yet.
    app.mail_result(False, "DELIVERY_FAILED")
    assert app.status()[0] == "running" and not alerts

    # Second consecutive error: turns red and alerts.
    app.mail_result(False, "DELIVERY_FAILED")
    assert app.status()[0] == "error" and "Mail failed (2x)" in app.status()[1] and len(alerts) == 1

    # Recovery clears status and alert flag.
    app.mail_result(True, "")
    assert app.status()[0] == "running" and "Mail" not in app.status()[1]

    # TOKEN_HTTP_400 immediately turns red and alerts with 7-day / --auth-gmail hint.
    app.mail_result(False, "TOKEN_HTTP_400")
    assert app.status()[0] == "error" and "Gmail auth expired" in app.status()[1]
    assert len(alerts) == 2 and "TOKEN_HTTP_400" in alerts[-1] and "--auth-gmail" in alerts[-1]


@pytest.mark.parametrize("choice,frozen,expected_launch,blank_template", [
    (6, True, True, False),
    (6, False, True, False),
    (6, True, True, True),
    (7, True, False, False),
])
def test_missing_or_blank_config_prompts_wizard_instead_of_red_tray(
    tmp_path, monkeypatch, choice, frozen, expected_launch, blank_template
):
    import sys
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    if frozen:
        (tmp_path / "OrcaDriveBridge-cli.exe").touch()
    if blank_template:
        example = (bridge.ROOT / "config.example.yaml").read_bytes()
        (tmp_path / "config.example.yaml").write_bytes(example)
        (tmp_path / "config.yaml").write_bytes(example)
    box = Mock(return_value=choice)
    popen = Mock()
    monkeypatch.setattr(tray.ctypes.windll.user32, "MessageBoxW", box)
    monkeypatch.setattr(tray.subprocess, "Popen", popen)
    monkeypatch.setattr(tray.Tray, "run", Mock(side_effect=AssertionError("should not enter tray")))

    assert tray.main(tmp_path) == 0
    box.assert_called_once()
    if expected_launch:
        popen.assert_called_once()
        cmd = popen.call_args.args[0]
        assert "--init" in cmd and "--pause" in cmd
        if frozen:
            assert cmd[0].endswith("OrcaDriveBridge-cli.exe")
        assert popen.call_args.kwargs["creationflags"] & subprocess.CREATE_NEW_CONSOLE
    else:
        popen.assert_not_called()


def test_tray_quota_unsupported_does_not_turn_red(offline, monkeypatch):
    app, _ = offline
    alerts = []
    monkeypatch.setattr(app, "alert", alerts.append)
    # Background unsupported -> green, no alert.
    app.quota_result("unsupported")
    assert app.status()[0] == "running" and not app.quota_issue and not alerts
    # Manual click unsupported -> green + friendly notice.
    app.refresh()
    app.quota_result("unsupported")
    assert app.status()[0] == "running" and not app.quota_issue and len(alerts) == 1
    assert "Codex" in alerts[0]


def test_tray_language_switch_persists_and_updates_menu(tmp_path, monkeypatch):
    import pystray
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("# keep comment\nlanguage: en\nremote: gdrive\n", encoding="utf8")
    app = tray.Tray(tmp_path)
    app.icon = Icon()
    alerts = []
    monkeypatch.setattr(app, "alert", alerts.append)
    menu = tray.menu(pystray, app)

    assert menu.items[0].text == "View Status"
    app.switch_language()
    assert i18n.get_language() == "zh-CN"
    assert menu.items[0].text == "查看状态"
    assert app.icon.menu_updates == 1
    saved = cfg_file.read_text(encoding="utf8")
    assert "# keep comment" in saved and "language: zh-CN" in saved and "remote: gdrive" in saved

    app.switch_language()
    assert i18n.get_language() == "en"
    assert menu.items[0].text == "View Status"
    assert "language: en" in cfg_file.read_text(encoding="utf8")


def test_tray_status_and_sample_template_dialogs(offline, monkeypatch):
    app, cfg = offline
    cfg["agents"] = {"claude_code": {"model": "anthropic/claude-sonnet:latest"}}
    cfg["projects"] = {"myproj": {"path": str(app.root), "worktrees": {}}}
    db = bridge.database(app.root)
    shown = []
    monkeypatch.setattr(app, "dialog", lambda *args: shown.append(args) or False)
    try:
        fake_bridge = SimpleNamespace(db=db, cfg=cfg)
        app.action("status", fake_bridge, db)
        app.action("sample", fake_bridge, db)
        assert len(shown) == 2
        assert "claude_code" in shown[0][1] and "myproj" in shown[0][1] and "unsupported" in shown[0][1]
        assert 'target: "myproj"' in shown[1][1] and 'agent: "claude_code"' in shown[1][1]
    finally:
        db.close()


def test_review_summary_code_priority_and_legacy_chinese_compat():
    assert "session" in tray.review_summary("SESSION_MISMATCH", "en").lower()
    assert "会话" in tray.review_summary("SESSION_MISMATCH", "zh-CN")
    assert "source code" in tray.review_summary("SOURCE_LIKE", "en").lower()
    assert "代码" in tray.review_summary("SOURCE_LIKE", "zh-CN")
    # Legacy Chinese DB strings map safely in both languages without leaking secrets.
    assert "session" in tray.review_summary("secret-xyz 会话不匹配", "en").lower()
    assert "secret-xyz" not in tray.review_summary("secret-xyz 会话不匹配", "en")
    assert "受限指令" in tray.review_summary("任务包含受限指令", "zh-CN")
    assert "restricted command" in tray.review_summary("任务包含受限指令", "en").lower()


def test_zero_byte_config_triggers_tray_wizard(tmp_path, monkeypatch):
    import sys
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    (tmp_path / "OrcaDriveBridge-cli.exe").touch()
    (tmp_path / "config.yaml").write_bytes(b"")
    box = Mock(return_value=6)
    popen = Mock()
    monkeypatch.setattr(tray.ctypes.windll.user32, "MessageBoxW", box)
    monkeypatch.setattr(tray.subprocess, "Popen", popen)
    monkeypatch.setattr(tray.Tray, "run", Mock(side_effect=AssertionError("should not enter tray")))

    assert tray.main(tmp_path) == 0
    box.assert_called_once()
    popen.assert_called_once()
    cmd = popen.call_args.args[0]
    assert "--init" in cmd and "--pause" in cmd


def test_tray_status_dialog_chinese_localization_no_raw_bools_or_english(offline, monkeypatch):
    app, cfg = offline
    i18n.set_language("zh-CN")
    db = bridge.database(app.root)
    shown = []
    monkeypatch.setattr(app, "dialog", lambda *args: shown.append(args) or False)
    try:
        # Case 1: Codex enabled, quota enabled (15m), mail enabled (gmail_api), mixed bools.
        cfg.update(
            language="zh-CN",
            auto_dispatch=True,
            auto_upload=False,
            quota_report_enabled=True,
            quota_report_interval_minutes=15,
            notify_email_enabled=True,
            notify_email_mode="gmail_api",
            agents={"codex": {"model": "gpt-6.3-astra"}},
        )
        fake_bridge = SimpleNamespace(db=db, cfg=cfg)
        app.action("status", fake_bridge, db)
        body1 = shown[-1][1]
        assert "自动派发：开启 | 自动上传：关闭" in body1
        assert "已启用（每 15 分钟）" in body1
        assert "已启用（gmail_api）" in body1
        for raw in ("True", "False", "enabled (", "disabled", "unsupported"):
            assert raw not in body1

        # Case 2: Quota disabled, mail disabled.
        cfg.update(quota_report_enabled=False, notify_email_enabled=False)
        app.action("status", fake_bridge, db)
        body2 = shown[-1][1]
        assert "额度上报：已关闭" in body2 and "邮件通知：已关闭" in body2
        assert "disabled" not in body2

        # Case 3: Non-Codex/AGY agent -> unsupported localized in zh-CN.
        cfg.update(agents={"claude_code": {}}, quota_report_enabled=True)
        app.action("status", fake_bridge, db)
        body3 = shown[-1][1]
        assert "额度上报：不支持" in body3
        assert "unsupported" not in body3
    finally:
        db.close()


def test_tray_runtime_error_codes_localized_and_complete():
    import json
    en = json.loads((bridge.ROOT / "locales/en.json").read_text(encoding="utf8"))
    zh = json.loads((bridge.ROOT / "locales/zh-CN.json").read_text(encoding="utf8"))
    reason_keys = {k.removeprefix("reason.") for k in en if k.startswith("reason.")} - {"UNKNOWN"}
    assert tray.REASON_CODES == reason_keys

    en_unknown = en["reason.UNKNOWN"]
    zh_unknown = zh["reason.UNKNOWN"]
    for code in ("CHAT_NOT_STARTED", "TURN_UNCONFIRMED", "EMPTY_RESULT",
                 "ORCA_UNCONFIRMED", "PROMPT_FILE_MODIFIED", "UPLOAD_FILE_CHANGED",
                 "SNAPSHOT_CHANGED", "TARGET_CHANGED", "RESULT_FORMAT_ERROR"):
        en_msg = tray.review_summary(code, "en")
        zh_msg = tray.review_summary(code, "zh-CN")
        assert en_msg != en_unknown and en_msg != "reason." + code
        assert zh_msg != zh_unknown and zh_msg != "reason." + code

    assert "Chat" in tray.review_summary("CHAT_NOT_STARTED", "en")
    assert "Chat" in tray.review_summary("CHAT_NOT_STARTED", "zh-CN")
    assert "turn" in tray.review_summary("TURN_UNCONFIRMED", "en").lower()
    assert "轮次" in tray.review_summary("TURN_UNCONFIRMED", "zh-CN") or "执行" in tray.review_summary("TURN_UNCONFIRMED", "zh-CN")
    assert "empty" in tray.review_summary("EMPTY_RESULT", "en").lower()
    assert "空" in tray.review_summary("EMPTY_RESULT", "zh-CN")
