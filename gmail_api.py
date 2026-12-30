"""Desktop Google OAuth and Gmail delivery. Only the consent command binds a socket."""
import base64
import configparser
import hashlib
import json
import logging
import os
import re
import secrets
import tempfile
import time
import webbrowser
from email.policy import SMTP
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from local_settings import cli_cmd
from policy import Block, safe_path, small

SCOPE = "https://www.googleapis.com/auth/gmail.send"
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
SEND = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
last_error = ""


class GmailError(Exception):
    """Fixed diagnostic codes only. Never include a URL, response body or exception text."""


def client(root, remote):
    path = safe_path(root / "data/gmail_client.json", missing=True)
    if path.exists():
        source = "JSON"
        values = json.loads(small(path)).get("installed", {})
    else:
        source = "rclone"
        conf = configparser.ConfigParser(interpolation=None)
        try:
            path = Path(os.environ["APPDATA"]) / "rclone/rclone.conf"
            conf.read(safe_path(path), encoding="utf-8-sig")
        except (Block, OSError, KeyError, UnicodeError, configparser.Error):
            raise GmailError("CLIENT_REQUIRED") from None
        if not conf.has_section(remote) or conf[remote].get("type") != "drive":
            raise GmailError("CLIENT_REQUIRED")
        values = conf[remote]
    cid, secret = values.get("client_id"), values.get("client_secret")
    if not (isinstance(cid, str) and re.fullmatch(r"[\w.-]+\.apps\.googleusercontent\.com", cid)
            and isinstance(secret, str) and secret.strip()):
        raise GmailError("CLIENT_REQUIRED")
    return source, {"client_id": cid, "client_secret": secret}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise GmailError("REDIRECT_BLOCKED")


def _post(url, data, access=None):
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if url == SEND and access:
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + access}
        body = json.dumps(data).encode("ascii")
    elif url == TOKEN and access is None:
        body = urlencode(data).encode("ascii")
    else:
        raise GmailError("INVALID_ENDPOINT")
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("HTTP_PROXY")
    opener = build_opener(ProxyHandler({"https": proxy} if proxy else {}), _NoRedirect())
    request = Request(url, data=body, headers=headers, method="POST")
    try:
        with opener.open(request, timeout=15) as response:
            return json.loads(response.read(65536))
    except HTTPError as exc:
        with exc:
            if url == SEND:
                code = "SEND_HTTP_" + str(exc.code)
            else:
                code = "TOKEN_HTTP_" + str(exc.code)
        raise GmailError(code) from None


def _token(credentials, **grant):
    reply = _post(TOKEN, {**credentials, **grant})
    # OAuth may omit scope when the granted scope equals the request.
    if reply.get("scope", SCOPE).split() != [SCOPE]:
        raise GmailError("UNEXPECTED_SCOPE")
    return reply


class _Loopback(HTTPServer):
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        # BaseServer's default traceback can expose the authorization query.
        pass


class _Callback(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query, max_num_fields=24)
        expected = f"127.0.0.1:{self.server.server_port}"
        if (self.headers.get("Host") != expected or url.path != "/" or url.netloc
                or query.get("state") != [self.server.state]):
            self.send_error(400)
            return
        codes = query.get("code", [])
        self.server.code = codes[0] if len(codes) == 1 and "error" not in query else ""
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write("请回到 Orca Drive Bridge 命令行查看授权结果，可关闭本页。".encode())


def _consent(cid, verifier):
    with _Loopback(("127.0.0.1", 0), _Callback) as server:
        server.state = secrets.token_urlsafe(32)
        server.code = None
        redirect = f"http://127.0.0.1:{server.server_port}/"
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        params = dict(client_id=cid, redirect_uri=redirect, response_type="code", scope=SCOPE,
                      state=server.state, access_type="offline", prompt="consent",
                      include_granted_scopes="false", code_challenge_method="S256",
                      code_challenge=challenge.decode("ascii").rstrip("="))
        if not webbrowser.open(AUTH + "?" + urlencode(params)):
            raise GmailError("BROWSER_FAILED")
        deadline = time.monotonic() + 180
        while server.code is None:
            server.timeout = deadline - time.monotonic()
            if server.timeout <= 0:
                raise GmailError("AUTH_TIMEOUT")
            server.handle_request()
        if not server.code:
            raise GmailError("AUTH_DENIED")
        return server.code, redirect


def _save(path, cid, refresh):
    # Never store the client secret, authorization code or short-lived access token.
    safe_path(path, missing=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / "token.tmp"
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump({"client_hash": hashlib.sha256(cid.encode()).hexdigest(),
                       "refresh_token": refresh}, stream)
        tmp.replace(path)


def authorize(root, cfg):
    try:
        data = root / "data"
        data.mkdir(exist_ok=True)
        safe_path(data, directory=True)
        source, credentials = client(root, cfg["remote"])
        print(f"客户端来源 {source}。请在浏览器选择发信账号，仅授权 Gmail 发信。", flush=True)
        verifier = secrets.token_urlsafe(64)
        code, redirect = _consent(credentials["client_id"], verifier)
        reply = _token(credentials, grant_type="authorization_code", code=code,
                       redirect_uri=redirect, code_verifier=verifier)
        refresh = reply.get("refresh_token")
        if not isinstance(refresh, str) or not refresh.strip():
            raise GmailError("REFRESH_MISSING")
        _save(data / "gmail_token.json", credentials["client_id"], refresh)
        print(f"Gmail 授权成功。可运行 {cli_cmd()} --test-notify。")
        return True
    except GmailError as exc:
        if str(exc) == "CLIENT_REQUIRED":
            print("请将 Google 桌面应用 OAuth 客户端 JSON 放到 data/gmail_client.json 后重试。")
        print("Gmail 授权失败", str(exc))
    except Exception:
        print("Gmail 授权失败，请检查客户端文件、代理及本机回调。")
    return False


def send(root, cfg, msg):
    global last_error
    last_error = ""
    try:
        path = safe_path(root / "data/gmail_token.json", missing=True)
        if not path.exists():
            raise GmailError("AUTH_REQUIRED")
        record = json.loads(small(path))
        _, credentials = client(root, cfg["remote"])
        refresh = record.get("refresh_token")
        if (record.get("client_hash") != hashlib.sha256(credentials["client_id"].encode()).hexdigest()
                or not isinstance(refresh, str) or not refresh):
            raise GmailError("AUTH_REQUIRED")
        reply = _token(credentials, grant_type="refresh_token", refresh_token=refresh)
        access = reply.get("access_token")
        if not isinstance(access, str) or not access:
            raise GmailError("REFRESH_FAILED")
        raw = base64.urlsafe_b64encode(msg.as_bytes(policy=SMTP)).decode("ascii")
        if not _post(SEND, {"raw": raw}, access).get("id"):
            raise GmailError("SEND_UNCONFIRMED")
        return True
    except GmailError as exc:
        last_error = str(exc)
        logging.warning("Gmail %s", exc)
    except Exception:
        last_error = "SETTINGS_OR_DELIVERY_FAILED"
        logging.warning("Gmail SETTINGS_OR_DELIVERY_FAILED")
    return False
