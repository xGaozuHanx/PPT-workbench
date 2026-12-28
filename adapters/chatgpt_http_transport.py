"""Pure HTTP session & proxy transport base for ChatGPT API requests.

Layer 0/1 shared transport module decoupled from paylink / worker / workbench layers.
"""
from __future__ import annotations

import base64
import json
import time
import uuid
from typing import Any, Callable

import requests

from adapters.account_io import extract_access_token_from_session_text
from core.http_client import CurlCffiSession
from core.core_utils import (
    WIN_CHROME_ACCEPT_LANGUAGE,
    WIN_CHROME_IMPERSONATE,
    WIN_CHROME_IMPERSONATE_FALLBACKS,
    WIN_CHROME_OAI_LANGUAGE,
    WIN_CHROME_SEC_CH_UA,
    WIN_CHROME_SEC_CH_UA_MOBILE,
    WIN_CHROME_SEC_CH_UA_PLATFORM,
    WIN_CHROME_USER_AGENT,
)


def _close_http_session(session) -> None:
    close = getattr(session, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _safe_mapping_dict(value) -> dict:
    if isinstance(value, dict):
        return dict(value)
    items = getattr(value, "items", None)
    if callable(items):
        try:
            pairs = items()
            if isinstance(pairs, (list, tuple, set)) or hasattr(pairs, "__iter__"):
                return {str(k): v for k, v in pairs}
        except Exception:
            return {}
    return {}


def new_http_session() -> requests.Session:
    """Create a fresh Win Chrome-aligned curl_cffi (or requests) HTTP session."""
    if CurlCffiSession is not None:
        session = None
        candidates: list[str] = []
        for item in (WIN_CHROME_IMPERSONATE, *WIN_CHROME_IMPERSONATE_FALLBACKS):
            key = str(item or "").strip()
            if key and key not in candidates:
                candidates.append(key)
        for target in candidates:
            try:
                session = CurlCffiSession(impersonate=target)  # type: ignore[assignment]
                break
            except Exception:
                continue
        if session is None:
            session = CurlCffiSession()  # type: ignore[assignment]
    else:
        session = requests.Session()
    if hasattr(session, "trust_env"):
        session.trust_env = False
    return session


def build_chatgpt_session(
    access_token: str,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
) -> requests.Session:
    """Build an authenticated ChatGPT HTTP session with browser headers, cookies, and optional proxy."""
    token = extract_access_token_from_session_text(access_token) or str(access_token or "").strip()
    if not token:
        raise RuntimeError("当前账号没有 Access Token，请先注册并获取 Session 信息")
    storage_state = storage_state_json if isinstance(storage_state_json, dict) else {}
    if not storage_state and str(storage_state_json or "").strip():
        try:
            parsed_storage = json.loads(str(storage_state_json))
            storage_state = parsed_storage if isinstance(parsed_storage, dict) else {}
        except Exception:
            storage_state = {}
    stored_cookies = storage_state.get("cookies") if isinstance(storage_state, dict) else []
    if not isinstance(stored_cookies, list):
        stored_cookies = []
    device_id = next(
        (
            str(cookie.get("value") or "")
            for cookie in stored_cookies
            if isinstance(cookie, dict)
            and str(cookie.get("name") or "") == "oai-did"
            and "chatgpt.com" in str(cookie.get("domain") or "")
            and str(cookie.get("value") or "")
        ),
        str(uuid.uuid4()),
    )
    session = new_http_session()
    session.headers.update({
        "User-Agent": WIN_CHROME_USER_AGENT,
        "Accept": "*/*",
        "Accept-Language": WIN_CHROME_ACCEPT_LANGUAGE,
        "Authorization": f"Bearer {token}",
        "Origin": "https://chatgpt.com",
        "Referer": "https://chatgpt.com/",
        "Content-Type": "application/json",
        "oai-device-id": device_id,
        "oai-language": WIN_CHROME_OAI_LANGUAGE,
        "sec-ch-ua": WIN_CHROME_SEC_CH_UA,
        "sec-ch-ua-mobile": WIN_CHROME_SEC_CH_UA_MOBILE,
        "sec-ch-ua-platform": WIN_CHROME_SEC_CH_UA_PLATFORM,
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
    })
    now = time.time()
    for cookie in stored_cookies:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "")
        value = str(cookie.get("value") or "")
        domain = str(cookie.get("domain") or "")
        path = str(cookie.get("path") or "/") or "/"
        expires = cookie.get("expires")
        if not name or not value or not domain or "chatgpt.com" not in domain.lower():
            continue
        try:
            if expires not in (None, "", -1) and float(expires) > 0 and float(expires) <= now:
                continue
        except Exception:
            pass
        try:
            session.cookies.set(name, value, domain=domain, path=path)
        except Exception:
            continue
    if not any(
        isinstance(cookie, dict)
        and str(cookie.get("name") or "") == "oai-did"
        and "chatgpt.com" in str(cookie.get("domain") or "")
        for cookie in stored_cookies
    ):
        session.cookies.set("oai-did", device_id, domain=".chatgpt.com", path="/")
    if proxy_url:
        session.proxies.update({"http": proxy_url, "https": proxy_url})
    return session


