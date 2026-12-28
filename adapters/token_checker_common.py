"""Shared constants, headers, JWT helpers, and HTTP transport helpers for token_checker."""
from __future__ import annotations

import hashlib
import time
from datetime import datetime
from typing import Any

from core.core_utils import WIN_CHROME_ACCEPT_LANGUAGE, decode_jwt_payload

ME_URL = "https://chatgpt.com/backend-api/me"
PROMO_URL = "https://chatgpt.com/backend-api/promo_campaign/check_coupon"
V4_CHECK_URL = "https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27?timezone_offset_min=0"
DEFAULT_COUPON = "plus-1-month-free"
TEAM_COUPON = "team-1-month-free"
DEFAULT_PROMO_COUPONS = (TEAM_COUPON, DEFAULT_COUPON)
PRESET_PROMO_COUPONS: tuple[str, ...] = (
    "team-1-month-free",
    "plus-1-month-free",
    "plus-1-month-50-pct-off",
    "go-1-month-50-pct-off",
    "go-2-months-50-pct-off",
)

ME_HEADERS = {
    "Accept": "application/json",
    "Origin": "https://chatgpt.com",
    "Referer": "https://chatgpt.com/",
    "Accept-Language": WIN_CHROME_ACCEPT_LANGUAGE,
    "x-openai-target-path": "/backend-api/me",
    "x-openai-target-route": "/backend-api/me",
}
PROMO_HEADERS = {
    **ME_HEADERS,
    "x-openai-target-path": "/backend-api/promo_campaign/check_coupon",
    "x-openai-target-route": "/backend-api/promo_campaign/check_coupon",
}
V4_HEADERS = {
    **ME_HEADERS,
    "x-openai-target-path": "/backend-api/accounts/check/v4-2023-04-27",
    "x-openai-target-route": "/backend-api/accounts/check/v4-2023-04-27",
}

ELIGIBLE_STATES = {"eligible"}
OFFLINE_STATES = {"offline"}
INELIGIBLE_STATES = {
    "ineligible",
    "not_eligible",
    "redeemed",
    "already_redeemed",
    "expired",
    "unavailable",
}


def checked_at() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def token_fingerprint(access_token: str) -> str:
    return hashlib.sha256(str(access_token or "").encode("utf-8")).hexdigest()[:12]


def token_plan_type(access_token: str) -> str:
    if len(str(access_token or "").split(".")) < 3:
        return ""
    claims = decode_jwt_payload(str(access_token or ""))
    auth = claims.get("https://api.openai.com/auth")
    if not isinstance(auth, dict):
        return ""
    return str(auth.get("chatgpt_plan_type") or "").strip().lower()


def token_is_expired(access_token: str, *, leeway_seconds: int = 60, now: float | None = None) -> bool:
    token = str(access_token or "").strip()
    if not token:
        return True
    if len(token.split(".")) < 3:
        return False
    claims = decode_jwt_payload(token)
    exp = claims.get("exp")
    if exp is None:
        return False
    try:
        exp_ts = float(exp)
    except (TypeError, ValueError):
        return False
    current = float(now) if now is not None else time.time()
    return exp_ts <= current + max(0, int(leeway_seconds))


def _token_profile(access_token: str) -> dict[str, str]:
    claims = decode_jwt_payload(str(access_token or ""))
    profile = claims.get("https://api.openai.com/profile")
    if not isinstance(profile, dict):
        return {}
    return {
        "email": str(profile.get("email") or "").strip(),
        "name": str(profile.get("name") or "").strip(),
        "country": str(profile.get("country") or "").strip(),
    }


def _body(response: Any) -> dict:
    try:
        value = response.json()
        return value if isinstance(value, dict) else {}
    except Exception:
        text = str(getattr(response, "text", "") or "").strip()
        return {"message": text[:300]} if text else {}


def _message_from(body: dict, fallback: str) -> str:
    if not isinstance(body, dict):
        return fallback
    for value in (
        body.get("error") if isinstance(body.get("error"), str) else "",
        (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else "",
        body.get("message"),
        body.get("detail"),
    ):
        text = str(value or "").strip()
        if text:
            if text.startswith("<"):
                return "接口返回 HTML 页面，可能被风控或访问策略拦截"
            return text[:300]
    return fallback


def _body_has_account_deactivated(body: dict | None) -> bool:
    if not isinstance(body, dict) or not body:
        return False
    blob = str(body).lower()
    return "account_deactivated" in blob or "deleted or deactivated" in blob or "account has been deactivated" in blob


def _close_session_safely(session: Any) -> None:
    close = getattr(session, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def build_token_check_session(access_token: str, proxy_url: str = "", storage_state_json: str | dict = ""):
    from adapters.chatgpt_http_transport import build_chatgpt_session

    return build_chatgpt_session(access_token, proxy_url, storage_state_json)


def _default_getter(session, url: str, **kwargs):
    from adapters.chatgpt_http_transport import session_get_with_transport_fallback

    return session_get_with_transport_fallback(session, url, **kwargs)


def _default_requester(session, method: str, url: str, **kwargs):
    method_up = str(method or "GET").strip().upper()
    if method_up == "GET":
        return _default_getter(session, url, **kwargs)
    from adapters.chatgpt_http_transport import fresh_http_session, is_proxy_transport_failure

    try:
        return session.request(method_up, url, **kwargs)
    except Exception as exc:
        if not is_proxy_transport_failure(exc):
            raise
        retry = fresh_http_session(session)
        try:
            return retry.request(method_up, url, **kwargs)
        finally:
            _close_session_safely(retry)
