"""Bridge adapting protocol_login_core to openai-register-paylink's MailAccount & worker flows."""
from __future__ import annotations

import base64
import json
import threading
from typing import Any, Callable

from .fingerprint_store import (
    bind_account_fingerprint_alias,
    email_fingerprint_key,
    resolve_sticky_profile_dict,
)
from .http_backend import DEFAULT_BACKEND
from .protocol_login import (
    ProtocolLoginCancelled,
    ProtocolLoginError,
    account_id_from_access_token,
    extract_totp_secret,
    login_session,
    refresh_session_via_cookies,
)


def _jwt_lacks_totp_mfa(token: str) -> bool:
    """Return True only for real OpenAI JWTs whose ``amr`` list explicitly lacks TOTP MFA."""
    try:
        from core.core_utils import decode_jwt_payload

        payload = decode_jwt_payload(str(token or "").strip())
        if not isinstance(payload, dict):
            return False
        auth = payload.get("https://api.openai.com/auth")
        if not isinstance(auth, dict):
            return False
        amr = auth.get("amr")
        if not isinstance(amr, list):
            return False
        mfa_claim = payload.get("https://api.openai.com/mfa")
        if isinstance(mfa_claim, dict) and str(mfa_claim.get("required") or "").lower() == "yes":
            return False
        return "urn:openai:amr:otp_totp" not in amr
    except Exception:
        return False


def _jwt_exp_from_access_token(token: str) -> int:
    parts = str(token or "").strip().split(".")
    if len(parts) < 2:
        return 0
    try:
        raw = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")))
        return int(claims.get("exp") or 0) if isinstance(claims, dict) else 0
    except Exception:
        return 0


def _has_mailbox_otp_source(account: Any) -> bool:
    """Return True if this MailAccount can receive email OTP via mail_core.HotmailOtpReader."""
    if str(getattr(account, "mail_api_url", "") or "").strip():
        return True
    if str(getattr(account, "refresh_token", "") or "").strip() and str(getattr(account, "client_id", "") or "").strip():
        return True
    if str(getattr(account, "password", "") or "").strip():
        return True
    return False


def _is_deactivated_msg(message: str) -> bool:
    low = str(message or "").lower()
    return any(
        token in low
        for token in (
            "account_deactivated",
            "deleted or deactivated",
            "已被 openai 停用",
            "账号已停用",
        )
    )


def _is_proxy_or_network_msg(message: str) -> bool:
    low = str(message or "").lower()
    return any(
        token in low
        for token in (
            "cloudflare",
            "just a moment",
            "出口 ip 不可用",
            "出口 ip 或指纹受限",
            "timed out",
            "timeout",
            "connectionerror",
            "proxyerror",
            "ssl",
            "tls",
            "curl: (",
        )
    )