def is_proxy_transport_failure(exc: Exception | str) -> bool:
    """Return True if an exception/error string indicates a retryable proxy or TLS transport failure."""
    text = str(exc or "").lower()
    markers = (
        "failed to connect",
        "connection refused",
        "connection reset",
        "recv failure",
        "proxy",
        "407",
        "timeout",
        "timed out",
        "10054",
        "connectionreseterror",
        "tls connect error",
        "openssl_internal",
        "curl: (35)",
        "curl: (56)",
        "connect tunnel failed",
        "502 bad gateway",
    )
    return any(marker in text for marker in markers)


def fresh_http_session(session: requests.Session, headers: dict | None = None) -> requests.Session:
    """Clone headers, proxies, cookies, and trust_env into a fresh HTTP session."""
    fresh = new_http_session()
    src_headers = _safe_mapping_dict(getattr(session, "headers", None))
    if src_headers:
        fresh.headers.update(src_headers)
    if isinstance(headers, dict) and headers:
        fresh.headers.update(headers)
    src_proxies = _safe_mapping_dict(getattr(session, "proxies", None))
    if src_proxies:
        fresh.proxies.update(src_proxies)
    src_cookies = _safe_mapping_dict(getattr(session, "cookies", None))
    if src_cookies:
        fresh.cookies.update(src_cookies)
    if hasattr(fresh, "trust_env"):
        fresh.trust_env = bool(getattr(session, "trust_env", False))
    return fresh


def session_get_with_transport_fallback(session: requests.Session, url: str, **kwargs) -> requests.Response:
    """Execute session.get and retry once on a fresh session upon proxy/TLS transport errors."""
    try:
        return session.get(url, **kwargs)
    except Exception as exc:
        if not is_proxy_transport_failure(exc):
            raise
        retry = fresh_http_session(session)
        try:
            return retry.get(url, **kwargs)
        finally:
            _close_http_session(retry)


def session_post_with_transport_fallback(session: requests.Session, url: str, **kwargs) -> requests.Response:
    """Execute session.post and retry once on a fresh session upon proxy/TLS transport errors."""
    try:
        return session.post(url, **kwargs)
    except Exception as exc:
        if not is_proxy_transport_failure(exc):
            raise
        retry = fresh_http_session(session)
        try:
            return retry.post(url, **kwargs)
        finally:
            _close_http_session(retry)


def _jwt_is_expired(token: str) -> bool:
    parts = str(token or "").split(".")
    if len(parts) < 2:
        return False
    try:
        raw = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")))
        exp = int(claims.get("exp") or 0) if isinstance(claims, dict) else 0
        return exp > 0 and exp <= int(time.time()) + 60
    except Exception:
        return False


def refresh_access_token_from_storage_state(
    current_access_token: str,
    storage_state_json: str | dict,
    proxy_url: str = "",
    *,
    timeout: int = 30,
    cookie_refresh_fallback: Callable[[str | dict, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Use saved ChatGPT cookies to fetch the latest access token via /api/auth/session."""
    if not str(storage_state_json or "").strip():
        raise RuntimeError("保存的浏览器 Session 为空")

    def _try_fallback(fallback_reason: str) -> dict[str, Any]:
        if cookie_refresh_fallback is None:
            raise RuntimeError(fallback_reason)
        refreshed = cookie_refresh_fallback(storage_state_json, proxy_url) or {}
        new_at = str(refreshed.get("access_token") or refreshed.get("accessToken") or "").strip()
        if not new_at:
            raise RuntimeError(fallback_reason)
        return {
            "access_token": new_at,
            "session_json": str(refreshed.get("session_json") or ""),
            "storage_state_json": str(refreshed.get("storage_state_json") or ""),
        }

    session = build_chatgpt_session(current_access_token, proxy_url, storage_state_json)
    try:
        session.headers.pop("Authorization", None)
        response = session_get_with_transport_fallback(
            session,
            "https://chatgpt.com/api/auth/session",
            headers={
                "Accept": "application/json",
                "Referer": "https://chatgpt.com/",
            },
            timeout=timeout,
        )
        if response.status_code >= 400:
            err_msg = f"Cookie Session 刷新 AT 失败: HTTP {response.status_code} {response.text[:240]}"
            try:
                return _try_fallback(err_msg)
            except Exception:
                raise RuntimeError(err_msg) from None
        try:
            payload = response.json() or {}
        except Exception as exc:
            raise RuntimeError(f"Cookie Session 返回不是有效 JSON: {response.text[:240]}") from exc
        access_token = str(payload.get("accessToken") or payload.get("access_token") or "").strip()
        if not access_token:
            err_msg = "Cookie Session 已失效，响应中没有 accessToken"
            try:
                return _try_fallback(err_msg)
            except Exception:
                raise RuntimeError(err_msg) from None
        if _jwt_is_expired(access_token):
            err_msg = "Cookie Session 返回的 accessToken 已过期"
            try:
                return _try_fallback(err_msg)
            except Exception:
                raise RuntimeError(err_msg) from None
        return {
            "access_token": access_token,
            "session_json": json.dumps(payload, ensure_ascii=False, indent=2),
        }
    finally:
        _close_http_session(session)


__all__ = [
    "_close_http_session",
    "build_chatgpt_session",
    "fresh_http_session",
    "is_proxy_transport_failure",
    "new_http_session",
    "refresh_access_token_from_storage_state",
    "session_get_with_transport_fallback",
    "session_post_with_transport_fallback",
]
