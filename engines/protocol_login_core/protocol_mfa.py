"""Pure-HTTP TOTP 2FA / MFA enrollment for ChatGPT accounts (zero Playwright / zero Sentinel).

Verified live against ChatGPT backend endpoints:
  1. GET  https://chatgpt.com/backend-api/accounts/mfa_info
  2. POST https://chatgpt.com/backend-api/accounts/mfa/enroll
          {"factor_type": "totp"} -> {"secret", "session_id", "factor": {...}}
  3. POST https://chatgpt.com/backend-api/accounts/mfa/user/activate_enrollment
          {"code", "factor_type": "totp", "session_id"} -> activation response

Automatically handles:
  - TLS-impersonated requests via ``curl_cffi`` (matching sticky account fingerprint),
  - Skipping stale Cloudflare cookies while preserving ChatGPT/OpenAI session cookies,
  - Transparent token refresh (``/api/auth/session`` / cookie OAuth / full pure-HTTP
    protocol login) when access_token is missing, expired, or OpenAI requires recent
    authentication (HTTP 401/403),
  - TOTP 30-second window boundary protection + retry across time steps,
  - Cooperative cancellation via ``stop_event`` (never leaves sleeps hanging).
"""
from __future__ import annotations

import copy
import json
import threading
import time
import uuid
from typing import Any, Callable

from .fingerprint_store import (
    resolve_sticky_profile_dict,
)
from .http_backend import DEFAULT_BACKEND
from .protocol_login import (
    CHATGPT,
    _STALE_CF_COOKIES,
    _api_headers,
    _jwt_exp_unix,
    _lang_pair,
    _seed_device_cookie,
    create_login_session,
    export_storage_state_json,
    totp_code,
)


class ProtocolMfaError(RuntimeError):
    """Raised when pure-HTTP MFA enrollment fails."""


