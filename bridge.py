"""A serial, outbound-only queue. State transitions commit before external effects."""
import argparse
import json
import logging
import msvcrt
import os
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

import yaml

import quota
import notify as mail
import gmail_api
from local_settings import ROOT, cli_cmd, inherit_proxy
from policy import blocked_names, extract_task_body, plain, result_limit

from adapters import Drive, Orca, handoff, remove_prompt, workspace
from policy import (Block, ID, digest, parse, require, result_bytes, safe_path, small)

MAIL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mail")


def config(root):
    path = safe_path(root / "config.yaml", missing=True)
    if not path.exists():
        require(not getattr(sys, "frozen", False), f"请先运行 {cli_cmd()} --init")
        with path.open("xb") as f:
            f.write(small(root / "config.example.yaml"))
    cfg = yaml.safe_load(small(path).decode("utf-8-sig"))
    return validate_config(cfg, root)


def validate_config(cfg, root):
    from policy import ALIAS
    require(isinstance(cfg.get("agents"), dict) and cfg["agents"], "至少配置一个代理")
    require(isinstance(cfg.get("projects"), dict) and cfg["projects"], "至少配置一个项目")
    for alias, project in cfg["projects"].items():
        require(isinstance(alias, str) and re.fullmatch(ALIAS, alias)
                and isinstance(project, dict) and isinstance(project.get("path"), str)
                and isinstance(project.get("worktrees", {}), dict)
                and all(isinstance(k, str) and re.fullmatch(ALIAS, k) and isinstance(v, str)
                        for k, v in project.get("worktrees", {}).items()), "项目或工作树配置无效")
        for flag in ("allow_network", "allow_temp_dir"):
            value = project.setdefault(flag, False)
            require(type(value) is bool, "项目权限开关须为布尔值")
    require(all(type(cfg[k]) is bool for k in ("auto_dispatch", "auto_upload")), "开关必须是布尔值")
    require(all(re.fullmatch(r"[\w-]{10,160}", cfg[k], re.ASCII)
                for k in ("inbox_id", "outbox_id")) and cfg["inbox_id"] != cfg["outbox_id"],
            "请在 config.yaml 填入两个不同的 Drive 文件夹 ID")
    require(re.fullmatch(r"[A-Za-z][\w-]*", cfg["remote"]) and
            type(cfg["poll_seconds"]) is int and cfg["poll_seconds"] >= 10, "remote 或轮询间隔无效")
    cfg["max_result_bytes"] = result_limit(cfg)
    for agent, profile in cfg["agents"].items():
        require(agent in ("codex", "antigravity") and
                re.fullmatch(r"[a-zA-Z0-9][\w.-]*", profile["model"]) and
                profile["effort"] in ("low", "medium", "high", "xhigh"), "代理配置无效")
    enabled = cfg.setdefault("quota_report_enabled", False)
    interval = cfg.setdefault("quota_report_interval_minutes", 15)
    require(type(enabled) is bool and type(interval) is int and 1 <= interval <= 525600,
            "额度开关须为布尔值，间隔须为 1 至 525600 分钟的整数")
    mail.configure(cfg)
    cfg["blocked_names"] = blocked_names(cfg)
    plain(str(root.resolve()), cfg)
    return cfg


def notify(tid, message):
    text = f"{tid} {message}"
    logging.info(text)
    try:
        print(text, flush=True)
    except (OSError, ValueError):
        logging.warning("控制台不可写")
    try:
        from windows_toasts import Toast, WindowsToaster
        toast = Toast()
        toast.text_fields = [text]
        WindowsToaster("Orca Drive Bridge").show_toast(toast)
    except Exception:
        logging.warning("Toast unavailable")


def confirm(label, body):
    if sys.stdin is None or not sys.stdin.isatty():
        return False
    print("\n", label, "\n", body, flush=True)
    try:
        return input("输入 YES 确认，回车保留待审 > ").strip() == "YES"
    except EOFError:
        return False


