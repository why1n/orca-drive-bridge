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

import i18n
import quota
import notify as mail
import gmail_api
from i18n import t
from local_settings import ROOT, cli_cmd, inherit_proxy
from policy import (
    AGENT_ID, ALIAS, Block, ID, MODEL_ID, blocked_names, digest,
    extract_task_body, parse, plain, require_code, result_bytes,
    result_limit, safe_path, small,
)

from adapters import Drive, Orca, handoff, remove_prompt, workspace

MAIL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mail")
EFFORTS = ("low", "medium", "high", "xhigh")


def config(root):
    path = safe_path(root / "config.yaml", missing=True)
    if not path.exists():
        require_code(not getattr(sys, "frozen", False), "INIT_REQUIRED", cmd=cli_cmd())
        with path.open("xb") as f:
            f.write(small(root / "config.example.yaml"))
    cfg = yaml.safe_load(small(path).decode("utf-8-sig"))
    return validate_config(cfg, root)


def validate_config(cfg, root):
    require_code(isinstance(cfg, dict), "INVALID_HEADER")
    lang_raw = cfg.get("language", i18n.DEFAULT_LANGUAGE)
    lang = i18n.normalize_language(lang_raw)
    require_code(lang is not None, "INVALID_LANGUAGE")
    cfg["language"] = lang
    i18n.set_language(lang)
    require_code(isinstance(cfg.get("agents"), dict) and cfg["agents"], "AGENTS_REQUIRED")
    require_code(isinstance(cfg.get("projects"), dict) and cfg["projects"], "PROJECTS_REQUIRED")
    for alias, project in cfg["projects"].items():
        require_code(isinstance(alias, str) and re.fullmatch(ALIAS, alias)
                     and isinstance(project, dict) and isinstance(project.get("path"), str)
                     and isinstance(project.get("worktrees", {}), dict)
                     and all(isinstance(k, str) and re.fullmatch(ALIAS, k) and isinstance(v, str)
                             for k, v in project.get("worktrees", {}).items()),
                     "PROJECT_CONFIG_INVALID")
        for flag in ("allow_network", "allow_temp_dir"):
            value = project.setdefault(flag, False)
            require_code(type(value) is bool, "PROJECT_FLAGS_INVALID")
    require_code(all(type(cfg[k]) is bool for k in ("auto_dispatch", "auto_upload")),
                 "BOOL_FLAGS_INVALID")
    require_code(all(re.fullmatch(r"[\w-]{10,160}", cfg[k], re.ASCII)
                     for k in ("inbox_id", "outbox_id")) and cfg["inbox_id"] != cfg["outbox_id"],
                 "DRIVE_IDS_INVALID")
    require_code(re.fullmatch(r"[A-Za-z][\w-]*", cfg["remote"]) and
                 type(cfg["poll_seconds"]) is int and cfg["poll_seconds"] >= 10,
                 "POLL_OR_REMOTE_INVALID")
    cfg["max_result_bytes"] = result_limit(cfg)
    for agent, profile in cfg["agents"].items():
        require_code(isinstance(agent, str) and re.fullmatch(AGENT_ID, agent)
                     and isinstance(profile, dict), "AGENT_CONFIG_INVALID")
        model = profile.get("model")
        if model is not None and model != "":
            require_code(isinstance(model, str) and re.fullmatch(MODEL_ID, model),
                         "AGENT_CONFIG_INVALID")
        effort = profile.get("effort")
        if effort is not None and effort != "":
            require_code(isinstance(effort, str) and effort in EFFORTS, "AGENT_CONFIG_INVALID")
    enabled = cfg.setdefault("quota_report_enabled", False)
    interval = cfg.setdefault("quota_report_interval_minutes", 15)
    require_code(type(enabled) is bool and type(interval) is int and 1 <= interval <= 525600,
                 "QUOTA_CONFIG_INVALID")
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
        logging.warning("Console unavailable")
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
        return input(t("bridge.confirm_prompt")).strip() == "YES"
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
            raise Block(t("err.INSTANCE_RUNNING"), code="INSTANCE_RUNNING") from None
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
        banner = t("bridge.perm_both")
    elif allow_net:
        banner = t("bridge.perm_net")
    elif allow_tmp:
        banner = t("bridge.perm_tmp")
    else:
        banner = t("bridge.perm_default")
    return banner + "\n" + ("-" * 40) + "\n" + raw_text