def _parse_storage_cookies(storage_state_json: str | dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(storage_state_json, dict):
        cookies = storage_state_json.get("cookies")
        return list(cookies) if isinstance(cookies, list) else []
    raw = str(storage_state_json or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("cookies"), list):
            return list(parsed["cookies"])
    except Exception:
        pass
    return []


def _extract_device_id(cookies: list[dict[str, Any]], fallback: str = "") -> str:
    for c in cookies:
        if isinstance(c, dict) and str(c.get("name") or "") == "oai-did":
            val = str(c.get("value") or "").strip()
            if val:
                return val
    return fallback or str(uuid.uuid4())


def _normalize_secret(secret: str) -> str:
    try:
        from core.totp_2fa import normalize_totp_secret

        return normalize_totp_secret(secret)
    except Exception:
        return "".join(ch for ch in str(secret or "").upper() if ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


def _generate_totp(secret: str, for_time: float | None = None) -> str:
    try:
        from core.totp_2fa import generate_totp

        code, _rem = generate_totp(secret, timestamp=for_time)
        return str(code)
    except Exception:
        return totp_code(secret, at=for_time)


def _mfa_info_indicates_enabled(info: Any) -> bool:
    if not isinstance(info, dict):
        return False
    if bool(info.get("mfa_enabled")) or bool(info.get("mfa_enabled_v2")):
        return True
    factors = info.get("factors")
    if isinstance(factors, dict):
        totp_list = factors.get("totp")
        if isinstance(totp_list, list) and len(totp_list) > 0:
            return True
    return False


def _extract_error_summary(resp: Any, body: Any) -> str:
    if isinstance(body, dict):
        detail = body.get("detail")
        if isinstance(detail, str) and detail.strip().startswith("{"):
            try:
                parsed = json.loads(detail)
                if isinstance(parsed, dict):
                    err = parsed.get("error")
                    if isinstance(err, dict):
                        code = str(err.get("code") or "").strip()
                        msg = str(err.get("message") or "").strip()
                        if code or msg:
                            return f"{code}: {msg}" if code and msg else (code or msg)
            except Exception:
                pass
        if isinstance(detail, str) and detail.strip():
            return detail.strip()[:180]
        err = body.get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or "").strip()
            msg = str(err.get("message") or "").strip()
            if code or msg:
                return f"{code}: {msg}" if code and msg else (code or msg)
        if isinstance(err, str) and err.strip():
            return err.strip()[:180]
        if body:
            return json.dumps(body, ensure_ascii=False)[:180]
    raw_text = str(getattr(resp, "text", "") or "").strip()
    return raw_text[:180]


def _looks_like_reauth_error(status: int, summary: str) -> bool:
    if status == 401:
        return True
    if status != 403:
        return False
    low = str(summary or "").lower()
    if "invalid_code" in low or "invalid code" in low or "incorrect code" in low:
        return False
    return any(
        marker in low
        for marker in (
            "recent",
            "reauth",
            "step_up",
            "step-up",
            "session",
            "expired",
            "unauthorized",
            "login",
            "forbidden",
            "auth",
            "mfa_enroll",
        )
    )


def _looks_like_invalid_code_error(status: int, summary: str) -> bool:
    if status not in (400, 403, 422):
        return False
    low = str(summary or "").lower()
    return any(marker in low for marker in ("invalid_code", "invalid code", "incorrect code", "wrong code", "otp", "totp"))


def _can_protocol_relogin(account: Any) -> bool:
    if account is None:
        return False
    email = str(getattr(account, "email", "") or "").strip()
    if not email:
        return False
    has_pw = bool(str(getattr(account, "openai_password", "") or "").strip())
    has_mail = bool(
        str(getattr(account, "mail_api_url", "") or "").strip()
        or (str(getattr(account, "refresh_token", "") or "").strip() and str(getattr(account, "client_id", "") or "").strip())
        or str(getattr(account, "password", "") or "").strip()
    )
    return has_pw or has_mail


def _merge_storage_cookies(old_storage: str | dict[str, Any], new_storage_json: str) -> str:
    """Merge newly updated HTTP cookies over existing storage_state without losing auth.openai.com cookies."""
    old_cookies = _parse_storage_cookies(old_storage)
    new_cookies = _parse_storage_cookies(new_storage_json)
    if not old_cookies:
        return new_storage_json
    if not new_cookies:
        return old_storage if isinstance(old_storage, str) else json.dumps(old_storage, ensure_ascii=False)
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for c in old_cookies:
        if not isinstance(c, dict):
            continue
        k = (str(c.get("domain") or "").lower(), str(c.get("path") or "/"), str(c.get("name") or ""))
        if k[2]:
            merged[k] = dict(c)
    for c in new_cookies:
        if not isinstance(c, dict):
            continue
        k = (str(c.get("domain") or "").lower(), str(c.get("path") or "/"), str(c.get("name") or ""))
        if k[2]:
            merged[k] = dict(c)
    origins = []
    if isinstance(old_storage, dict) and isinstance(old_storage.get("origins"), list):
        origins = old_storage["origins"]
    elif isinstance(old_storage, str) and old_storage.strip():
        try:
            parsed = json.loads(old_storage)
            if isinstance(parsed, dict) and isinstance(parsed.get("origins"), list):
                origins = parsed["origins"]
        except Exception:
            pass
    return json.dumps({"cookies": list(merged.values()), "origins": origins}, ensure_ascii=False, separators=(",", ":"))


def enable_totp_mfa_via_protocol(
    *,
    account: Any = None,
    access_token: str = "",
    storage_state_json: str | dict[str, Any] = "",
    proxy_url: str = "",
    log: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    allow_protocol_relogin: bool = True,
    refresh_session_after_enable: bool = True,
    force_rotate: bool = False,
    session_factory: Callable[..., Any] | None = None,
    http_client: str = DEFAULT_BACKEND,
    step_timeout: float = 25.0,
) -> dict[str, Any]:
    """Enable or rotate authenticator (TOTP) MFA purely via ChatGPT backend HTTP API (zero browser).

    When ``force_rotate=True``, skips the ``already_enabled`` short-circuit, performs a fresh
    interactive protocol login (so OpenAI satisfies ``recent_auth_required``), and enrolls +
    activates a brand-new TOTP factor which atomically replaces the old one.

    Returns a unified result dict compatible with both ``_enable_mfa_via_api`` and
    ``configure_account_security_from_saved_session``:
      - ``password_status``: ``"skipped"``
      - ``mfa_status`` / ``status``: ``"enabled"``, ``"rotated"``, or ``"already_enabled"``
      - ``mfa_enabled``: ``True``
      - ``mfa_method``: ``"authenticator"`` or ``"existing"``
      - ``totp_secret``: Base32 secret (empty string if already enabled and not rotated)
      - ``recovery_codes``: list[str] if returned by OpenAI
      - ``access_token``, ``session_json``, ``storage_state_json``
    """
    from core.task_control import check_task_cancelled, wait_for_task

    say = log or (lambda _msg: None)
    check_task_cancelled(stop_event)

    email = str(getattr(account, "email", "") or "").strip() if account is not None else ""
    fp_profile, sticky_did = resolve_sticky_profile_dict(email=email) if email else ({}, "")

    active_token = str(access_token or "").strip()
    active_storage = (
        storage_state_json
        if isinstance(storage_state_json, str)
        else (json.dumps(storage_state_json, ensure_ascii=False) if isinstance(storage_state_json, dict) else "")
    )
    active_session_json = ""
    did_fresh_login = False
    had_existing_mfa = False

    def _token_is_usable(tok: str) -> bool:
        if not tok:
            return False
        exp = _jwt_exp_unix(tok)
        return exp == 0 or exp > int(time.time()) + 60

    def _refresh_session(*, force_fresh_login: bool, reason: str) -> None:
        nonlocal active_token, active_storage, active_session_json, did_fresh_login
        check_task_cancelled(stop_event)
        if not force_fresh_login and active_storage:
            try:
                from .cookie_refresh import refresh_access_token_from_storage_state

                say(f"[协议MFA] {reason}，尝试用已保存 Cookie 刷新 Access Token…")
                refreshed = refresh_access_token_from_storage_state(active_token, active_storage, proxy_url)
                new_tok = str(refreshed.get("access_token") or "").strip()
                if _token_is_usable(new_tok):
                    active_token = new_tok
                    if refreshed.get("session_json"):
                        active_session_json = str(refreshed["session_json"])
                    if refreshed.get("storage_state_json"):
                        active_storage = _merge_storage_cookies(active_storage, str(refreshed["storage_state_json"]))
                    say("[协议MFA] Cookie 刷新 Access Token 成功")
                    return
            except Exception as exc:
                check_task_cancelled(stop_event)
                say(f"[协议MFA] Cookie 刷新未通过（{str(exc)[:140]}），准备走纯 HTTP 协议登录…")

        if not allow_protocol_relogin or not _can_protocol_relogin(account):
            raise ProtocolMfaError(f"{reason}，且无法自动协议登录刷新会话")

        from .adapter import login_account_via_protocol

        say(f"[协议MFA] {reason}，正在执行纯 HTTP 协议登录获取新会话…")
        # Note: refresh_access_token_from_storage_state above already tried cookie OAuth refresh,
        # so when falling back here go straight to full pure-HTTP protocol login without duplicating it.
        login_res = login_account_via_protocol(
            account,
            proxy_url,
            log=say,
            stop_event=stop_event,
            existing_storage_state_json="",
            allow_cookie_refresh=False,
            http_client=http_client,
        )
        new_tok = str(login_res.get("access_token") or "").strip()
        if not new_tok:
            raise ProtocolMfaError("纯 HTTP 协议登录未返回有效 access_token")
        active_token = new_tok
        if login_res.get("session_json"):
            active_session_json = str(login_res["session_json"])
        if login_res.get("storage_state_json"):
            active_storage = _merge_storage_cookies(active_storage, str(login_res["storage_state_json"]))
        did_fresh_login = True
        say("[协议MFA] 纯 HTTP 协议登录成功，继续开通验证器 2FA")

    # 1) Ensure we start with a usable access_token
    if not _token_is_usable(active_token):
        _refresh_session(force_fresh_login=False, reason="当前 Access Token 缺失或已过期")

    def _build_client() -> tuple[Any, dict[str, str]]:
        cookies = _parse_storage_cookies(active_storage)
        did = _extract_device_id(cookies, sticky_did)
        if session_factory is not None:
            http = session_factory(proxy_url, device_id=did, fingerprint_profile=fp_profile)
        else:
            http = create_login_session(
                proxy_url,
                device_id=did,
                fingerprint_profile=fp_profile,
                http_client=http_client,
            )
        for c in cookies:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "").strip()
            value = str(c.get("value") or "")
            dom = str(c.get("domain") or "").strip()
            path = str(c.get("path") or "/")
            if not name or not value:
                continue
            if name in _STALE_CF_COOKIES or name.startswith("cf_chl_"):
                continue
            if "chatgpt.com" not in dom.lower() and "openai.com" not in dom.lower():
                continue
            try:
                http.cookies.set(name, value, domain=dom, path=path)
            except Exception:
                pass
        _seed_device_cookie(http, did, include_auth_domain=False)
        ua = str(getattr(http, "headers", {}).get("user-agent") or "").strip() or (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
        )
        accept_lang, _oai_lang = _lang_pair(fp_profile)
        headers = _api_headers(ua, f"{CHATGPT}/", device_id=did, lang=accept_lang, origin=CHATGPT)
        headers["authorization"] = f"Bearer {active_token}"
        return http, headers

    def _close_http(http: Any) -> None:
        close = getattr(http, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    def _request_json(http: Any, headers: dict[str, str], method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any], Any]:
        check_task_cancelled(stop_event)
        url = f"{CHATGPT}{path}"
        req_headers = dict(headers)
        if method == "GET":
            req_headers.pop("content-type", None)
            resp = http.get(url, headers=req_headers, timeout=step_timeout)
        else:
            resp = http.post(url, data=json.dumps(payload or {}), headers=req_headers, timeout=step_timeout)
        status = int(getattr(resp, "status_code", 0) or 0)
        body: dict[str, Any] = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                body = parsed
        except Exception:
            raw_text = str(getattr(resp, "text", "") or "").strip()
            if raw_text.startswith("{"):
                try:
                    parsed = json.loads(raw_text)
                    if isinstance(parsed, dict):
                        body = parsed
                except Exception:
                    pass
        return status, body, resp

    def _export_merged_storage(http: Any) -> str:
        try:
            exported = export_storage_state_json(http)
            return _merge_storage_cookies(active_storage, exported)
        except Exception:
            return active_storage

    for auth_round in range(2):
        check_task_cancelled(stop_event)
        http, headers = _build_client()
        need_fresh_relogin = False
        relogin_reason = ""
        try:
            # 2) Check current MFA status
            say("[协议MFA] 查询账号当前 MFA 状态 (GET /backend-api/accounts/mfa_info)")
            info_status, info_body, info_resp = _request_json(http, headers, "GET", "/backend-api/accounts/mfa_info")
            if info_status in (401, 403):
                err_txt = _extract_error_summary(info_resp, info_body)
                if not did_fresh_login and auth_round == 0 and allow_protocol_relogin and _can_protocol_relogin(account):
                    need_fresh_relogin = True
                    relogin_reason = f"查询 MFA 状态返回 HTTP {info_status} ({err_txt[:80]})"
                else:
                    raise ProtocolMfaError(f"查询 MFA 状态失败: HTTP {info_status} {err_txt}")
            elif info_status == 200 and _mfa_info_indicates_enabled(info_body):
                had_existing_mfa = True
                if not force_rotate:
                    say("[协议MFA] 账号已开启验证器 MFA，跳过重复开通")
                    merged_storage = _export_merged_storage(http)
                    return {
                        "password_status": "skipped",
                        "mfa_status": "already_enabled",
                        "status": "already_enabled",
                        "mfa_enabled": True,
                        "mfa_method": "existing",
                        "totp_secret": "",
                        "recovery_codes": [],
                        "access_token": active_token,
                        "session_json": active_session_json,
                        "storage_state_json": merged_storage,
                    }
                say("[协议MFA] 检测到已有 2FA，开启换绑模式，准备重新签发并替换 TOTP 密钥")
            elif info_status != 200:
                err_txt = _extract_error_summary(info_resp, info_body)
                say(f"[协议MFA] mfa_info 返回 HTTP {info_status}（{err_txt[:80]}），继续尝试 enroll")

            if need_fresh_relogin:
                pass
            else:
                # 3) Enroll TOTP factor
                say("[协议MFA] 发起纯 HTTP TOTP 绑定 (POST /backend-api/accounts/mfa/enroll)")
                enroll_status, enroll_body, enroll_resp = _request_json(
                    http, headers, "POST", "/backend-api/accounts/mfa/enroll", {"factor_type": "totp"}
                )
                if enroll_status != 200:
                    err_txt = _extract_error_summary(enroll_resp, enroll_body)
                    if (
                        _looks_like_reauth_error(enroll_status, err_txt)
                        and not did_fresh_login
                        and auth_round == 0
                        and allow_protocol_relogin
                        and _can_protocol_relogin(account)
                    ):
                        need_fresh_relogin = True
                        relogin_reason = f"MFA enroll 需要重新认证 (HTTP {enroll_status}: {err_txt[:80]})"
                    else:
                        raise ProtocolMfaError(f"MFA enroll 失败: HTTP {enroll_status} {err_txt}")

            if need_fresh_relogin:
                _close_http(http)
                _refresh_session(force_fresh_login=True, reason=relogin_reason)
                continue

            secret = _normalize_secret(str(enroll_body.get("secret") or ""))
            session_id = str(enroll_body.get("session_id") or "").strip()
            if not secret or not session_id:
                raise ProtocolMfaError("MFA enroll 响应缺少有效的 secret 或 session_id")
            say("[协议MFA] 已拿到验证器密钥与绑定会话，开始本地计算 TOTP 并激活（密钥不写入日志）")

            # 4) Activate enrollment with local TOTP code
            last_err = ""
            used_steps: set[int] = set()
            for attempt in range(1, 4):
                check_task_cancelled(stop_event)
                now = time.time()
                rem = 30.0 - (now % 30.0)
                cur_step = int(now // 30)
                # Avoid boundary races (<2.5s left) or reusing an already rejected 30s time step
                if rem < 2.5 or cur_step in used_steps:
                    wait_sec = rem + 0.4
                    say(f"[协议MFA] 等待下一个 TOTP 时间窗口（约 {wait_sec:.1f}s）…")
                    wait_for_task(stop_event, wait_sec)
                    now = time.time()
                    cur_step = int(now // 30)
                used_steps.add(cur_step)

                code = _generate_totp(secret, for_time=now)
                act_status, act_body, act_resp = _request_json(
                    http,
                    headers,
                    "POST",
                    "/backend-api/accounts/mfa/user/activate_enrollment",
                    {"code": str(code), "factor_type": "totp", "session_id": session_id},
                )
                if act_status == 200:
                    confirmed = bool(
                        act_body.get("success")
                        or act_body.get("authenticator") == "enabled"
                        or act_body.get("mfa_enabled")
                        or act_body.get("recovery_codes")
                    )
                    if not confirmed:
                        # Double-check via mfa_info in case server returned empty 200 body
                        v_status, v_body, _ = _request_json(http, headers, "GET", "/backend-api/accounts/mfa_info")
                        confirmed = v_status == 200 and _mfa_info_indicates_enabled(v_body)
                    if confirmed:
                        recovery_codes = (
                            [str(x) for x in act_body.get("recovery_codes") or [] if str(x).strip()]
                            if isinstance(act_body, dict)
                            else []
                        )
                        merged_storage = _export_merged_storage(http)
                        final_mfa_status = "rotated" if (force_rotate and had_existing_mfa) else "enabled"
                        say(
                            "[协议MFA] 验证器 2FA 换绑激活成功（旧密钥已作废）"
                            if final_mfa_status == "rotated"
                            else "[协议MFA] 验证器 2FA 协议激活成功"
                        )
                        session_refreshed_after_mfa = False
                        if (
                            refresh_session_after_enable
                            and allow_protocol_relogin
                            and _can_protocol_relogin(account)
                        ):
                            try:
                                if not (stop_event is not None and stop_event.is_set()):
                                    from .adapter import login_account_via_protocol

                                    relogin_account = copy.copy(account)
                                    relogin_account.openai_mfa_enabled = True
                                    relogin_account.openai_mfa_method = "authenticator"
                                    relogin_account.openai_totp_secret = secret
                                    say("[协议MFA] 2FA 已激活，立即使用新密钥自动协议重登以刷新 MFA Session…")
                                    relogin_res = login_account_via_protocol(
                                        relogin_account,
                                        proxy_url,
                                        log=say,
                                        stop_event=stop_event,
                                        existing_storage_state_json="",
                                        allow_cookie_refresh=False,
                                        http_client=http_client,
                                        avoid_totp_steps=set(used_steps) if session_factory is None else None,
                                    )
                                    refreshed_tok = str(relogin_res.get("access_token") or "").strip()
                                    if refreshed_tok:
                                        active_token = refreshed_tok
                                        if relogin_res.get("session_json"):
                                            active_session_json = str(relogin_res["session_json"])
                                        if relogin_res.get("storage_state_json"):
                                            merged_storage = str(relogin_res["storage_state_json"])
                                        session_refreshed_after_mfa = True
                                        say("[协议MFA] 已自动刷新带 2FA 声明的全新 Session / Access Token")
                                    else:
                                        say("[协议MFA] 自动重登未返回新 Access Token，保留已激活的 2FA 密钥")
                            except Exception as exc:
                                # Never lose the already-activated TOTP secret if post-MFA relogin fails/cancels
                                say(f"[协议MFA] 2FA 已激活但自动刷新 Session 失败（密钥已保留，可稍后手动协议登录）：{str(exc)[:160]}")
                        return {
                            "password_status": "skipped",
                            "mfa_status": final_mfa_status,
                            "status": final_mfa_status,
                            "mfa_enabled": True,
                            "mfa_method": "authenticator",
                            "totp_secret": secret,
                            "recovery_codes": recovery_codes,
                            "access_token": active_token,
                            "session_json": active_session_json,
                            "storage_state_json": merged_storage,
                            "session_refreshed_after_mfa": session_refreshed_after_mfa,
                        }

                err_txt = _extract_error_summary(act_resp, act_body)
                if (
                    _looks_like_reauth_error(act_status, err_txt)
                    and not did_fresh_login
                    and auth_round == 0
                    and allow_protocol_relogin
                    and _can_protocol_relogin(account)
                ):
                    need_fresh_relogin = True
                    relogin_reason = f"MFA 激活需要重新认证 (HTTP {act_status}: {err_txt[:80]})"
                    break

                last_err = f"HTTP {act_status}: {err_txt}"
                if _looks_like_invalid_code_error(act_status, err_txt) and attempt < 3:
                    say(f"[协议MFA] 第 {attempt}/3 次激活未通过（{last_err[:100]}），切换下一个 TOTP 窗口重试")
                    continue
                if attempt < 3 and act_status in (0, 429, 500, 502, 503, 504):
                    say(f"[协议MFA] 第 {attempt}/3 次激活网络波动（{last_err[:100]}），2 秒后重试")
                    wait_for_task(stop_event, 2.0)
                    continue
                break

            if need_fresh_relogin:
                _close_http(http)
                _refresh_session(force_fresh_login=True, reason=relogin_reason)
                continue

            raise ProtocolMfaError(f"MFA activate_enrollment 失败: {last_err}")
        finally:
            _close_http(http)

    raise ProtocolMfaError("MFA 协议开通未完成（超过认证重试上限）")
