from __future__ import annotations

"""邮箱收码：Outlook OAuth 刷新、代理 IMAP 与验证码提取。"""

import email as email_pkg
import imaplib
import json
import re
import socket
import ssl
import threading
import time
from datetime import datetime
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from functools import partial
import base64
from urllib.parse import unquote, urlparse
import requests
from core.app_models import MailAccount
from core.core_utils import normalize_mail_api_url
from core.task_control import TaskCancelledError, check_task_cancelled, run_cancellable, wait_for_task

IMAP_SCOPE = "https://outlook.office.com/IMAP.AccessAsUser.All offline_access"


TOKEN_ENDPOINTS = [
    # 带 IMAP scope 的端点优先：无 scope 刷新出的 token 往往没有 IMAP 权限，
    # XOAUTH2 会直接 AUTHENTICATE failed。
    {"name": "LIVE+scope", "url": "https://login.live.com/oauth20_token.srf", "scope": IMAP_SCOPE},
    {"name": "CONSUMERS", "url": "https://login.microsoftonline.com/consumers/oauth2/v2.0/token", "scope": IMAP_SCOPE},
    {"name": "COMMON", "url": "https://login.microsoftonline.com/common/oauth2/v2.0/token", "scope": IMAP_SCOPE},
    {"name": "LIVE", "url": "https://login.live.com/oauth20_token.srf", "scope": ""},
    {"name": "V1-COMMON", "url": "https://login.microsoftonline.com/common/oauth2/token", "scope": "", "resource": "https://outlook.office.com/"},
    {"name": "V1-CONSUMERS", "url": "https://login.microsoftonline.com/consumers/oauth2/token", "scope": "", "resource": "https://outlook.office.com/"},
    {"name": "CONSUMERS-noscope", "url": "https://login.microsoftonline.com/consumers/oauth2/v2.0/token", "scope": ""},
    {"name": "COMMON-noscope", "url": "https://login.microsoftonline.com/common/oauth2/v2.0/token", "scope": ""},
]


def decode_header_text(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return str(value)


def html_to_text(value: str) -> str:
    text = re.sub(r"<script[\s\S]*?</script>", " ", value, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return unescape(re.sub(r"\s+", " ", text))


def extract_message_text(msg) -> str:
    parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            if content_type not in ("text/plain", "text/html"):
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, errors="replace")
            except LookupError:
                text = payload.decode("utf-8", errors="replace")
            parts.append(html_to_text(text) if content_type == "text/html" else text)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, errors="replace")
            except LookupError:
                text = payload.decode("utf-8", errors="replace")
            parts.append(html_to_text(text) if msg.get_content_type() == "text/html" else text)
    return "\n".join(parts)