def upload_preview(result_text, soft_warn):
    if not soft_warn:
        return result_text
    return t("bridge.soft_warn_banner") + "\n" + ("-" * 40) + "\n" + result_text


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


def failure_code(exc):
    if isinstance(exc, Block):
        return exc.code
    return failure(exc)


def inbox_key(name):
    # rclone appends .txt when exporting a Doc already titled <id>.txt.
    return re.sub(r"\.txt(?:\.txt)?$", "", name, flags=re.I).casefold()


def matching(rows, tid):
    return [x for x in rows if inbox_key(x["Name"]) == tid.casefold()]


class Bridge:
    def __init__(self, root, db, cfg):
        self.root, self.db, self.cfg = root, db, cfg
        if isinstance(cfg, dict) and cfg.get("language"):
            code = i18n.normalize_language(cfg.get("language"))
            if code:
                i18n.set_language(code)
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
                logging.warning("mail_callback_failed")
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
                notify(tid, t("bridge.duplicate_name"))
                self.record_rejected(name, tid, "DUPLICATE_NAME")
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
                print(tid, t("bridge.waiting_stable"), flush=True)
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
                require_code(task["id"] == tid, "FILENAME_ID_MISMATCH")
                old = self.db.execute("SELECT * FROM jobs WHERE id=? OR drive_id=?",
                                      (tid, x["ID"])).fetchall()
                if old:
                    require_code(len(old) == 1 and old[0]["id"] == tid and old[0]["drive_id"] == x["ID"]
                                 and old[0]["sha"] == digest(data), "SOURCE_CONFLICT")
                    self.db.execute("UPDATE jobs SET stamp=? WHERE id=?", (sig, tid))
                else:
                    path = self.root / "processing" / tid
                    path.mkdir(exist_ok=True)
                    safe_path(path, directory=True)
                    snapshot = safe_path(path / "task.txt", missing=True)
                    if not snapshot.exists():
                        with snapshot.open("xb") as f:
                            f.write(data)
                    require_code(small(snapshot) == data, "SNAPSHOT_CONFLICT")
                    self.db.execute("""INSERT INTO jobs(id,drive_id,sha,stamp,state,route,target,agent,held)
                                    VALUES(?,?,?,?,'pending',?,?,?,?)""",
                                    (tid, x["ID"], digest(data), sig, self.route,
                                     task["target"], task["agent"], not self.cfg["auto_dispatch"]))
                    notify(tid, t("bridge.received"))
                self.stable[tid] = sig
                status = "accepted"
            except (Block, UnicodeError) as exc:
                code = failure_code(exc)
                notify(tid, t("bridge.rejected", reason=failure(exc)))
                self.record_rejected(name, tid, code)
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
        require_code(result_bytes(tid, body.partition("\n\n")[2].rpartition("\n\n")[0],
                                  self.cfg, allow_source=soft_warn) == result,
                     "RESULT_FORMAT_ERROR")
        file = safe_path(folder / name, missing=True)
        if job["state"] == "ready":
            require_code(not file.exists() or small(file, limit=max_file) == result,
                         "UPLOAD_FILE_CHANGED")
            if soft_warn or job["held"] or not self.cfg["auto_upload"]:
                self.update(tid, "ready", held=1)
                decision = _decision((ask or confirm)(
                    t("bridge.upload_title", tid=tid), upload_preview(body, soft_warn)))
                if decision == "close":
                    close_job(self.root, self.db, tid)
                    notify(tid, t("bridge.closed"))
                    return
                if decision != "approve":
                    return
        if not self.drive.verify(name, result):
            require_code(job["state"] == "ready", "UPLOAD_UNCONFIRMED")
            if not file.exists():
                with file.open("xb") as f:
                    f.write(result)
            self.update(tid, "uploading")
            self.drive.upload(file, result)
            require_code(self.drive.verify(name, result), "READBACK_UNCONFIRMED")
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
        notify(tid, t("bridge.archived"))
        self.reporter.after_task()

    def work(self, job, ask=None, *, wait_after_send=True):
        tid, state = job["id"], job["state"]
        folder = self.root / "processing" / tid
        require_code(self.route == job["route"], "ROUTE_CHANGED")
        if state == "verified":
            return self.archive(tid, folder)
        if state in ("ready", "uploading"):
            return self.publish(job, folder, ask)
        if state == "sending":
            require_code(job["request"], "SEND_UNCERTAIN")
        if state == "pending" and self.stable.get(tid) != job["stamp"]:
            return
        data = small(folder / "task.txt")
        require_code(digest(data) == job["sha"], "SNAPSHOT_CHANGED")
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
                    preview = t("bridge.worktree_busy_banner") + "\n" + preview
                decision = _decision((ask or confirm)(
                    t("bridge.dispatch_title", tid=tid, path=path), preview))
                if decision == "close":
                    close_job(self.root, self.db, tid)
                    notify(tid, t("bridge.closed"))
                    return
                if decision != "approve":
                    return
            if self.is_worktree_busy(path, exclude=tid):
                notify(tid, t("bridge.worktree_busy"))
                return
            current = matching(self.drive.listing("in"), tid)
            require_code(len(current) == 1 and stamp(current[0]) == job["stamp"], "TASK_CHANGED")
            require_code(digest(self.drive.read("in", current[0]["Name"])) == job["sha"], "TASK_CHANGED")
            old = handoff(path) if task["handoff_required"] else None
            self.update(tid, "sending", path=str(path), before_sha=digest(old) if old else None,
                        target=task["target"], agent=task["agent"], held=not self.cfg["auto_upload"])
            session = agent.launch(task)
            self.update(tid, "sending", session=session)
            request = agent.send(task, session)
            self.update(tid, "waiting", request=request, waiting_since=time.time(), wait_count=0)
            if not wait_after_send:
                notify(tid, t("bridge.dispatched_bg"))
                return
            job = self.get(tid)
        require_code(str(path) == job["path"], "TARGET_CHANGED")
        if not job["waiting_since"]:
            self.update(tid, "waiting", waiting_since=time.time())
            job = self.get(tid)
        if not agent.done(job["request"], job["session"]):
            print(tid, t("bridge.still_waiting"), flush=True)
            self.update(tid, "waiting", wait_count=(job["wait_count"] or 0) + 1)
            return
        if len(task["body"].encode()) > 1500:
            remove_prompt(path, task["body"].encode())
        result, soft_warn = agent.collect_result(task, job["session"], job["before_sha"])
        self.update(tid, "ready", result=result,
                    held=1 if soft_warn else (job["held"] or not self.cfg["auto_upload"]),
                    soft_warn=1 if soft_warn else 0,
                    target=task["target"], agent=task["agent"])
        notify(tid, t("bridge.result_ready"))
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
            code = failure_code(exc)
            logging.warning("task=%s stage=%s category=%s", tid, state, code)
            if state in ("waiting", "uploading", "verified") and not isinstance(exc, Block):
                raise
            if state == "archived":
                logging.warning("%s POST_ARCHIVE_FAILED", tid)
                return
            cleanup_prompt(self.root, current)
            self.update(tid, "review", reason=code)
            notify(tid, t("bridge.review_needed", reason=failure(exc)))
            self.email(tid, "REVIEW")
            if self.route == job["route"]:
                self.receipt(tid, "REVIEW")
            return

    def audit(self, ask):
        # Same worker, snapshot verification, destination and state machine as CLI.
        require_code(not self.db.execute("SELECT 1 FROM jobs WHERE state IN "
                                         "('sending','uploading','verified')").fetchone(),
                     "TASK_BUSY")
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