def login_account_via_protocol(
    account: Any,
    proxy_url: str = "",
    *,
    log: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    existing_storage_state_json: str | dict[str, Any] = "",
    allow_cookie_refresh: bool = True,
    http_client: str = DEFAULT_BACKEND,
    otp_timeout: int = 120,
    avoid_totp_steps: set[int] | None = None,
) -> dict[str, Any]:
    """Run pure-HTTP protocol login for a ``MailAccount`` (zero Chromium / Playwright).

    Order:
      1. If ``allow_cookie_refresh`` and ``existing_storage_state_json`` contains
         ``auth.openai.com`` session cookies, attempt silent OAuth refresh first.
      2. Otherwise (or if silent refresh expires/fails), execute full pure-HTTP
         protocol login with ``openai_password`` + optional ``openai_totp_secret``
         + lazy ``HotmailOtpReader`` email OTP fallback.

    Returns a session dict compatible with ``OpenAIRegisterPayLinkWorker.run()``:
      ``{"url": "", "access_token", "session_json", "storage_state_json", "pool_ready": True, ...}``.
    """
    from core.task_control import TaskCancelledError, check_task_cancelled

    say = log or (lambda _msg: None)
    email = str(getattr(account, "email", "") or "").strip()
    if not email:
        raise ProtocolLoginError("账号缺少邮箱地址")

    def _cancel_check() -> bool:
        return bool(stop_event is not None and stop_event.is_set())

    check_task_cancelled(stop_event)

    fp_key = email_fingerprint_key(email)
    fp_profile, device_id = resolve_sticky_profile_dict(email=email)

    def _trace(step_msg: str) -> None:
        say(f"[协议登录] {step_msg}")

    otp_reader_box: list[Any] = []

    def _fetch_email_otp(min_ts: float) -> str:
        check_task_cancelled(stop_event)
        from adapters.mail_core import HotmailOtpReader

        if not otp_reader_box:
            reader = HotmailOtpReader(
                account,
                say,
                "",
                fallback_proxy_url=proxy_url or None,
                stop_event=stop_event,
            )
            reader.connect()
            otp_reader_box.append(reader)
        # 收紧时间容差为 2s：防止在刚发新码瞬间误读 20~30 秒前旧重试留下的失效验证码
        return str(
            otp_reader_box[0].wait_for_code(
                min_ts,
                timeout=otp_timeout,
                timestamp_grace_seconds=2,
            )
            or ""
        )

    otp_provider = _fetch_email_otp if _has_mailbox_otp_source(account) else None

    try:
        # 1) Optional fast path: pure silent OAuth refresh using saved auth.openai.com cookies
        #    (completes in ~2s when session is fresh; if OpenAI requires re-auth/email-verification,
        #    fails fast without waiting for an unsent OTP and falls back to full password+OTP login)
        if allow_cookie_refresh and existing_storage_state_json:
            try:
                say("[协议登录] 检测到历史 Cookie，优先尝试纯 HTTP 静默 OAuth 换新 Token…")
                refreshed = refresh_session_via_cookies(
                    existing_storage_state_json,
                    proxy_url,
                    email=email,
                    fingerprint_profile=fp_profile,
                    trace=_trace,
                    cancel_requested=_cancel_check,
                    http_client=http_client,
                )
                access_token = str(refreshed.get("access_token") or refreshed.get("accessToken") or "").strip()
                has_saved_totp = bool(extract_totp_secret(str(getattr(account, "openai_totp_secret", "") or "").strip()))
                if access_token and has_saved_totp and _jwt_lacks_totp_mfa(access_token):
                    say("[协议登录] 静默换新返回的 Token 缺少 2FA (otp_totp) 声明，转入完整协议登录重新校验 2FA…")
                    access_token = ""
                if access_token:
                    acct_id = account_id_from_access_token(access_token)
                    if acct_id:
                        try:
                            bind_account_fingerprint_alias(fp_key, acct_id)
                        except Exception:
                            pass
                    return {
                        "url": "",
                        "access_token": access_token,
                        "token_exp": _jwt_exp_from_access_token(access_token),
                        "session_json": str(refreshed.get("session_json") or ""),
                        "storage_state_json": str(refreshed.get("storage_state_json") or ""),
                        "pool_ready": True,
                        "registration_readiness": {
                            "pool_ready": True,
                            "login_mode": "protocol_cookie_refresh",
                        },
                    }
            except ProtocolLoginCancelled:
                raise TaskCancelledError() from None
            except Exception as exc:
                check_task_cancelled(stop_event)
                say(f"[协议登录] Cookie 静默换新未通过，转入完整纯 HTTP 协议登录：{str(exc)[:180]}")

        # 2) Full pure-HTTP protocol login (password + optional TOTP + lazy email OTP)
        password = str(getattr(account, "openai_password", "") or "").strip()
        totp_raw = str(getattr(account, "openai_totp_secret", "") or "").strip()
        totp_secret = extract_totp_secret(totp_raw) if totp_raw else ""

        try:
            say(
                f"[协议登录] 开始纯 HTTP 协议登录（无浏览器 · 密码={'有' if password else '无'} · "
                f"2FA={'有' if totp_secret else '无'} · 邮箱OTP={'可用' if otp_provider else '无'}）"
            )
            res = login_session(
                email,
                password,
                totp_secret,
                proxy_url,
                device_id=device_id,
                fingerprint_profile=fp_profile,
                trace=_trace,
                cancel_requested=_cancel_check,
                http_client=http_client,
                email_otp_provider=otp_provider,
                avoid_totp_steps=avoid_totp_steps,
            )
        except ProtocolLoginCancelled:
            raise TaskCancelledError() from None
        except ProtocolLoginError as exc:
            msg = str(exc)
            if _is_deactivated_msg(msg):
                try:
                    from core.app_models import AccountFatalError

                    raise AccountFatalError(msg) from None
                except ImportError:
                    raise
            if _is_proxy_or_network_msg(msg):
                try:
                    from adapters.app_common import AUTH_NETWORK_ERROR_STATUS
                    from core.app_models import ProxyExitCheckError

                    raise ProxyExitCheckError(msg, status=AUTH_NETWORK_ERROR_STATUS) from None
                except ImportError:
                    raise
            raise
    finally:
        for reader in otp_reader_box:
            try:
                reader.close()
            except Exception:
                pass

    access_token = str(res.get("access_token") or res.get("accessToken") or "").strip()
    if not access_token:
        raise ProtocolLoginError("协议登录完成但未返回 accessToken")

    acct_id = account_id_from_access_token(access_token)
    if acct_id:
        try:
            bind_account_fingerprint_alias(fp_key, acct_id)
        except Exception:
            pass

    session_json = str(res.get("session_json") or "")
    if not session_json:
        session_json = json.dumps(
            {
                "accessToken": access_token,
                "user": res.get("user") or {},
                "account": res.get("account") or {},
                "expires": res.get("expires") or "",
                "authProvider": res.get("authProvider") or "openai",
            },
            ensure_ascii=False,
            indent=2,
        )

    return {
        "url": "",
        "access_token": access_token,
        "token_exp": _jwt_exp_from_access_token(access_token),
        "session_json": session_json,
        "storage_state_json": str(res.get("storage_state_json") or ""),
        "pool_ready": True,
        "registration_readiness": {
            "pool_ready": True,
            "login_mode": "protocol",
        },
    }