def extract_openai_code(text: str) -> str:
    normalized = re.sub(r"\s+", " ", text or " ")
    patterns = [
        r"(?:OpenAI|ChatGPT|verification|verify|code|验证码|登录码)[^\d]{0,100}(\d{6})",
        r"\b(\d{6})\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, normalized, flags=re.I)
        if match:
            return match.group(1)
    return ""


def parse_mail_api_timestamp(value) -> float:
    """Parse timestamps returned by mailbox URL APIs, including the iCloud HTML page."""
    if isinstance(value, (int, float)):
        timestamp = float(value)
        return timestamp / 1000 if timestamp > 10_000_000_000 else timestamp
    text = str(value or "").strip()
    if not text:
        return 0.0
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        timestamp = float(text)
        return timestamp / 1000 if timestamp > 10_000_000_000 else timestamp
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError:
        pass
    try:
        return parsedate_to_datetime(text).timestamp()
    except (TypeError, ValueError):
        return 0.0


def is_loopback_mail_api_url(value: str) -> bool:
    """Local mailbox bridges must stay local even when registration traffic uses a proxy."""
    try:
        parsed = urlparse(str(value or ""))
        return str(parsed.hostname or "").casefold() in {"127.0.0.1", "localhost", "::1"}
    except Exception:
        return False


def _mail_api_html_class_text(fragment: str, class_name: str) -> str:
    class_pattern = re.escape(class_name)
    pattern = re.compile(
        rf'<(?P<tag>[a-z][\w:-]*)\b[^>]*\bclass\s*=\s*(?P<quote>["\'])'
        rf'[^"\']*\b{class_pattern}\b[^"\']*(?P=quote)[^>]*>'
        rf'(?P<body>[\s\S]*?)</(?P=tag)\s*>',
        flags=re.I,
    )
    match = pattern.search(fragment)
    return html_to_text(match.group("body")).strip() if match else ""


def _mail_api_json_messages(data) -> list[dict]:
    container = data
    for _ in range(3):
        if isinstance(container, list):
            break
        if not isinstance(container, dict):
            return []
        nested = next(
            (container.get(key) for key in ("messages", "emails", "items", "data", "result") if container.get(key) is not None),
            None,
        )
        if nested is None:
            container = [container]
            break
        container = nested
    if isinstance(container, dict):
        container = [container]
    if not isinstance(container, list):
        return []

    messages: list[dict] = []
    for item in container:
        if not isinstance(item, dict):
            continue
        body = item.get("body_preview", item.get("body", item.get("content", item.get("html", item.get("text", "")))))
        if isinstance(body, dict):
            body = body.get("content", body.get("text", body.get("html", "")))
        sender = item.get("sender", item.get("from", item.get("from_address", "")))
        if isinstance(sender, dict):
            sender = sender.get("address", sender.get("email", sender.get("name", "")))
            if not sender and isinstance(item.get("from"), dict):
                email_address = item["from"].get("emailAddress", {})
                if isinstance(email_address, dict):
                    sender = email_address.get("address", email_address.get("name", ""))
        messages.append({
            "id": str(item.get("id", item.get("message_id", item.get("uid", ""))) or ""),
            "subject": html_to_text(str(item.get("subject", item.get("title", "")) or "")),
            "sender": html_to_text(str(sender or "")),
            "body": html_to_text(str(body or "")),
            "date": item.get(
                "timestamp",
                item.get("date", item.get("received_at", item.get("receivedDateTime", item.get("created_at", "")))),
            ),
        })
    return messages


class _ICloudCardHtmlParser(HTMLParser):
    """Parse the div.card mailbox pages used by icloud-api.top."""

    FIELD_CLASSES = {"fr": "sender", "su": "subject", "dt": "date", "bd": "body"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.messages: list[dict] = []
        self._card: dict[str, list[str]] | None = None
        self._div_depth = 0
        self._tag_depths: dict[str, int] = {}
        self._field = ""
        self._field_tag = ""
        self._field_tag_depth = 0
        self._ignored_tags: dict[str, int] = {}

    @staticmethod
    def _classes(attrs) -> set[str]:
        value = next((str(value or "") for name, value in attrs if str(name).lower() == "class"), "")
        return {part.strip().lower() for part in value.split() if part.strip()}

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = str(tag or "").lower()
        classes = self._classes(attrs)
        if self._card is None:
            if tag == "div" and "card" in classes:
                self._card = {"sender": [], "subject": [], "date": [], "body": []}
                self._div_depth = 1
                self._tag_depths = {"div": 1}
            return

        self._tag_depths[tag] = self._tag_depths.get(tag, 0) + 1
        if tag == "div":
            self._div_depth += 1
        if tag in {"style", "script"}:
            self._ignored_tags[tag] = self._ignored_tags.get(tag, 0) + 1

        field = next((self.FIELD_CLASSES[name] for name in classes if name in self.FIELD_CLASSES), "")
        if field:
            self._field = field
            self._field_tag = tag
            self._field_tag_depth = self._tag_depths[tag]

    def handle_startendtag(self, tag: str, attrs) -> None:
        # Void elements such as <br/> do not affect card or field nesting.
        return

    def handle_data(self, data: str) -> None:
        if self._card is None or not self._field or any(self._ignored_tags.values()):
            return
        value = str(data or "")
        if value:
            self._card[self._field].append(value)

    def handle_endtag(self, tag: str) -> None:
        if self._card is None:
            return
        tag = str(tag or "").lower()
        current_tag_depth = self._tag_depths.get(tag, 0)
        if self._field and tag == self._field_tag and current_tag_depth == self._field_tag_depth:
            self._field = ""
            self._field_tag = ""
            self._field_tag_depth = 0
        if tag in self._ignored_tags:
            self._ignored_tags[tag] = max(0, self._ignored_tags[tag] - 1)

        if tag == "div":
            if self._div_depth == 1:
                self._finish_card()
                return
            self._div_depth = max(0, self._div_depth - 1)
        if current_tag_depth <= 1:
            self._tag_depths.pop(tag, None)
        else:
            self._tag_depths[tag] = current_tag_depth - 1

    def close(self) -> None:
        super().close()
        if self._card is not None:
            self._finish_card()

    def _finish_card(self) -> None:
        if self._card is None:
            return
        message = {
            key: re.sub(r"\s+", " ", unescape(" ".join(parts))).strip()
            for key, parts in self._card.items()
        }
        message["id"] = f"card:{len(self.messages)}:{message['date']}:{message['subject']}"
        self.messages.append(message)
        self._card = None
        self._div_depth = 0
        self._tag_depths = {}
        self._field = ""
        self._field_tag = ""
        self._field_tag_depth = 0
        self._ignored_tags = {}


def parse_mail_api_messages(payload: str) -> list[dict]:
    """Normalize JSON mailbox APIs and the mail-card HTML returned by iCloud links."""
    text = str(payload or "")
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        data = None
    if data is not None:
        return _mail_api_json_messages(data)

    cards = re.findall(
        r'<article\b[^>]*\bclass\s*=\s*["\'][^"\']*\bmail-card\b[^"\']*["\'][^>]*>([\s\S]*?)</article\s*>',
        text,
        flags=re.I,
    )
    messages: list[dict] = []
    for index, card in enumerate(cards):
        subject = _mail_api_html_class_text(card, "subject")
        date = _mail_api_html_class_text(card, "date")
        sender = _mail_api_html_class_text(card, "meta")
        body = _mail_api_html_class_text(card, "body")
        messages.append({
            "id": f"html:{index}:{date}:{subject}",
            "subject": subject,
            "sender": sender,
            "body": body,
            "date": date,
        })
    if messages:
        return messages

    parser = _ICloudCardHtmlParser()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        return []
    return parser.messages


def refresh_hotmail_access_token(account: MailAccount, log, proxy_url: str = "", stop_event=None) -> str:
    errors: list[str] = []
    for endpoint in TOKEN_ENDPOINTS:
        check_task_cancelled(stop_event)
        data = {
            "client_id": account.client_id,
            "grant_type": "refresh_token",
            "refresh_token": account.refresh_token,
        }
        if endpoint.get("scope"):
            data["scope"] = endpoint["scope"]
        if endpoint.get("resource"):
            data["resource"] = endpoint["resource"]
        try:
            log(f"尝试邮箱 Token 端点 {endpoint['name']}")
            resp = run_cancellable(partial(requests.post,
                endpoint["url"],
                data=data,
                headers={"Accept": "application/json"},
                timeout=10,
                proxies={"http": proxy_url, "https": proxy_url} if proxy_url else None,
            ), stop_event)
            check_task_cancelled(stop_event)
            payload = resp.json() if resp.text else {}
            if resp.ok and payload.get("access_token"):
                log(f"邮箱 Token 端点 {endpoint['name']} 成功")
                check_task_cancelled(stop_event)
                return str(payload["access_token"])
            msg = payload.get("error_description") or payload.get("error") or f"HTTP {resp.status_code}"
            errors.append(f"{endpoint['name']}: {msg}")
            log(f"邮箱 Token 端点 {endpoint['name']} 失败: {msg}")
        except TaskCancelledError:
            raise
        except Exception as exc:
            check_task_cancelled(stop_event)
            errors.append(f"{endpoint['name']}: {exc}")
            log(f"邮箱 Token 端点 {endpoint['name']} 异常: {exc}")
    check_task_cancelled(stop_event)
    raise RuntimeError("所有邮箱 Token 端点均失败 -> " + " | ".join(errors))


def _run_imap_io(callback, stop_event, connection=None):
    """Run one IMAP operation; retire cancelled connections after that operation ends."""
    if stop_event is None:
        return callback()
    operation_lock = threading.Lock()
    resource = [connection]

    def invoke():
        with operation_lock:
            check_task_cancelled(stop_event)
            result = callback()
            if connection is None:
                resource[0] = result
            return result

    try:
        return run_cancellable(invoke, stop_event)
    except TaskCancelledError:
        def retire():
            # Never issue logout/close concurrently with an in-flight IMAP command.
            # Its socket retains the original timeout while the caller stops waiting.
            with operation_lock:
                if resource[0] is not None:
                    try:
                        resource[0].shutdown()
                    except Exception:
                        pass

        threading.Thread(target=retire, daemon=True).start()
        raise


class ProxiedIMAP4SSL(imaplib.IMAP4_SSL):
    def __init__(self, host: str, port: int, proxied_socket: socket.socket, timeout: float | None = None):
        self._proxied_socket = proxied_socket
        super().__init__(host=host, port=port, timeout=timeout)

    def open(self, host: str = "", port: int = 0, timeout: float | None = None):
        self.host = host
        self.port = port
        self.sock = self._proxied_socket
        self.file = self.sock.makefile("rb")


class HotmailOtpReader:
    def __init__(
        self,
        account: MailAccount,
        log,
        proxy_url: str = "",
        fallback_proxy_url: str = "",
        stop_event=None,
    ):
        self.account = account
        self.log = log
        self.proxy_url = proxy_url
        self.stop_event = stop_event
        self.fallback_proxy_url = str(fallback_proxy_url or "").strip()
        self.seen: set[str] = set()
        self.imap: imaplib.IMAP4_SSL | None = None
        self._use_sms_url = False  # 是否使用接码链接
        self._use_mail_api_url = False

    def connect(self) -> None:
        check_task_cancelled(self.stop_event)
        mail_api_url = normalize_mail_api_url(getattr(self.account, "mail_api_url", ""))
        if mail_api_url:
            self.account.mail_api_url = mail_api_url
            if is_loopback_mail_api_url(mail_api_url):
                self.log(f"使用本机邮件 API 获取验证码: {self.account.email}")
            else:
                self.log(f"使用邮件链接获取验证码: {self.account.email}")
            self._use_mail_api_url = True
            check_task_cancelled(self.stop_event)
            return

        # 如果有接码链接，优先使用接码链接
        if self.account.auth_phone_sms_url:
            self.log(f"使用接码链接获取验证码: {self.account.email}")
            self._use_sms_url = True
            check_task_cancelled(self.stop_event)
            return

        self.log(f"正在连接邮箱取码: {self.account.email}")
        if self.stop_event is None:
            access_token = refresh_hotmail_access_token(self.account, self.log, self.proxy_url)
        else:
            access_token = refresh_hotmail_access_token(self.account, self.log, self.proxy_url, self.stop_event)
        check_task_cancelled(self.stop_event)
        auth_string = f"user={self.account.email}\x01auth=Bearer {access_token}\x01\x01"
        if self.proxy_url:
            self.imap = _run_imap_io(partial(self._connect_imap_via_proxy, self.proxy_url), self.stop_event)
        else:
            self.log("正在连接 Outlook IMAP: outlook.office365.com:993")
            self.imap = _run_imap_io(partial(imaplib.IMAP4_SSL, "outlook.office365.com", 993, timeout=20), self.stop_event)
            try:
                self.imap.sock.settimeout(20)
            except TaskCancelledError:
                raise
            except Exception:
                check_task_cancelled(self.stop_event)
        self.log("正在进行邮箱 XOAUTH2 认证")
        self._imap_call("authenticate", "XOAUTH2", lambda _: auth_string.encode("utf-8"))
        try:
            self.imap.sock.settimeout(30)
        except TaskCancelledError:
            raise
        except Exception:
            check_task_cancelled(self.stop_event)
        self.log("邮箱 IMAP 已连接，准备自动收 OpenAI 验证码")
        check_task_cancelled(self.stop_event)

    def _imap_call(self, method: str, *args, **kwargs):
        connection = self.imap
        assert connection is not None
        try:
            return _run_imap_io(partial(getattr(connection, method), *args, **kwargs), self.stop_event, connection)
        except TaskCancelledError:
            if self.imap is connection:
                self.imap = None
            raise

    def _connect_imap_via_proxy(self, proxy_url: str) -> imaplib.IMAP4_SSL:
        check_task_cancelled(self.stop_event)
        parsed = urlparse(proxy_url)
        if parsed.scheme != "http" or not parsed.hostname:
            raise RuntimeError(f"IMAP 代理只支持 HTTP CONNECT: {proxy_url}")
        proxy_port = parsed.port or 80
        raw = socket.create_connection((parsed.hostname, proxy_port), timeout=30)
        target = "outlook.office365.com:993"
        request = [f"CONNECT {target} HTTP/1.1", f"Host: {target}", "Proxy-Connection: keep-alive"]
        if parsed.username:
            token = base64.b64encode(f"{unquote(parsed.username)}:{unquote(parsed.password or '')}".encode("utf-8")).decode("ascii")
            request.append(f"Proxy-Authorization: Basic {token}")
        try:
            check_task_cancelled(self.stop_event)
            raw.sendall(("\r\n".join(request) + "\r\n\r\n").encode("latin1"))
            response = b""
            while b"\r\n\r\n" not in response and len(response) < 65536:
                check_task_cancelled(self.stop_event)
                chunk = raw.recv(4096)
                if not chunk:
                    break
                response += chunk
            check_task_cancelled(self.stop_event)
            status = response.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
            if " 200 " not in f" {status} ":
                raise RuntimeError(f"IMAP 代理 CONNECT 失败: {status}")
            raw = ssl.create_default_context().wrap_socket(raw, server_hostname="outlook.office365.com")
            check_task_cancelled(self.stop_event)
            try:
                raw.settimeout(20)
            except TaskCancelledError:
                raise
            except Exception:
                check_task_cancelled(self.stop_event)
            return ProxiedIMAP4SSL("outlook.office365.com", 993, raw, timeout=20)
        except BaseException:
            try:
                raw.close()
            except Exception:
                pass
            raise

    def close(self) -> None:
        if self.imap:
            connection = self.imap
            try:
                if self.stop_event is not None and self.stop_event.is_set():
                    connection.shutdown()
                else:
                    self._imap_call("logout")
            except TaskCancelledError:
                # _imap_call has transferred cleanup to the operation's owner.
                pass
            except Exception:
                pass
            self.imap = None

    def wait_for_code(
        self,
        min_timestamp: float,
        timeout: int = 180,
        timestamp_grace_seconds: float = 30,
    ) -> str:
        check_task_cancelled(self.stop_event)
        if self._use_mail_api_url and getattr(self.account, "mail_api_url", ""):
            code = self._wait_for_mail_api_url_code(
                min_timestamp,
                timeout,
                timestamp_grace_seconds=timestamp_grace_seconds,
            )
            check_task_cancelled(self.stop_event)
            return code

        # 如果使用接码链接模式
        if self._use_sms_url and self.account.auth_phone_sms_url:
            code = self._wait_for_sms_url_code(timeout)
            check_task_cancelled(self.stop_event)
            return code

        # IMAP 模式
        if not self.imap:
            try:
                self.connect()
                check_task_cancelled(self.stop_event)
                if self._use_mail_api_url or self._use_sms_url:
                    return self.wait_for_code(min_timestamp, timeout, timestamp_grace_seconds)
            except TaskCancelledError:
                raise
            except Exception as exc:
                check_task_cancelled(self.stop_event)
                # 连接/认证失败：清掉死连接，下一次重试时能真正重建 IMAP
                try:
                    if self.imap:
                        self._imap_call("logout")
                except TaskCancelledError:
                    raise
                except Exception:
                    pass
                self.imap = None
                self.log(f"邮箱取码连接失败: {exc}")
                raise
        assert self.imap is not None
        started = time.time()
        last_notice = 0.0
        folders = ["INBOX", "Junk", "Junk Email"]
        while time.time() - started < timeout:
            check_task_cancelled(self.stop_event)
            for folder in folders:
                check_task_cancelled(self.stop_event)
                code = self._scan_folder(folder, min_timestamp, timestamp_grace_seconds)
                if code:
                    check_task_cancelled(self.stop_event)
                    return code
            if time.time() - last_notice >= 20:
                remain = max(0, int(timeout - (time.time() - started)))
                self.log(f"仍在等待 OpenAI 新验证码邮件，剩余约 {remain}s")
                last_notice = time.time()
            wait_for_task(self.stop_event, 5)
        check_task_cancelled(self.stop_event)
        raise TimeoutError("等待 OpenAI 邮箱验证码超时")

    def _wait_for_mail_api_url_code(
        self,
        min_timestamp: float,
        timeout: int = 180,
        check_interval: float = 5,
        timestamp_grace_seconds: float = 30,
    ) -> str:
        check_task_cancelled(self.stop_event)
        mail_api_url = normalize_mail_api_url(getattr(self.account, "mail_api_url", ""))
        if not mail_api_url:
            raise RuntimeError("没有配置 iCloud 邮件链接")

        local_bridge = is_loopback_mail_api_url(mail_api_url)
        primary_proxies = {"http": self.proxy_url, "https": self.proxy_url} if self.proxy_url and not local_bridge else None
        if local_bridge and self.proxy_url:
            self.log("本机邮箱桥接服务直连读取，跳过注册代理")
        routes = [("configured", primary_proxies)]
        if not local_bridge and self.fallback_proxy_url and self.fallback_proxy_url != self.proxy_url:
            routes.append((
                "fallback",
                {"http": self.fallback_proxy_url, "https": self.fallback_proxy_url},
            ))
        deadline = time.time() + timeout
        # 本机桥接服务是 127.0.0.1 上的廉价 GET，把轮询粒度收紧到 0.6s，
        # 让验证码到达后被发现的延迟从 ~2s 降到 <1s。
        eff_interval = min(float(check_interval), 0.6) if local_bridge else float(check_interval)
        last_notice = 0.0
        last_error = ""

        while time.time() < deadline:
            check_task_cancelled(self.stop_event)
            response = None
            for route_index, (route_name, route_proxies) in enumerate(routes):
                check_task_cancelled(self.stop_event)
                try:
                    route_budget = 3 if local_bridge else 9
                    request_timeout = max(1, min(route_budget, int(deadline - time.time()) or 1))
                    response = run_cancellable(partial(requests.get,
                        mail_api_url,
                        headers={"Accept": "application/json, text/html;q=0.9, */*;q=0.8"},
                        timeout=request_timeout,
                        proxies=route_proxies,
                    ), self.stop_event)
                    check_task_cancelled(self.stop_event)
                    response.raise_for_status()
                    break
                except requests.RequestException as exc:
                    check_task_cancelled(self.stop_event)
                    last_error = str(exc)
                    response = None
                    has_fallback = route_index + 1 < len(routes) and time.time() < deadline
                    if has_fallback:
                        self.log(f"iCloud 邮件链接直连异常，改用注册代理重试: {exc}")
                    else:
                        self.log(f"请求 iCloud 邮件链接异常: {exc}")

            if response is not None:
                messages = parse_mail_api_messages(response.text)
                messages.sort(key=lambda item: parse_mail_api_timestamp(item.get("date")), reverse=True)
                for message in messages:
                    check_task_cancelled(self.stop_event)
                    message_key = str(message.get("id") or "").strip() or "|".join(
                        str(message.get(key) or "") for key in ("date", "subject", "sender")
                    )
                    seen_key = f"mail-api:{message_key}"
                    if seen_key in self.seen:
                        continue
                    message_timestamp = parse_mail_api_timestamp(message.get("date"))
                    if message_timestamp and message_timestamp + timestamp_grace_seconds < min_timestamp:
                        continue
                    haystack = "\n".join(
                        str(message.get(key) or "") for key in ("subject", "sender", "body")
                    )
                    if not re.search(r"openai|chatgpt", haystack, flags=re.I):
                        continue
                    code = extract_openai_code(haystack)
                    if code:
                        check_task_cancelled(self.stop_event)
                        self.seen.add(seen_key)
                        self.log(f"收到 iCloud 邮箱验证码: {code}")
                        check_task_cancelled(self.stop_event)
                        return code
                last_error = ""

            if time.time() - last_notice >= 20:
                remain = max(0, int(deadline - time.time()))
                self.log(f"仍在等待 iCloud 新验证码邮件，剩余约 {remain}s")
                last_notice = time.time()
            wait_for_task(self.stop_event, max(0, min(eff_interval, deadline - time.time())))

        check_task_cancelled(self.stop_event)
        detail = f": {last_error}" if last_error else ""
        raise TimeoutError(f"等待 iCloud 邮箱验证码超时{detail}")

    def _select_folder(self, folder: str) -> bool:
        check_task_cancelled(self.stop_event)
        assert self.imap is not None
        for name in (folder, f'"{folder}"'):
            try:
                status, _ = self._imap_call("select", name, readonly=True)
                check_task_cancelled(self.stop_event)
                if status == "OK":
                    return True
            except TaskCancelledError:
                raise
            except Exception:
                check_task_cancelled(self.stop_event)
                continue
        return False

    def _wait_for_sms_url_code(self, timeout: int = 180) -> str:
        """通过接码链接获取验证码"""
        check_task_cancelled(self.stop_event)
        sms_url = self.account.auth_phone_sms_url
        if not sms_url:
            raise RuntimeError("没有配置接码链接")

        self.log(f"等待接码链接验证码...")

        # 获取代理配置
        proxies = None
        if self.proxy_url:
            proxies = {"http": self.proxy_url, "https": self.proxy_url}
            self.log(f"接码链接使用代理: {self.proxy_url}")

        started = time.time()
        deadline = started + timeout
        last_notice = 0.0

        while time.time() < deadline:
            check_task_cancelled(self.stop_event)
            try:
                request_timeout = max(1, min(20, int(deadline - time.time())))
                response = run_cancellable(partial(requests.get, sms_url, timeout=request_timeout, proxies=proxies), self.stop_event)
                check_task_cancelled(self.stop_event)
                text = response.text.strip()

                # 调试：显示返回内容
                if len(text) < 200:
                    self.log(f"接码链接返回: {text}")
                else:
                    self.log(f"接码链接返回: {text[:200]}...")

                # 尝试提取验证码
                code = self._extract_code_from_text(text)
                if code:
                    self.log(f"收到验证码: {code}")
                    check_task_cancelled(self.stop_event)
                    return code

            except TaskCancelledError:
                raise
            except Exception as exc:
                check_task_cancelled(self.stop_event)
                self.log(f"请求接码链接异常: {exc}")

            # 定期输出等待提示
            if time.time() - last_notice >= 20:
                remain = max(0, int(deadline - time.time()))
                self.log(f"仍在等待验证码，剩余约 {remain}s")
                last_notice = time.time()

            wait_for_task(self.stop_event, 5)

        check_task_cancelled(self.stop_event)
        raise TimeoutError("等待接码链接验证码超时")

    def _extract_code_from_text(self, text: str) -> str | None:
        """从文本中提取验证码"""
        patterns = [
            r"(?:OpenAI|ChatGPT|verification|verify|code|验证码|登录码)[^\d]{0,100}(\d{6})",
            r"验证码[^\d]{0,20}(\d{6})",
            r"code[:\s]+(\d{6})",
            r"(\d{6})\s*(?:is your|验证码|verification)",
            r">(\d{6})<",
            r"\b(\d{6})\b",
        ]
        for pattern in patterns:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                return match.group(1)
        return None

    def _select_folder_count(self, folder: str) -> int:
        check_task_cancelled(self.stop_event)
        assert self.imap is not None
        for name in (folder, f'"{folder}"'):
            try:
                status, data = self._imap_call("select", name, readonly=True)
                check_task_cancelled(self.stop_event)
                if status != "OK":
                    continue
                if data and data[0]:
                    return int(data[0])
                return 0
            except TaskCancelledError:
                raise
            except Exception:
                check_task_cancelled(self.stop_event)
                continue
        return -1

    def _scan_folder(self, folder: str, min_timestamp: float, timestamp_grace_seconds: float = 30) -> str:
        check_task_cancelled(self.stop_event)
        assert self.imap is not None
        if not self._select_folder(folder):
            return ""
        status, data = self._imap_call("search", None, "ALL")
        check_task_cancelled(self.stop_event)
        if status != "OK" or not data or not data[0]:
            return ""
        ids = data[0].split()[-30:]
        for msg_id in reversed(ids):
            check_task_cancelled(self.stop_event)
            key = f"{folder}:{msg_id.decode(errors='ignore')}"
            if key in self.seen:
                continue
            status, msg_data = self._imap_call("fetch", msg_id, "(RFC822)")
            check_task_cancelled(self.stop_event)
            if status != "OK" or not msg_data:
                continue
            raw = next((item[1] for item in msg_data if isinstance(item, tuple)), None)
            if not raw:
                continue
            msg = email_pkg.message_from_bytes(raw)
            date_header = msg.get("Date")
            try:
                mail_time = parsedate_to_datetime(date_header).timestamp() if date_header else time.time()
            except TaskCancelledError:
                raise
            except Exception:
                check_task_cancelled(self.stop_event)
                mail_time = time.time()
            if mail_time + timestamp_grace_seconds < min_timestamp:
                continue
            subject = decode_header_text(msg.get("Subject"))
            from_addr = decode_header_text(msg.get("From"))
            body = extract_message_text(msg)
            haystack = f"{subject}\n{from_addr}\n{body}"
            if not re.search(r"openai|chatgpt", haystack, flags=re.I):
                continue
            self.seen.add(key)
            code = extract_openai_code(haystack)
            if code:
                self.log(f"收到 OpenAI 验证码: {code}")
                check_task_cancelled(self.stop_event)
                return code
        return ""