class _HelpFormatter(argparse.HelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        if prefix is None:
            prefix = t("bridge.help.usage")
        return super().add_usage(usage, actions, groups, prefix=prefix)


def build_parser():
    parser = argparse.ArgumentParser(add_help=False, formatter_class=_HelpFormatter)
    parser._optionals.title = t("bridge.help.options")
    parser.add_argument("-h", "--help", action="help", default=argparse.SUPPRESS,
                        help=t("bridge.help.help"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init", action="store_true", help=t("bridge.help.init"))
    mode.add_argument("--doctor", action="store_true", help=t("bridge.help.doctor"))
    mode.add_argument("--once", action="store_true", help=t("bridge.help.once"))
    mode.add_argument("--close-review", metavar="ID", help=t("bridge.help.close_review"))
    mode.add_argument("--report-quota", action="store_true", help=t("bridge.help.report_quota"))
    mode.add_argument("--auth-gmail", action="store_true", help=t("bridge.help.auth_gmail"))
    mode.add_argument("--test-notify", action="store_true", help=t("bridge.help.test_notify"))
    parser.add_argument("--pause", action="store_true", help=argparse.SUPPRESS)
    return parser


def main():
    i18n.set_language(i18n.detect_language(ROOT))
    args = build_parser().parse_args()
    inherit_proxy(ROOT)
    if args.init or args.doctor:
        import setup_tools
        if args.init:
            setup_tools.initialize(ROOT)
            return 0
        print(t("bridge.doctor_notice"))
        return 0 if setup_tools.doctor(ROOT) else 1
    if args.auth_gmail:
        return 0 if gmail_api.authorize(ROOT, config(ROOT)) else 1
    if args.test_notify:
        cfg = config(ROOT)
        if not cfg["notify_email_enabled"]:
            print(t("bridge.mail_disabled"))
            return 1
        ok = mail.send(cfg, ROOT, "TEST")
        if ok:
            print(t("bridge.mail_test_sent"))
        elif cfg["notify_email_mode"] == "gmail_api":
            print(t("bridge.mail_test_fail_gmail"))
        else:
            print(t("bridge.mail_test_fail_smtp"))
        return 0 if ok else 1
    with locked(ROOT), (nullcontext() if args.report_quota else closing(database(ROOT))) as db:
        logging.basicConfig(filename=safe_path(ROOT / "logs/bridge.log", missing=True),
                            encoding="utf-8", level=logging.INFO, format="%(asctime)s %(message)s")
        if args.report_quota:
            try:
                res = quota.report(ROOT, Drive(config(ROOT)))
            except Exception:
                logging.warning("quota_refresh_init_failed")
                res = False
            if res == "unsupported":
                print(t("bridge.quota_unsupported"))
                return 0
            print(t("bridge.quota_updated") if res else t("bridge.quota_failed"))
            return 0 if res else 1
        if args.close_review:
            require_code(re.fullmatch(ID, args.close_review), "INVALID_TASK_ID")
            job = db.execute(
                "SELECT * FROM jobs WHERE id=? AND state IN ('review','pending','ready')",
                (args.close_review,)).fetchone()
            require_code(job, "JOB_NOT_FOUND")
            require_code(confirm(args.close_review, t("bridge.close_confirm")), "CANCELLED")
            require_code(close_job(ROOT, db, args.close_review), "JOB_NOT_FOUND")
            return 0
        cfg = config(ROOT)
        app = Bridge(ROOT, db, cfg)
        print(t("bridge.running_banner", dispatch=cfg["auto_dispatch"], upload=cfg["auto_upload"]),
              flush=True)
        delay = cfg["poll_seconds"]
        with (nullcontext() if args.once else app.reporter):
            while True:
                try:
                    app.tick()
                    delay = cfg["poll_seconds"]
                except (OSError, RuntimeError, TimeoutError, json.JSONDecodeError,
                        subprocess.TimeoutExpired) as exc:
                    notify("Bridge", t("bridge.poll_error", reason=failure(exc)))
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
        print(t("common.stopped"))
    except Exception as exc:
        print(t("common.startup_failed"), failure(exc))
        sys.exit(1)
