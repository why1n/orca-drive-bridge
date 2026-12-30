"""A serial, outbound-only queue. State transitions commit before external effects."""
import argparse
import json
import logging
import msvcrt
import re
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

import yaml

import quota
from local_settings import inherit_proxy
from policy import blocked_names, plain

from adapters import Drive, Orca, handoff, remove_prompt, workspace
from policy import (Block, ID, digest, parse, require, result_bytes, safe_path, small)

ROOT = Path(__file__).absolute().parent


def config(root):
    path = safe_path(root / "config.yaml", missing=True)
    if not path.exists():
        with path.open("xb") as f:
            f.write(small(root / "config.example.yaml"))
    cfg = yaml.safe_load(small(path).decode("utf-8-sig"))
    require(all(type(cfg[k]) is bool for k in ("auto_dispatch", "auto_upload")), "开关必须是布尔值")
    require(all(re.fullmatch(r"[\w-]{10,160}", cfg[k], re.ASCII)
                for k in ("inbox_id", "outbox_id")) and cfg["inbox_id"] != cfg["outbox_id"],
            "请在 config.yaml 填入两个不同的 Drive 文件夹 ID")
    require(re.fullmatch(r"[A-Za-z][\w-]*", cfg["remote"]) and
            type(cfg["poll_seconds"]) is int and cfg["poll_seconds"] >= 10, "remote 或轮询间隔无效")
    for agent, profile in cfg["agents"].items():
        require(agent in ("codex", "antigravity") and
                re.fullmatch(r"[a-zA-Z0-9][\w.-]*", profile["model"]) and
                profile["effort"] in ("low", "medium", "high", "xhigh"), "代理配置无效")
    enabled = cfg.setdefault("quota_report_enabled", False)
    interval = cfg.setdefault("quota_report_interval_minutes", 15)
    require(type(enabled) is bool and type(interval) is int and 1 <= interval <= 525600,
            "额度开关须为布尔值，间隔须为 1 至 525600 分钟的整数")
    cfg["blocked_names"] = blocked_names(cfg)
    plain(str(root.resolve()), cfg)
    return cfg


