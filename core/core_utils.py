from __future__ import annotations

"""与业务无关的小工具：取值、JWT 解码、随机串与 PKCE。"""

import base64
import hashlib
import json
import re
import secrets


WIN_CHROME_MAJOR = "146"
WIN_CHROME_IMPERSONATE = "chrome146"
WIN_CHROME_IMPERSONATE_FALLBACKS: tuple[str, ...] = (
    "chrome146",
    "chrome145",
    "chrome142",
    "chrome136",
    "chrome",
)
WIN_CHROME_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    f"Chrome/{WIN_CHROME_MAJOR}.0.0.0 Safari/537.36"
)
WIN_CHROME_SEC_CH_UA = (
    f'"Google Chrome";v="{WIN_CHROME_MAJOR}", '
    f'"Chromium";v="{WIN_CHROME_MAJOR}", '
    '"Not.A/Brand";v="24"'
)
WIN_CHROME_SEC_CH_UA_FULL_VERSION_LIST = (
    f'"Google Chrome";v="{WIN_CHROME_MAJOR}.0.0.0", '
    f'"Chromium";v="{WIN_CHROME_MAJOR}.0.0.0", '
    '"Not.A/Brand";v="24.0.0.0"'
)
WIN_CHROME_SEC_CH_UA_MOBILE = "?0"
WIN_CHROME_SEC_CH_UA_PLATFORM = '"Windows"'
WIN_CHROME_SEC_CH_UA_PLATFORM_VERSION = '"15.0.0"'
WIN_CHROME_ACCEPT_LANGUAGE = "en-US,en;q=0.9"
WIN_CHROME_OAI_LANGUAGE = "en-US"

DEFAULT_USER_AGENT = WIN_CHROME_USER_AGENT


def open_win_chrome_curl_session(
    session_cls=None,
    *,
    impersonate: str = WIN_CHROME_IMPERSONATE,
    proxy_url: str = "",
):
    """创建与 Win Chrome 146 对齐的 curl_cffi Session，并在旧版依赖下优雅降级。"""
    if session_cls is None:
        from curl_cffi.requests import Session as session_cls  # type: ignore[assignment]
    candidates: list[str] = []
    for item in (impersonate, *WIN_CHROME_IMPERSONATE_FALLBACKS):
        key = str(item or "").strip()
        if key and key not in candidates:
            candidates.append(key)
    session = None
    for target in candidates:
        try:
            session = session_cls(impersonate=target)
            break
        except Exception:
            continue
    if session is None:
        session = session_cls()
    if hasattr(session, "trust_env"):
        session.trust_env = False
    proxy = str(proxy_url or "").strip()
    if proxy and hasattr(session, "proxies"):
        try:
            session.proxies.update({"http": proxy, "https": proxy})
        except Exception:
            session.proxies = {"http": proxy, "https": proxy}
    return session


_MAIL_API_TRAILING_STATUS_RE = re.compile(
    r"((?:@|%40)(?:icloud\.com|me\.com|mac\.com))"
    r"(?:"
    r"(?:（|%EF%BC%88)(?:未接|%E6%9C%AA%E6%8E%A5)(?:）|%EF%BC%89)"
    r"|(?:\(|%28)(?:未接|%E6%9C%AA%E6%8E%A5)(?:\)|%29)"
    r")(?=[?#]|$)",
    flags=re.I,
)


def normalize_mail_api_url(value: str) -> str:
    """Remove a pasted mailbox status badge from the end of an iCloud URL."""
    text = str(value or "").strip().strip('"\'')
    return _MAIL_API_TRAILING_STATUS_RE.sub(r"\1", text)


def random_urlsafe_string(length: int) -> str:
    token = secrets.token_urlsafe(max(1, length))
    return token[:length]


def pkce_code_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def decode_jwt_payload(token: str) -> dict:
    parts = str(token or "").split(".")
    if len(parts) < 2:
        return {}
    try:
        payload = parts[1].replace("-", "+").replace("_", "/")
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.b64decode(payload).decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_nested_record(payload: dict, key: str) -> dict:
    value = payload.get(key) if isinstance(payload, dict) else None
    return value if isinstance(value, dict) else {}


def first_non_empty(*values) -> str:
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""
