"""Pure-HTTP OpenAI password setup/reset via OAuth + email OTP (zero Playwright / zero Tkinter).

Verified live flow:
  1. ``GET https://chatgpt.com/auth/login`` + ``GET /api/auth/csrf``
     + ``POST /api/auth/signin/openai`` -> ``GET https://auth.openai.com/oauth/authorize?...``
     to obtain a fresh ``oai-client-auth-session`` and ``oai-did``.
  2. If auth landing has not bound email context yet, ``POST /api/accounts/authorize/continue``.
  3. Warm ``GET /reset-password`` and trigger ``POST /api/accounts/password/send-otp``.
  4. Poll the 6-digit verification code via ``HotmailOtpReader`` (supports mailbox API URL,
     IMAP, and OAuth2 mailboxes) and submit ``POST /api/accounts/email-otp/validate``.
  5. Complete optional TOTP MFA challenge when required by OpenAI.
  6. Warm ``/reset-password/new-password`` and submit
     ``POST /api/accounts/password/reset`` with ``{"password": new_password}``.
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from typing import Any, Callable
from urllib.parse import urlencode

from adapters.mail_core import HotmailOtpReader
from core.app_models import MailAccount
from core.task_control import TaskCancelledError, check_task_cancelled
from engines.protocol_login_core.http_backend import DEFAULT_BACKEND
from engines.protocol_login_core.protocol_login import (
    AUTH,
    CHATGPT,
    DEFAULT_LOGIN_RETRY_COUNT,
    DEFAULT_STEP_TIMEOUT,
    ProtocolLoginCancelled,
    _api_headers,
    _complete_totp_challenge,
    _cookie,
    _get_with_retry,
    _json,
    _lang_pair,
    _mfa_challenge,
    _nav_headers,
    _seed_device_cookie,
    create_login_session,
    export_storage_state_json,
    extract_totp_secret,
)

from .security import ProtocolSecurityError, _close_quiet, _resolve_fp


class ProtocolPasswordError(ProtocolSecurityError):
    """Raised when pure-HTTP password setup/reset fails."""


def _is_retryable_auth_reset_status(status_code: int, text: str) -> bool:
    if status_code in (0, 403, 409, 429, 500, 502, 503, 504):
        return True
    low = str(text or "").lower()
    return "invalid_state" in low or "session is no longer valid" in low or "try again" in low


def set_password_via_protocol(
    account: MailAccount,
    *,
    new_password: str,
    proxy_url: str = "",
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    otp_timeout: int = 120,
    retry_count: int = DEFAULT_LOGIN_RETRY_COUNT,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    http_client: str = DEFAULT_BACKEND,
    session_factory: Callable[..., Any] | None = None,
    otp_reader_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Set or reset an OpenAI account password purely via HTTP OAuth + email OTP.

    Plaintext password is never written to logs or returned in ``message``.
    """
    say = log or (lambda _m: None)
    email = str(getattr(account, "email", "") or "").strip()
    pw = str(new_password or "")
    if not email or "@" not in email:
        raise ProtocolPasswordError("缺少有效的账号邮箱，无法执行纯 HTTP 改密")
    if len(pw) < 12:
        raise ProtocolPasswordError("新密码至少 12 位")

    eff_timeout = max(10.0, float(step_timeout or DEFAULT_STEP_TIMEOUT))
    eff_otp_timeout = max(30, min(300, int(otp_timeout or 120)))
    max_rounds = max(1, min(4, int(retry_count or 0) + 1))
    fp_profile, sticky_did = _resolve_fp(email, proxy_url)
    accept_lang, _oai_lang = _lang_pair(fp_profile)
    raw_totp = str(getattr(account, "openai_totp_secret", "") or "").strip()
    totp_secret = extract_totp_secret(raw_totp) or raw_totp

    last_err = ""
    for attempt in range(1, max_rounds + 1):
        check_task_cancelled(stop_event)
        did = sticky_did or str(uuid.uuid4())
        if session_factory is not None:
            http = session_factory(proxy_url, device_id=did, fingerprint_profile=fp_profile)
        else:
            http = create_login_session(
                proxy_url,
                device_id=did,
                fingerprint_profile=fp_profile,
                http_client=http_client,
            )
        ua = str(getattr(http, "headers", {}).get("user-agent") or "").strip() or (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
        )
        try:
            say(f"[协议改密] 第 {attempt}/{max_rounds} 次发起纯 HTTP 密码重置会话（密码内容不写入日志）")
            _get_with_retry(
                http,
                f"{CHATGPT}/auth/login",
                headers=_nav_headers(ua, CHATGPT + "/", "same-origin", lang=accept_lang),
                timeout=eff_timeout,
                retries=1,
            )
            check_task_cancelled(stop_event)
            r_csrf = _get_with_retry(
                http,
                f"{CHATGPT}/api/auth/csrf",
                headers=_api_headers(ua, f"{CHATGPT}/auth/login", did, json_body=False, lang=accept_lang, origin=CHATGPT),
                timeout=eff_timeout,
                retries=1,
            )
            csrf = str((_json(r_csrf) or {}).get("csrfToken") or "").strip()
            if not csrf:
                st = int(getattr(r_csrf, "status_code", 0) or 0)
                last_err = f"获取 CSRF Token 失败 (HTTP {st})"
                if attempt < max_rounds and _is_retryable_auth_reset_status(st, ""):
                    time.sleep(1.5)
                    continue
                raise ProtocolPasswordError(last_err)

            signin_url = f"{CHATGPT}/api/auth/signin/openai?" + urlencode(
                {
                    "prompt": "login",
                    "ext-oai-did": did,
                    "auth_session_logging_id": str(uuid.uuid4()),
                    "screen_hint": "login",
                    "login_hint": email,
                }
            )
            form_headers = {
                "user-agent": ua,
                "accept": "*/*",
                "accept-language": accept_lang,
                "content-type": "application/x-www-form-urlencoded",
                "origin": CHATGPT,
                "referer": f"{CHATGPT}/auth/login",
            }
            r_signin = http.post(
                signin_url,
                data={"csrfToken": csrf, "callbackUrl": f"{CHATGPT}/", "json": "true"},
                headers=form_headers,
                timeout=eff_timeout,
            )
            st_si = int(getattr(r_signin, "status_code", 0) or 0)
            auth_url = str(
                (_json(r_signin) or {}).get("url")
                or getattr(r_signin, "headers", {}).get("Location")
                or getattr(r_signin, "headers", {}).get("location")
                or ""
            ).strip()
            if not auth_url:
                body_txt = str(getattr(r_signin, "text", "") or "")[:200]
                last_err = f"获取 OpenAI 授权地址失败 (HTTP {st_si})"
                if attempt < max_rounds and _is_retryable_auth_reset_status(st_si, body_txt):
                    time.sleep(1.5)
                    continue
                raise ProtocolPasswordError(last_err)

            check_task_cancelled(stop_event)
            r_auth = _get_with_retry(
                http,
                auth_url,
                headers=_nav_headers(ua, CHATGPT + "/", "cross-site", lang=accept_lang),
                allow_redirects=True,
                timeout=eff_timeout,
                retries=1,
            )
            st_auth = int(getattr(r_auth, "status_code", 0) or 0)
            cur_url = str(getattr(r_auth, "url", "") or auth_url)
            if st_auth >= 400:
                body_txt = str(getattr(r_auth, "text", "") or "")[:200]
                last_err = f"进入 auth.openai.com 失败 (HTTP {st_auth})"
                if attempt < max_rounds and _is_retryable_auth_reset_status(st_auth, body_txt):
                    say(f"[协议改密] 入口返回 HTTP {st_auth}，重新建立授权会话重试…")
                    time.sleep(2.0)
                    continue
                raise ProtocolPasswordError(last_err)

            did = _cookie(http, "oai-did", domain_suffix="openai.com") or _cookie(http, "oai-did") or did
            _seed_device_cookie(http, did, include_auth_domain=True)

            low_url = cur_url.lower()
            if "/email-verification" not in low_url and "/log-in/password" not in low_url:
                r_cont = http.post(
                    f"{AUTH}/api/accounts/authorize/continue",
                    data=json.dumps({"username": {"kind": "email", "value": email}, "screen_hint": "login"}),
                    headers=_api_headers(ua, cur_url, did, json_body=True, lang=accept_lang, origin=AUTH),
                    timeout=eff_timeout,
                )
                st_c = int(getattr(r_cont, "status_code", 0) or 0)
                if st_c >= 400:
                    body_txt = str(getattr(r_cont, "text", "") or "")[:240]
                    last_err = f"authorize/continue 失败 (HTTP {st_c}): {body_txt[:120]}"
                    if attempt < max_rounds and _is_retryable_auth_reset_status(st_c, body_txt):
                        say(f"[协议改密] 邮箱上下文建立返回 HTTP {st_c}，重建会话重试…")
                        time.sleep(2.0)
                        continue
                    raise ProtocolPasswordError(last_err)

            check_task_cancelled(stop_event)
            _get_with_retry(
                http,
                f"{AUTH}/reset-password",
                headers=_nav_headers(ua, cur_url, "same-origin", lang=accept_lang),
                timeout=eff_timeout,
                retries=1,
            )
            otp_min_ts = time.time() - 3.0
            r_send = http.post(
                f"{AUTH}/api/accounts/password/send-otp",
                data="{}",
                headers=_api_headers(ua, f"{AUTH}/reset-password", did, json_body=True, lang=accept_lang, origin=AUTH),
                timeout=eff_timeout,
            )
            st_send = int(getattr(r_send, "status_code", 0) or 0)
            if st_send not in (200, 201, 204):
                body_txt = str(getattr(r_send, "text", "") or "")[:240]
                last_err = f"发送密码重置邮箱验证码失败 (HTTP {st_send}): {body_txt[:120]}"
                if attempt < max_rounds and _is_retryable_auth_reset_status(st_send, body_txt):
                    say(f"[协议改密] password/send-otp 返回 HTTP {st_send}，重建会话重试…")
                    time.sleep(2.0)
                    continue
                raise ProtocolPasswordError(last_err)

            send_data = _json(r_send) or {}
            otp_referer = str(send_data.get("continue_url") or f"{AUTH}/email-verification").strip()
            if otp_referer.startswith("/"):
                otp_referer = AUTH + otp_referer
            _get_with_retry(
                http,
                otp_referer,
                headers=_nav_headers(ua, f"{AUTH}/reset-password", "same-origin", lang=accept_lang),
                timeout=eff_timeout,
                retries=1,
            )

            say("[协议改密] 已发送重置密码邮箱验证码，等待收取 6 位验证码…")
            if otp_reader_factory is not None:
                reader = otp_reader_factory(account, say, proxy_url=proxy_url, stop_event=stop_event)
            else:
                reader = HotmailOtpReader(
                    account,
                    say,
                    proxy_url=proxy_url,
                    stop_event=stop_event,
                )
            code = str(reader.wait_for_code(otp_min_ts, timeout=eff_otp_timeout, timestamp_grace_seconds=10) or "").strip()
            if not code:
                raise ProtocolPasswordError("未收到有效的密码重置邮箱验证码")
            say(f"[协议改密] 已收到邮箱验证码 ({code[:2]}****)，正在提交校验…")

            check_task_cancelled(stop_event)
            r_val = http.post(
                f"{AUTH}/api/accounts/email-otp/validate",
                data=json.dumps({"code": code}),
                headers=_api_headers(ua, otp_referer, did, json_body=True, lang=accept_lang, origin=AUTH),
                timeout=eff_timeout,
            )
            st_val = int(getattr(r_val, "status_code", 0) or 0)
            if st_val not in (200, 201):
                body_txt = str(getattr(r_val, "text", "") or "")[:240]
                raise ProtocolPasswordError(f"邮箱验证码校验失败 (HTTP {st_val}): {body_txt[:120]}")

            val_data = _json(r_val) or {}
            next_url = str(val_data.get("continue_url") or "/reset-password/new-password").strip()
            if next_url.startswith("/"):
                next_url = AUTH + next_url

            page_type = str(((val_data.get("page") or {}).get("type")) or "").lower()
            if "mfa" in page_type or "/mfa" in next_url.lower():
                if not totp_secret:
                    raise ProtocolPasswordError("重置密码触发 2FA 校验，但账号未保存 TOTP 密钥")
                say("[协议改密] 检测到 2FA 校验，自动提交 TOTP…")
                _get_with_retry(
                    http,
                    next_url,
                    headers=_nav_headers(ua, otp_referer, "same-origin", lang=accept_lang),
                    timeout=eff_timeout,
                    retries=1,
                )
                factor_id = _mfa_challenge(next_url, val_data)
                out_data: dict[str, Any] = {}
                next_url, _ = _complete_totp_challenge(
                    ua,
                    http,
                    factor_id,
                    totp_secret,
                    next_url,
                    lang=accept_lang,
                    step_timeout=eff_timeout,
                    device_id=did,
                    proxy=proxy_url,
                    fingerprint_profile=fp_profile,
                    response_data_out=out_data,
                    stop_event=stop_event,
                )
                if next_url.startswith("/"):
                    next_url = AUTH + next_url

            check_task_cancelled(stop_event)
            _get_with_retry(
                http,
                next_url,
                headers=_nav_headers(ua, otp_referer, "same-origin", lang=accept_lang),
                timeout=eff_timeout,
                retries=1,
            )
            r_reset = http.post(
                f"{AUTH}/api/accounts/password/reset",
                data=json.dumps({"password": pw}),
                headers=_api_headers(ua, next_url, did, json_body=True, lang=accept_lang, origin=AUTH),
                timeout=eff_timeout,
            )
            st_reset = int(getattr(r_reset, "status_code", 0) or 0)
            if st_reset not in (200, 201, 204):
                body_txt = str(getattr(r_reset, "text", "") or "")[:240]
                raise ProtocolPasswordError(f"提交新密码失败 (HTTP {st_reset}): {body_txt[:120]}")

            say("[协议改密] 纯 HTTP 密码设置/重置成功（密码内容已加密保护不写入日志）")
            storage_json = ""
            try:
                storage_json = export_storage_state_json(http)
            except Exception:
                storage_json = ""
            return {
                "password_status": "updated",
                "method": "protocol_otp_reset",
                "storage_state_json": storage_json,
                "message": "纯 HTTP 密码设置成功",
            }
        except (TaskCancelledError, ProtocolLoginCancelled):
            raise
        except ProtocolPasswordError:
            raise
        except Exception as exc:
            last_err = str(exc)[:240]
            if attempt < max_rounds:
                say(f"[协议改密] 第 {attempt} 次请求异常（{last_err[:100]}），重试中…")
                time.sleep(1.5)
                continue
            raise ProtocolPasswordError(f"纯 HTTP 改密异常: {last_err}") from exc
        finally:
            _close_quiet(http)

    raise ProtocolPasswordError(last_err or "纯 HTTP 改密未完成")


__all__ = [
    "ProtocolPasswordError",
    "set_password_via_protocol",
]