def notify(tid, message):
    text = f"{tid} {message}"
    logging.info(text)
    print(text, flush=True)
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
    """)
    return db


def stamp(item):
    return json.dumps([item[k] for k in ("ID", "ModTime", "Size", "Name", "MimeType")])


def failure(exc):
    return str(exc) if isinstance(exc, (Block, RuntimeError)) else type(exc).__name__


class Bridge:
    def __init__(self, root, db, cfg):
        self.root, self.db, self.cfg = root, db, cfg
        self.drive = Drive(cfg)
        self.reporter = quota.Reporter(root, self.drive, cfg)
        self.route = json.dumps([cfg[k] for k in ("remote", "inbox_id", "outbox_id")])

    def update(self, tid, state, **fields):
        changes = {"state": state, **fields}
        self.db.execute("UPDATE jobs SET " + ",".join(k + "=?" for k in changes)
                        + " WHERE id=?", (*changes.values(), tid))

    def scan(self):
        rows = self.drive.listing("in")
        counts = Counter(x["Name"].casefold() for x in rows)
        self.stable = {}
        present = set()
        for x in rows:
            name = x["Name"]
            if not re.fullmatch(ID + r"\.txt", name):
                continue
            tid = name[:-4]
            if counts[name.casefold()] != 1:
                notify(tid, "同名冲突")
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
                after = [a for a in self.drive.listing("in") if a["Name"].casefold() == name.casefold()]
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
                    self.db.execute("""INSERT INTO jobs(id,drive_id,sha,stamp,state,route)
                                    VALUES(?,?,?,?,'pending',?)""",
                                    (tid, x["ID"], digest(data), sig, self.route))
                    notify(tid, "已收件")
                self.stable[tid] = sig
                status = "accepted"
            except (Block, UnicodeError) as exc:
                notify(tid, "拒收 " + failure(exc))
                status = "blocked"
            self.db.execute("UPDATE seen SET status=? WHERE name=?", (status, name))
        for row in self.db.execute("SELECT name FROM seen").fetchall():
            if row[0] not in present:
                self.db.execute("DELETE FROM seen WHERE name=?", (row[0],))

    def publish(self, job, folder):
        tid, result = job["id"], job["result"]
        name = tid + ".result.txt"
        body = result.decode()
        require(result_bytes(tid, body.partition("\n\n")[2].rpartition("\n\n")[0], self.cfg) == result,
                "结果格式异常")
        if job["state"] == "ready":
            if not self.cfg["auto_upload"] and not confirm(tid + " 上传到 outbox", body):
                return
        if not self.drive.verify(name, result):
            require(job["state"] == "ready", "上次上传未确认，请人工核对")
            file = safe_path(folder / name, missing=True)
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
        notify(tid, "回读通过，已归档")
        self.reporter.after_task()

    def work(self, job):
        tid, state = job["id"], job["state"]
        folder = self.root / "processing" / tid
        require(self.route == job["route"], "Drive 路由变更")
        if state == "verified":
            return self.archive(tid, folder)
        if state in ("ready", "uploading"):
            return self.publish(job, folder)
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
            if not self.cfg["auto_dispatch"] and not confirm(f"派发至 {path}", data.decode("utf-8-sig")):
                return
            current = [x for x in self.drive.listing("in") if x["Name"].casefold() == tid.lower()+".txt"]
            require(len(current) == 1 and stamp(current[0]) == job["stamp"], "派发前任务变化")
            require(digest(self.drive.read("in", tid + ".txt")) == job["sha"], "派发前正文变化")
            old = handoff(path) if task["handoff_required"] else None
            self.update(tid, "sending", path=str(path), before_sha=digest(old) if old else None)
            session = agent.launch(task)
            self.update(tid, "sending", session=session)
            request = agent.send(task, session)
            self.update(tid, "waiting", request=request)
            job = self.get(tid)
        require(str(path) == job["path"], "目标变化")
        if not agent.done(job["request"], job["session"]):
            print(tid, "仍在等待，下一轮继续", flush=True)
            self.update(tid, "waiting")
            return
        if len(task["body"].encode()) > 1500:
            remove_prompt(path, task["body"].encode())
        result = agent.result(task, job["session"], job["before_sha"])
        self.update(tid, "ready", result=result)
        notify(tid, "已取得结果")
        self.publish(self.get(tid), folder)

    def get(self, tid):
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (tid,)).fetchone()

    def tick(self):
        self.stable = {}
        # Reconcile any in-flight side effect before polling for new work.
        active = self.db.execute("""SELECT * FROM jobs WHERE state NOT IN
                                 ('archived','closed','pending') ORDER BY rowid LIMIT 1""").fetchone()
        if active:
            jobs = [active]
        else:
            self.scan()
            jobs = self.db.execute("SELECT * FROM jobs WHERE state='pending' ORDER BY rowid").fetchall()
        for job in jobs:
            tid = job["id"]
            if job["state"] == "review":
                print(tid, "请人工核实", job["reason"])
                return
            try:
                self.work(job)
            except Exception as exc:
                state = self.get(tid)["state"]
                if state in ("waiting", "uploading", "verified") and not isinstance(exc, Block):
                    raise
                self.update(tid, "review", reason=failure(exc))
                notify(tid, "人工核实 " + failure(exc))
            if self.get(tid)["state"] != "pending":
                return


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--close-review", metavar="ID")
    mode.add_argument("--report-quota", action="store_true", help="只刷新一次额度快照，不处理任务")
    args = parser.parse_args()
    inherit_proxy(ROOT)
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
            require(confirm(args.close_review, "确认已人工核实，关闭此任务且永不重发？"), "已取消")
            require(db.execute("UPDATE jobs SET state='closed' WHERE id=? AND state='review'",
                               (args.close_review,)).rowcount == 1, "无此待核实任务")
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