@contextmanager
def locked(root):
    for name in ("data", "processing", "archive", "logs"):
        directory = root / name
        directory.mkdir(exist_ok=True)
        safe_path(directory, directory=True)
    with safe_path(root / "data/bridge.lock", missing=True).open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Block("已有实例运行") from None
        yield


def database(root):
    file = safe_path(root / "data/bridge.sqlite3", missing=True)
    db = sqlite3.connect(file, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS seen(
          name TEXT PRIMARY KEY, stamp TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS jobs(
          id TEXT PRIMARY KEY, drive_id TEXT UNIQUE, sha TEXT, stamp TEXT,
          state TEXT, session TEXT, request TEXT, path TEXT, before_sha TEXT,
          result BLOB, route TEXT, reason TEXT);
        CREATE TABLE IF NOT EXISTS mail_attempts(
          task_id TEXT, state TEXT, PRIMARY KEY(task_id, state));
        CREATE TABLE IF NOT EXISTS rejected(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT, task_id TEXT, reason TEXT, at REAL);
    """)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
    for key in ("target", "agent"):
        if key not in columns:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {key} TEXT")
    if "held" not in columns:
        # Old databases cannot distinguish manual approvals from interrupted jobs.
        db.execute("ALTER TABLE jobs ADD COLUMN held INTEGER NOT NULL DEFAULT 1")
    if "waiting_since" not in columns:
        db.execute("ALTER TABLE jobs ADD COLUMN waiting_since REAL")
    if "wait_count" not in columns:
        db.execute("ALTER TABLE jobs ADD COLUMN wait_count INTEGER NOT NULL DEFAULT 0")
    if "soft_warn" not in columns:
        db.execute("ALTER TABLE jobs ADD COLUMN soft_warn INTEGER NOT NULL DEFAULT 0")
    return db


def cleanup_prompt(root, job):
    if not job:
        return False
    keys = job.keys()
    target_path = job["path"] if "path" in keys else None
    tid = job["id"] if "id" in keys else None
    if not target_path or not tid:
        return False
    try:
        snapshot = safe_path(root / "processing" / tid / "task.txt", missing=True)
        if not snapshot.exists():
            return False
        data = small(snapshot)
        expected_sha = job["sha"] if "sha" in keys else None
        if expected_sha and digest(data) != expected_sha:
            return False
        body = extract_task_body(data)
        if not body:
            return False
        expected = body.encode()
        if len(expected) <= 1500:
            return False
        prompt_file = safe_path(Path(target_path) / ".orca-bridge-task.txt", missing=True)
        if prompt_file.exists() and small(prompt_file) == expected:
            prompt_file.unlink()
            return True
    except Exception:
        logging.warning("%s CLEANUP_PROMPT_SKIPPED", tid)
    return False


def close_job(root, db, tid, *, states=("review", "pending", "ready")):
    placeholders = ",".join("?" for _ in states)
    job = db.execute(f"SELECT * FROM jobs WHERE id=? AND state IN ({placeholders})",
                     (tid, *states)).fetchone()
    if not job:
        return False
    cleanup_prompt(root, job)
    db.execute(f"UPDATE jobs SET state='closed' WHERE id=? AND state IN ({placeholders})",
               (tid, *states))
    return True


def dispatch_preview(raw_text, project):
    allow_net = bool(project.get("allow_network", False))
    allow_tmp = bool(project.get("allow_temp_dir", False))
    if allow_net and allow_tmp:
        banner = "【权限警告】已开启：允许联网 / 允许临时目录（请机主重点把关）"
    elif allow_net:
        banner = "【权限警告】已开启：允许联网（临时目录：禁止）"
    elif allow_tmp:
        banner = "【权限警告】已开启：允许临时目录（联网：禁止）"
    else:
        banner = "【权限模式】默认受限：禁止联网 / 禁止临时目录"
    return banner + "\n" + ("-" * 40) + "\n" + raw_text


def upload_preview(result_text, soft_warn):
    if not soft_warn:
        return result_text
    return (
        "【安全提示】该结果命中“疑似代码/格式”规则（未命中高危凭据、路径或邮箱特征）。\n"
        "请机主人工核对下方内容，确认无敏感信息后再决定是否放行上传，或点击「作废关闭」。\n"
        + ("-" * 40) + "\n" + result_text
    )


def _decision(value):
    if value == "close":
        return "close"
    if value is True or value == "approve":
        return "approve"
    return "defer"


def stamp(item):
    return json.dumps([item[k] for k in ("ID", "ModTime", "Size", "Name", "MimeType")])


def failure(exc):
    if isinstance(exc, Block):
        return str(exc)
    if isinstance(exc, (UnicodeError, json.JSONDecodeError)):
        return "INVALID_DATA"
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return "TIMEOUT"
    if isinstance(exc, OSError):
        return "LOCAL_IO"
    return "CLI_FAILED" if isinstance(exc, RuntimeError) else "INTERNAL_ERROR"


def inbox_key(name):
    # rclone appends .txt when exporting a Doc already titled <id>.txt.
    return re.sub(r"\.txt(?:\.txt)?$", "", name, flags=re.I).casefold()


def matching(rows, tid):
    return [x for x in rows if inbox_key(x["Name"]) == tid.casefold()]


class Bridge:
    def __init__(self, root, db, cfg):
        self.root, self.db, self.cfg = root, db, cfg
        self.drive = Drive(cfg)
        self.reporter = quota.Reporter(root, self.drive, cfg)
        self.route = json.dumps([cfg[k] for k in ("remote", "inbox_id", "outbox_id")])
        self.on_mail_result = None

    def update(self, tid, state, **fields):
        changes = {"state": state, **fields}
        self.db.execute("UPDATE jobs SET " + ",".join(k + "=?" for k in changes)
                        + " WHERE id=?", (*changes.values(), tid))

    def _send_mail(self, cfg, root, state, tid, target, agent):
        ok = bool(mail.send(cfg, root, state, tid, target, agent))
        code = "" if ok else (getattr(mail, "last_error", "") or "DELIVERY_FAILED")
        callback = self.on_mail_result
        if callback:
            try:
                callback(ok, code)
            except Exception:
                logging.warning("邮件状态回调失败")
        return ok

    def email(self, tid, state):
        if not self.cfg.get("notify_email_enabled"):
            return
        try:
            job = None if state == "REJECTED" else self.get(tid)
            target, agent = (job["target"], job["agent"]) if job else (None, None)
            if target not in self.cfg["projects"] or agent not in self.cfg["agents"]:
                target = agent = None
            claimed = self.db.execute(
                "INSERT OR IGNORE INTO mail_attempts(task_id,state) VALUES(?,?)", (tid, state))
            # Reserve before submitting. Ambiguous mail outcomes must never be retried.
            if claimed.rowcount:
                MAIL.submit(self._send_mail, self.cfg, self.root,
                            state, tid, target, agent)
        except Exception:
            logging.warning("%s MAIL QUEUE_FAILED", tid)

    def record_rejected(self, name, tid, reason):
        if not re.fullmatch(f"{ID}" + r"\.txt(?:\.txt)?", name or ""):
            return
        last = self.db.execute(
            "SELECT name, reason FROM rejected ORDER BY id DESC LIMIT 1").fetchone()
        if last and last["name"] == name and last["reason"] == reason:
            return
        self.db.execute(
            "INSERT INTO rejected(name,task_id,reason,at) VALUES(?,?,?,?)",
            (name, tid, reason, time.time()))
        self.db.execute(
            "DELETE FROM rejected WHERE id NOT IN "
            "(SELECT id FROM rejected ORDER BY id DESC LIMIT 50)")

    def is_worktree_busy(self, path, exclude=None):
        target = os.path.normcase(str(path))
        rows = self.db.execute(
            "SELECT id, state, path FROM jobs WHERE state IN ('sending','waiting')"
        ).fetchall()
        for row in rows:
            if exclude and row["id"] == exclude:
                continue
            if not row["path"] or os.path.normcase(row["path"]) == target:
                return True
        return False

    def receipt(self, tid, code):
        if not self.cfg["auto_upload"]:
            return
        try:
            self.drive.upload_status(self.root, tid, code)
        except Exception:
            logging.warning("%s %s STATUS_UPLOAD_FAILED", tid, code)

    def scan(self):
        rows = self.drive.listing("in")
        counts = Counter(inbox_key(x["Name"]) for x in rows)
        self.stable = {}
        present = set()
        for x in rows:
            name = x["Name"]
            match = re.fullmatch(f"({ID})" + r"\.txt(?:\.txt)?", name)
            if not match:
                continue
            tid = match[1]
            if counts[tid.casefold()] != 1:
                notify(tid, "同名冲突")
                self.record_rejected(name, tid, "同名冲突")
                continue
            if (x.get("IsDir") or not x.get("ID") or not x.get("ModTime")
                    or x.get("MimeType", "").split(";")[0] not in
                    ("text/plain", "application/vnd.google-apps.document")
                    or not -1 <= x.get("Size", -2) <= 65536):
                continue
            present.add(name)
            sig = stamp(x)
            seen = self.db.execute("SELECT * FROM seen WHERE name=?", (name,)).fetchone()
            if not seen or seen["stamp"] != sig:
                self.db.execute("INSERT OR REPLACE INTO seen VALUES(?,?,'first')", (name, sig))
                print(tid, "等待下一轮确认文件稳定", flush=True)
                continue
            if seen["status"] == "accepted":
                self.stable[tid] = sig
                continue
            if seen["status"] == "blocked":
                continue
            try:
                data = self.drive.read("in", name)
                after = matching(self.drive.listing("in"), tid)
                if len(after) != 1 or stamp(after[0]) != sig:
                    self.db.execute("DELETE FROM seen WHERE name=?", (name,))
                    continue
                task = parse(data, self.cfg)
                require(task["id"] == tid, "文件名与任务号不符")
                old = self.db.execute("SELECT * FROM jobs WHERE id=? OR drive_id=?",
                                      (tid, x["ID"])).fetchall()
                if old:
                    require(len(old) == 1 and old[0]["id"] == tid and old[0]["drive_id"] == x["ID"]
                            and old[0]["sha"] == digest(data), "任务号或来源冲突，请新建任务")
                    self.db.execute("UPDATE jobs SET stamp=? WHERE id=?", (sig, tid))
                else:
                    path = self.root / "processing" / tid
                    path.mkdir(exist_ok=True)
                    safe_path(path, directory=True)
                    snapshot = safe_path(path / "task.txt", missing=True)
                    if not snapshot.exists():
                        with snapshot.open("xb") as f:
                            f.write(data)
                    require(small(snapshot) == data, "本地快照冲突")
                    self.db.execute("""INSERT INTO jobs(id,drive_id,sha,stamp,state,route,target,agent,held)
                                    VALUES(?,?,?,?,'pending',?,?,?,?)""",
                                    (tid, x["ID"], digest(data), sig, self.route,
                                     task["target"], task["agent"], not self.cfg["auto_dispatch"]))
                    notify(tid, "已收件")
                self.stable[tid] = sig
                status = "accepted"
            except (Block, UnicodeError) as exc:
                reason = failure(exc)
                notify(tid, "拒收 REJECTED " + reason)
                self.record_rejected(name, tid, reason)
                self.receipt(tid, "REJECTED")
                self.email(tid, "REJECTED")
                status = "blocked"
            self.db.execute("UPDATE seen SET status=? WHERE name=?", (status, name))
        for row in self.db.execute("SELECT name FROM seen").fetchall():
            if row[0] not in present:
                self.db.execute("DELETE FROM seen WHERE name=?", (row[0],))

    def publish(self, job, folder, ask=None):
        tid, result = job["id"], job["result"]
        soft_warn = bool(job["soft_warn"]) if "soft_warn" in job.keys() else False
        name = tid + ".result.txt"
        body = result.decode()
        max_file = max(65536, result_limit(self.cfg) + 1024)
        require(result_bytes(tid, body.partition("\n\n")[2].rpartition("\n\n")[0],
                             self.cfg, allow_source=soft_warn) == result,
                "结果格式异常")
        file = safe_path(folder / name, missing=True)
        if job["state"] == "ready":
            require(not file.exists() or small(file, limit=max_file) == result, "待上传文件变化")
            if soft_warn or job["held"] or not self.cfg["auto_upload"]:
                self.update(tid, "ready", held=1)
                decision = _decision((ask or confirm)(
                    tid + " 上传到 outbox", upload_preview(body, soft_warn)))
                if decision == "close":
                    close_job(self.root, self.db, tid)
                    notify(tid, "已作废关闭")
                    return
                if decision != "approve":
                    return
        if not self.drive.verify(name, result):
            require(job["state"] == "ready", "上次上传未确认，请人工核对")
            if not file.exists():
                with file.open("xb") as f:
                    f.write(result)
            self.update(tid, "uploading")
            self.drive.upload(file, result)
            require(self.drive.verify(name, result), "回读未确认")
        self.update(tid, "verified")
        self.archive(tid, folder)

    def archive(self, tid, folder):
        target = self.root / "archive" / tid
        if folder.exists():
            safe_path(folder, directory=True)
            safe_path(target.parent, directory=True)
            folder.rename(target)
        safe_path(target, directory=True)
        self.update(tid, "archived")
        self.email(tid, "DONE")
        notify(tid, "回读通过，已归档")
        self.reporter.after_task()

    def work(self, job, ask=None, *, wait_after_send=True):
        tid, state = job["id"], job["state"]
        folder = self.root / "processing" / tid
        require(self.route == job["route"], "Drive 路由变更")
        if state == "verified":
            return self.archive(tid, folder)
        if state in ("ready", "uploading"):
            return self.publish(job, folder, ask)
        if state == "sending":
            require(job["request"], "发送意图无回执，禁止重发")
        if state == "pending" and self.stable.get(tid) != job["stamp"]:
            return
        data = small(folder / "task.txt")
        require(digest(data) == job["sha"], "任务快照变化")
        task = parse(data, self.cfg)
        path = workspace(self.cfg, task, self.root)
        agent = Orca(self.cfg, path)
        if state == "pending":
            busy = self.is_worktree_busy(path, exclude=tid)
            if busy and ask is None:
                return
            if job["held"] or not self.cfg["auto_dispatch"]:
                self.update(tid, "pending", held=1)
                preview = dispatch_preview(data.decode("utf-8-sig"),
                                           self.cfg["projects"][task["target"]])
                if busy:
                    preview = ("【提示】同一工作树有任务正在执行，当前不可派发（可暂缓或作废关闭）。\n"
                               + preview)
                decision = _decision((ask or confirm)(f"{tid} 派发至 {path}", preview))
                if decision == "close":
                    close_job(self.root, self.db, tid)
                    notify(tid, "已作废关闭")
                    return
                if decision != "approve":
                    return
            if self.is_worktree_busy(path, exclude=tid):
                notify(tid, "同一工作树有任务正在执行，暂不派发")
                return
            current = matching(self.drive.listing("in"), tid)
            require(len(current) == 1 and stamp(current[0]) == job["stamp"], "派发前任务变化")
            require(digest(self.drive.read("in", current[0]["Name"])) == job["sha"], "派发前正文变化")
            old = handoff(path) if task["handoff_required"] else None
            self.update(tid, "sending", path=str(path), before_sha=digest(old) if old else None,
                        target=task["target"], agent=task["agent"], held=not self.cfg["auto_upload"])
            session = agent.launch(task)
            self.update(tid, "sending", session=session)
            request = agent.send(task, session)
            self.update(tid, "waiting", request=request, waiting_since=time.time(), wait_count=0)
            if not wait_after_send:
                notify(tid, "已派发，后台等待执行")
                return
            job = self.get(tid)
        require(str(path) == job["path"], "目标变化")
        if not job["waiting_since"]:
            self.update(tid, "waiting", waiting_since=time.time())
            job = self.get(tid)
        if not agent.done(job["request"], job["session"]):
            print(tid, "仍在等待，下一轮继续", flush=True)
            self.update(tid, "waiting", wait_count=(job["wait_count"] or 0) + 1)
            return
        if len(task["body"].encode()) > 1500:
            remove_prompt(path, task["body"].encode())
        result, soft_warn = agent.collect_result(task, job["session"], job["before_sha"])
        self.update(tid, "ready", result=result,
                    held=1 if soft_warn else (job["held"] or not self.cfg["auto_upload"]),
                    soft_warn=1 if soft_warn else 0,
                    target=task["target"], agent=task["agent"])
        notify(tid, "已取得结果")
        self.publish(self.get(tid), folder, ask)

    def get(self, tid):
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (tid,)).fetchone()

    def tick(self):
        self.stable = {}
        # Reconcile in-flight effects first. Never launch again on an uncertain send.
        active = self.db.execute("""SELECT * FROM jobs WHERE state IN
            ('sending','uploading','verified') ORDER BY rowid LIMIT 1""").fetchall()
        if active:
            for job in active:
                self.process(job)
                if self.get(job["id"])["state"] not in ("pending", "ready", "review", "closed"):
                    return
        waiting = self.db.execute(
            "SELECT * FROM jobs WHERE state='waiting' ORDER BY rowid").fetchall()
        for job in waiting:
            self.process(job)
        self.scan()
        jobs = self.db.execute("""SELECT * FROM jobs WHERE state IN ('ready','pending')
            ORDER BY state='pending', rowid""").fetchall()
        for job in jobs:
            self.process(job)
            if self.get(job["id"])["state"] not in ("pending", "ready", "review", "closed"):
                return

    def process(self, job, ask=None, *, wait_after_send=True):
        tid = job["id"]
        try:
            self.work(job, ask, wait_after_send=wait_after_send)
        except Exception as exc:
            current = self.get(tid)
            state = current["state"]
            logging.warning("任务=%s 阶段=%s 分类=%s", tid, state, failure(exc))
            if state in ("waiting", "uploading", "verified") and not isinstance(exc, Block):
                raise
            if state == "archived":
                logging.warning("%s POST_ARCHIVE_FAILED", tid)
                return
            reason = failure(exc)
            cleanup_prompt(self.root, current)
            self.update(tid, "review", reason=reason)
            notify(tid, "人工核实 REVIEW " + reason)
            self.email(tid, "REVIEW")
            if self.route == job["route"]:
                self.receipt(tid, "REVIEW")
            return

    def audit(self, ask):
        # Same worker, snapshot verification, destination and state machine as CLI.
        require(not self.db.execute("SELECT 1 FROM jobs WHERE state IN "
                                    "('sending','uploading','verified')").fetchone(),
                "任务正在执行，请稍后再试")
        rows = self.db.execute("""SELECT * FROM jobs WHERE
            (state='pending' AND (held OR ?)) OR (state='ready' AND (held OR soft_warn OR ?))
            ORDER BY rowid""", (not self.cfg["auto_dispatch"], not self.cfg["auto_upload"])).fetchall()
        for job in rows:
            if job["state"] == "pending":
                # The persisted stamp was accepted after two stable polls. work()
                # checks the live stamp, ID and body again after approval.
                self.stable = {job["id"]: job["stamp"]}
            self.process(job, ask, wait_after_send=False)
            if self.get(job["id"])["state"] in ("sending", "uploading", "verified"):
                break
        return len(rows)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init", action="store_true", help="首次配置，不覆盖已有设置")
    mode.add_argument("--doctor", action="store_true", help="环境体检，会在 outbox 留下一个测试文件")
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--close-review", metavar="ID")
    mode.add_argument("--report-quota", action="store_true", help="只刷新一次额度快照，不处理任务")
    mode.add_argument("--auth-gmail", action="store_true", help="只授权 Gmail 发信")
    mode.add_argument("--test-notify", action="store_true", help="仅测试发信，不访问队列或 Drive")
    args = parser.parse_args()
    inherit_proxy(ROOT)
    if args.init or args.doctor:
        import setup_tools
        if args.init:
            setup_tools.initialize(ROOT)
            return 0
        print("环境体检将在 outbox 写入并保留一个独立的测试文件。")
        return 0 if setup_tools.doctor(ROOT) else 1
    if args.auth_gmail:
        return 0 if gmail_api.authorize(ROOT, config(ROOT)) else 1
    if args.test_notify:
        cfg = config(ROOT)
        if not cfg["notify_email_enabled"]:
            print("邮件提醒未启用")
            return 1
        ok = mail.send(cfg, ROOT, "TEST")
        if ok:
            print("测试邮件已提交")
        elif cfg["notify_email_mode"] == "gmail_api":
            print("发信失败，请检查代理、Gmail API 启用状态和 --auth-gmail 授权。")
        else:
            print("测试邮件发送失败，请检查应用密码和代理")
        return 0 if ok else 1
    with locked(ROOT), (nullcontext() if args.report_quota else closing(database(ROOT))) as db:
        logging.basicConfig(filename=safe_path(ROOT / "logs/bridge.log", missing=True),
                            encoding="utf-8", level=logging.INFO, format="%(asctime)s %(message)s")
        if args.report_quota:
            try:
                ok = quota.report(ROOT, Drive(config(ROOT)))
            except Exception:
                logging.warning("额度刷新初始化失败，请检查配置与 rclone")
                ok = False
            print("额度快照已更新" if ok else "额度刷新失败，请检查本地日志")
            return 0 if ok else 1
        if args.close_review:
            require(re.fullmatch(ID, args.close_review), "无效任务号")
            job = db.execute(
                "SELECT * FROM jobs WHERE id=? AND state IN ('review','pending','ready')",
                (args.close_review,)).fetchone()
            require(job, "无此待核实或待审任务")
            require(confirm(args.close_review, "确认关闭此任务且永不重发？"), "已取消")
            require(close_job(ROOT, db, args.close_review), "无此待核实或待审任务")
            return 0
        cfg = config(ROOT)
        app = Bridge(ROOT, db, cfg)
        print("Orca Drive Bridge | Ctrl+C 停止 | 自动派发", cfg["auto_dispatch"],
              "| 自动上传", cfg["auto_upload"], flush=True)
        delay = cfg["poll_seconds"]
        with (nullcontext() if args.once else app.reporter):
            while True:
                try:
                    app.tick()
                    delay = cfg["poll_seconds"]
                except (OSError, RuntimeError, TimeoutError, json.JSONDecodeError,
                        subprocess.TimeoutExpired) as exc:
                    notify("Bridge", "调用异常 " + failure(exc))
                    if args.once:
                        return 1
                    delay = min(delay * 2, 600)
                if args.once:
                    return 2 if db.execute("SELECT 1 FROM jobs WHERE state='review'").fetchone() else 0
                time.sleep(delay)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("已停止")
    except Exception as exc:
        print("启动或执行失败", failure(exc))
        sys.exit(1)
