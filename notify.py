"""Best-effort Gmail API and SMTP delivery. Never log server messages or credentials."""
import http.client
import logging
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlsplit

import gmail_api
from local_settings import smtp_password

last_error = ""


def configure(cfg):
    enabled = cfg.setdefault("notify_email_enabled", False)
    mode = cfg.setdefault("notify_email_mode", "gmail_api")
    host = cfg.setdefault("notify_smtp_host", "smtp.gmail.com")
    port = cfg.setdefault("notify_smtp_port", 465)
    address = cfg.setdefault("notify_email_to", "")
    if not (type(enabled) is bool and mode in ("gmail_api", "smtp")
            and type(port) is int and 1 <= port <= 65535
            and isinstance(host, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host)
            and isinstance(address, str) and (not enabled and not address or
            re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", address))):
        raise ValueError("Invalid mail configuration")


class TunnelSMTP(smtplib.SMTP_SSL):
    """Use CONNECT before implicit TLS. No plaintext or direct fallback on failure."""

    def _get_socket(self, host, port, timeout):
        proxy = os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
        if not proxy:
            return super()._get_socket(host, port, timeout)
        url = urlsplit(proxy if "://" in proxy else "http://" + proxy)
        if (url.scheme != "http" or not url.hostname or url.username is not None
                or url.path not in ("", "/") or url.query or url.fragment):
            raise ValueError("Invalid HTTP proxy")
        tunnel = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=timeout)
        tunnel.set_tunnel(host, port)
        try:
            tunnel.connect()
            return self.context.wrap_socket(tunnel.sock, server_hostname=host)
        finally:
            # wrap_socket takes ownership of the original socket descriptor.
            tunnel.close()


def message(address, state, tid="", target="", agent=""):
    msg = EmailMessage()
    msg["From"] = msg["To"] = address
    if state == "TEST":
        msg["Subject"] = "[OrcaBridge] TEST"
        msg.set_content("Status: TEST")
        return msg
    if state not in ("DONE", "REVIEW", "REJECTED") or not re.fullmatch(r"T-[A-Z0-9]{8,32}", tid):
        raise ValueError("Invalid notification")
    if state == "REJECTED":
        msg["Subject"] = f"[OrcaBridge] REJECTED {tid}"
        msg.set_content(f"Task ID: {tid}\nStatus: REJECTED\nCode: REJECTED")
        return msg
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", target or ""):
        target = "-"
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", agent or ""):
        agent = "-"
    detail = f"Outbox: {tid}.result.txt" if state == "DONE" else "Code: REVIEW"
    msg["Subject"] = f"[OrcaBridge] {state} {tid}"
    msg.set_content(f"Task ID: {tid}\nTarget: {target}\nAgent: {agent}\nStatus: {state}\n{detail}")
    return msg


def send(cfg, root, state, tid="", target="", agent=""):
    global last_error
    last_error = ""
    try:
        address = cfg["notify_email_to"]
        msg = message(address, state, tid, target, agent)
        if cfg["notify_email_mode"] == "gmail_api":
            ok = gmail_api.send(root, cfg, msg)
            if not ok:
                last_error = gmail_api.last_error or "DELIVERY_FAILED"
            return ok
        if cfg["notify_email_mode"] != "smtp":
            last_error = "INVALID_MODE"
            return False
        password = smtp_password(root)
        if not password:
            last_error = "PASSWORD_MISSING"
            logging.warning("SMTP PASSWORD_MISSING")
            return False
        with TunnelSMTP(cfg["notify_smtp_host"], cfg["notify_smtp_port"], timeout=12,
                        context=ssl.create_default_context()) as client:
            client.login(address, password)
            client.send_message(msg)
        return True
    except smtplib.SMTPAuthenticationError:
        last_error = "AUTH_FAILED"
        logging.warning("SMTP AUTH_FAILED")
    except (OSError, http.client.HTTPException):
        last_error = "DELIVERY_FAILED"
        logging.warning("SMTP DELIVERY_FAILED")
    except Exception:
        last_error = "SETTINGS_OR_DELIVERY_FAILED"
        logging.warning("MAIL SETTINGS_OR_DELIVERY_FAILED")
    return False
