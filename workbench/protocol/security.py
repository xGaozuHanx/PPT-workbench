"""Pure-HTTP account security & phone-verification nodes (zero Playwright / zero Tkinter).

Provides two atomic, pipeline-ready operations verified against live ChatGPT / OpenAI endpoints:
  1. ``logout_devices_via_protocol``:
     - ``GET  https://chatgpt.com/backend-api/accounts/sessions?include_trusted_devices=true``
     - ``POST https://chatgpt.com/backend-api/accounts/sessions/revoke`` (``mode="others"``)
     - ``POST https://chatgpt.com/backend-api/accounts/trusted_devices/revoke`` (trusted remote devices)
     - ``POST https://chatgpt.com/backend-api/accounts/logout_all`` (``mode="all"``, optional auto relogin)
  2. ``verify_phone_via_protocol``:
     - Enters ``https://auth.openai.com/codex/device`` using saved auth cookies (auto-relogging in if
       expired) to check whether OpenAI requires ``/add-phone`` / ``/phone-verification``.
     - If already verified, returns immediately without consuming any SMS credit.
     - If phone verification is required, acquires a phone number via ``HeroSmsPhoneProvider``, calls
       ``POST https://auth.openai.com/api/accounts/add-phone/send`` and
       ``POST https://auth.openai.com/api/accounts/phone-otp/validate``, cancelling failed activations
       for automatic refund and retrying across up to ``max_attempts`` numbers.
"""
from __future__ import annotations

import inspect
import json
import re
import threading
import time
import uuid
from typing import Any, Callable
from urllib.parse import quote, urljoin, urlparse

from adapters.hero_sms import (
    DEFAULT_HERO_SMS_BASE_URL,
    HeroSmsClient,
    HeroSmsConfig,
    HeroSmsPhoneProvider,
    get_hero_sms_client,
)
from engines.protocol_login_core import login_account_via_protocol
import engines.protocol_login_core.fingerprint_store as _fp_store
from engines.protocol_login_core.http_backend import DEFAULT_BACKEND
from engines.protocol_login_core.protocol_login import (
    AUTH,
    CHATGPT,
    DEFAULT_LOGIN_RETRY_COUNT,
    DEFAULT_STEP_TIMEOUT,
    _STALE_CF_COOKIES,
    _api_headers,
    _complete_email_otp_challenge,
    _complete_totp_challenge,
    _cookie,
    _get_with_retry,
    _is_workspace_interstitial_path,
    _json,
    _jwt_exp_unix,
    _lang_pair,
    _mfa_challenge,
    _nav_headers,
    _page,
    _seed_device_cookie,
    _select_callback_account,
    create_login_session,
    export_storage_state_json,
    extract_totp_secret,
)
from engines.protocol_login_core.protocol_mfa import (
    _can_protocol_relogin,
    _extract_device_id,
    _extract_error_summary,
    _merge_storage_cookies,
    _parse_storage_cookies,
)
from core.task_control import check_task_cancelled

CODEX_DEVICE_URL = f"{AUTH}/codex/device"
ADD_PHONE_SEND_URL = f"{AUTH}/api/accounts/add-phone/send"
PHONE_OTP_VALIDATE_URL = f"{AUTH}/api/accounts/phone-otp/validate"


class ProtocolSecurityError(RuntimeError):
    """Raised when pure-HTTP device logout or phone verification fails."""


def _token_is_usable(tok: str) -> bool:
    token = str(tok or "").strip()
    if not token:
        return False
    exp = _jwt_exp_unix(token)
    return exp == 0 or exp > int(time.time()) + 60


def _resolve_fp(email: str, proxy_url: str = "") -> tuple[dict[str, str], str]:
    del proxy_url
    em = str(email or "").strip()
    if not em:
        return {}, ""
    try:
        resolver = getattr(_fp_store, "resolve_sticky_profile_dict", None)
        if callable(resolver):
            profile, did = resolver(email=em)
            if isinstance(profile, dict):
                return dict(profile), str(did or "")
    except Exception:
        pass
    try:
        profile_obj, did = _fp_store.resolve_sticky_fingerprint(email=em)
        extractor = getattr(_fp_store, "extractor_profile", None)
        if callable(extractor):
            return dict(extractor(profile_obj, did)), str(did or "")
        if isinstance(profile_obj, dict):
            return dict(profile_obj), str(did or "")
    except Exception:
        pass
    return {}, ""


def _supports_kwarg(fn: Callable[..., Any], name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return name in sig.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _wait_provider_verification_code(
    phone_provider: Any,
    *,
    timeout: int,
    stop_event: threading.Event | None = None,
) -> str | None:
    """Invoke provider's code waiter passing stop_event whenever supported."""
    if isinstance(phone_provider, HeroSmsPhoneProvider) and phone_provider.current_activation is not None:
        client = phone_provider.client
        act_id = phone_provider.current_activation.activation_id
        wait_fn = getattr(client, "wait_for_code", None)
        if callable(wait_fn):
            if _supports_kwarg(wait_fn, "stop_event"):
                try:
                    return wait_fn(act_id, timeout=timeout, stop_event=stop_event)
                except TypeError:
                    pass
            return wait_fn(act_id, timeout=timeout)

    get_code = getattr(phone_provider, "get_verification_code", None)
    if callable(get_code):
        if _supports_kwarg(get_code, "stop_event"):
            try:
                return get_code(timeout=timeout, stop_event=stop_event)
            except TypeError:
                pass
        return get_code(timeout=timeout)
    return None


def _cancel_provider_activation(phone_provider: Any) -> None:
    """Cancel active phone activation, delegating 409 / early-cancel to HeroSMS delayed queue."""
    if phone_provider is None:
        return
    try:
        if isinstance(phone_provider, HeroSmsPhoneProvider) and phone_provider.current_activation is not None:
            act = phone_provider.current_activation
            if phone_provider.client.cancel_activation(act.activation_id, created_at=act.created_at):
                phone_provider.current_activation = None
            return
        cancel_fn = getattr(phone_provider, "cancel", None)
        if callable(cancel_fn):
            cancel_fn()
    except Exception:
        pass


def _resolve_phone_provider(
    phone_provider: Any,
    *,
    log: Callable[[str], None] | None = None,
) -> Any:
    """Normalize HeroSMS config/client/provider inputs to a pooled provider sharing get_hero_sms_client."""
    if phone_provider is None:
        return None
    if isinstance(phone_provider, HeroSmsConfig):
        if not phone_provider.is_configured():
            return None
        client = get_hero_sms_client(
            phone_provider.api_key,
            base_url=phone_provider.base_url,
            default_country=phone_provider.default_country,
            max_price=phone_provider.max_price,
            auto_lowest_price=phone_provider.auto_lowest_price,
            prefer_country_lowest_tier=phone_provider.prefer_country_lowest_tier,
            min_balance=phone_provider.min_balance,
            log_func=log,
        )
        return HeroSmsPhoneProvider(phone_provider, log_func=log, client=client)
    if isinstance(phone_provider, HeroSmsClient):
        return HeroSmsPhoneProvider(phone_provider.config, log_func=log, client=phone_provider)
    if isinstance(phone_provider, dict) and str(phone_provider.get("api_key") or "").strip():
        cfg = HeroSmsConfig(
            api_key=str(phone_provider.get("api_key") or "").strip(),
            base_url=str(phone_provider.get("base_url") or DEFAULT_HERO_SMS_BASE_URL).strip() or DEFAULT_HERO_SMS_BASE_URL,
            default_country=int(phone_provider.get("default_country") or 0),
            max_price=float(phone_provider.get("max_price") or 0.0),
            auto_lowest_price=bool(phone_provider.get("auto_lowest_price", True)),
            prefer_country_lowest_tier=bool(phone_provider.get("prefer_country_lowest_tier", True)),
            min_balance=float(phone_provider.get("min_balance") or 0.0),
        )
        client = get_hero_sms_client(
            cfg.api_key,
            base_url=cfg.base_url,
            default_country=cfg.default_country,
            max_price=cfg.max_price,
            auto_lowest_price=cfg.auto_lowest_price,
            prefer_country_lowest_tier=cfg.prefer_country_lowest_tier,
            min_balance=cfg.min_balance,
            log_func=log,
        )
        return HeroSmsPhoneProvider(cfg, log_func=log, client=client)
    return phone_provider


def _normalize_storage_str(storage_state_json: str | dict[str, Any]) -> str:
    if isinstance(storage_state_json, str):
        return storage_state_json
    if isinstance(storage_state_json, dict):
        return json.dumps(storage_state_json, ensure_ascii=False)
    return ""


def _build_http_with_cookies(
    storage_state_json: str,
    proxy_url: str,
    *,
    fp_profile: dict[str, str],
    sticky_did: str = "",
    include_auth_domain: bool = False,
    session_factory: Callable[..., Any] | None = None,
    http_client: str = DEFAULT_BACKEND,
) -> tuple[Any, str, str]:
    cookies = _parse_storage_cookies(storage_state_json)
    did = _extract_device_id(cookies, sticky_did) or str(uuid.uuid4())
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
    _seed_device_cookie(http, did, include_auth_domain=include_auth_domain)
    ua = str(getattr(http, "headers", {}).get("user-agent") or "").strip() or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    return http, did, ua


def _close_quiet(http: Any) -> None:
    close = getattr(http, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _resp_json(resp: Any) -> dict[str, Any]:
    try:
        parsed = resp.json()
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    raw = str(getattr(resp, "text", "") or "").strip()
    if raw.startswith("{"):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return {}


def logout_devices_via_protocol(
    *,
    account: Any = None,
    access_token: str = "",
    storage_state_json: str | dict[str, Any] = "",
    proxy_url: str = "",
    mode: str = "others",
    relogin_after: bool = True,
    allow_protocol_relogin: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    session_factory: Callable[..., Any] | None = None,
    http_client: str = DEFAULT_BACKEND,
    step_timeout: float = 25.0,
) -> dict[str, Any]:
    """Revoke remote device sessions or log out of all devices purely over HTTP.

    Args:
        mode:
            - ``"others"`` (default): keeps the current session alive, revokes every other active
              session (``/backend-api/accounts/sessions/revoke``) and untrusts remote trusted
              devices (``/backend-api/accounts/trusted_devices/revoke``).
            - ``"all"``: invokes ``POST /backend-api/accounts/logout_all`` to invalidate every
              active session across all devices; when ``relogin_after=True``, immediately performs
              a fresh pure-HTTP login so the workbench retains a valid clean Session.
    """
    say = log or (lambda _m: None)
    check_task_cancelled(stop_event)

    eff_mode = str(mode or "others").strip().lower()
    if eff_mode not in ("others", "all"):
        eff_mode = "others"

    email = str(getattr(account, "email", "") or "").strip() if account is not None else ""
    fp_profile, sticky_did = _resolve_fp(email, proxy_url)
    active_token = str(access_token or "").strip()
    active_storage = _normalize_storage_str(storage_state_json)
    active_session_json = ""
    did_fresh_login = False

    def _ensure_login(*, force_fresh: bool, reason: str) -> None:
        nonlocal active_token, active_storage, active_session_json, did_fresh_login
        check_task_cancelled(stop_event)
        if not allow_protocol_relogin or not _can_protocol_relogin(account):
            raise ProtocolSecurityError(f"{reason}，且缺少凭据无法自动协议登录")
        say(f"[踢出设备] {reason}，正在纯 HTTP 协议登录刷新会话…")
        res = login_account_via_protocol(
            account,
            proxy_url,
            log=say,
            stop_event=stop_event,
            existing_storage_state_json="" if force_fresh else active_storage,
            allow_cookie_refresh=not force_fresh,
            http_client=http_client,
        )
        tok = str(res.get("access_token") or "").strip()
        if not tok:
            raise ProtocolSecurityError("协议登录未返回有效 Access Token")
        active_token = tok
        if res.get("session_json"):
            active_session_json = str(res["session_json"])
        if res.get("storage_state_json"):
            active_storage = (
                str(res["storage_state_json"])
                if force_fresh
                else _merge_storage_cookies(active_storage, str(res["storage_state_json"]))
            )
        did_fresh_login = did_fresh_login or force_fresh

    if not _token_is_usable(active_token):
        _ensure_login(force_fresh=False, reason="当前 Access Token 缺失或已过期")

    for auth_round in range(2):
        check_task_cancelled(stop_event)
        http, did, ua = _build_http_with_cookies(
            active_storage,
            proxy_url,
            fp_profile=fp_profile,
            sticky_did=sticky_did,
            include_auth_domain=False,
            session_factory=session_factory,
            http_client=http_client,
        )
        accept_lang, _oai_lang = _lang_pair(fp_profile)
        headers = _api_headers(ua, f"{CHATGPT}/", device_id=did, lang=accept_lang, origin=CHATGPT)
        headers["authorization"] = f"Bearer {active_token}"
        need_relogin = False
        relogin_reason = ""
        try:
            if eff_mode == "all":
                say("[踢出设备] 正在注销全部设备会话 (POST /backend-api/accounts/logout_all)…")
                resp = http.post(
                    f"{CHATGPT}/backend-api/accounts/logout_all",
                    data=json.dumps({}),
                    headers=headers,
                    timeout=step_timeout,
                )
                status = int(getattr(resp, "status_code", 0) or 0)
                body = _resp_json(resp)
                if status in (401, 403):
                    err_txt = _extract_error_summary(resp, body)
                    if not did_fresh_login and auth_round == 0 and allow_protocol_relogin and _can_protocol_relogin(account):
                        need_relogin = True
                        relogin_reason = f"logout_all 返回 HTTP {status} ({err_txt[:80]})"
                    else:
                        raise ProtocolSecurityError(f"踢出全部设备失败: HTTP {status} {err_txt}")
                elif status not in (200, 201, 204):
                    raise ProtocolSecurityError(f"踢出全部设备失败: HTTP {status} {_extract_error_summary(resp, body)}")
                else:
                    say("[踢出设备] 全部设备会话已注销 (HTTP 200)")
                    _close_quiet(http)
                    http = None
                    relogged = False
                    if relogin_after and allow_protocol_relogin and _can_protocol_relogin(account):
                        try:
                            say("[踢出设备] 自动重新协议登录以获取全新干净 Session…")
                            res = login_account_via_protocol(
                                account,
                                proxy_url,
                                log=say,
                                stop_event=stop_event,
                                existing_storage_state_json="",
                                allow_cookie_refresh=False,
                                http_client=http_client,
                            )
                            if res.get("access_token"):
                                active_token = str(res["access_token"]).strip()
                                active_session_json = str(res.get("session_json") or "")
                                active_storage = str(res.get("storage_state_json") or "")
                                relogged = True
                                say("[踢出设备] 已重新获取全新 Session")
                        except Exception as exc:
                            say(f"[踢出设备] 全部设备已踢出，但自动重登失败（可稍后手动协议登录）：{str(exc)[:140]}")
                    return {
                        "mode": "all",
                        "total_devices": 0,
                        "revoked_sessions": 0,
                        "revoked_trusted": 0,
                        "relogged_in": relogged,
                        "access_token": active_token if relogged else "",
                        "session_json": active_session_json if relogged else "",
                        "storage_state_json": active_storage if relogged else "",
                        "message": "已踢出全部设备并重登刷新 Session" if relogged else "已踢出全部设备（原 Session 已失效）",
                    }
            else:
                say("[踢出设备] 查询活跃设备会话 (GET /backend-api/accounts/sessions)…")
                get_headers = dict(headers)
                get_headers.pop("content-type", None)
                resp = http.get(
                    f"{CHATGPT}/backend-api/accounts/sessions?include_trusted_devices=true",
                    headers=get_headers,
                    timeout=step_timeout,
                )
                status = int(getattr(resp, "status_code", 0) or 0)
                body = _resp_json(resp)
                if status in (401, 403):
                    err_txt = _extract_error_summary(resp, body)
                    if not did_fresh_login and auth_round == 0 and allow_protocol_relogin and _can_protocol_relogin(account):
                        need_relogin = True
                        relogin_reason = f"查询设备列表返回 HTTP {status} ({err_txt[:80]})"
                    else:
                        raise ProtocolSecurityError(f"查询设备列表失败: HTTP {status} {err_txt}")
                elif status != 200:
                    raise ProtocolSecurityError(f"查询设备列表失败: HTTP {status} {_extract_error_summary(resp, body)}")
                else:
                    devices = body.get("devices") if isinstance(body.get("devices"), list) else []
                    revoked_sessions = 0
                    revoked_trusted = 0
                    failed_revokes = 0
                    for dev in devices:
                        if not isinstance(dev, dict):
                            continue
                        if dev.get("is_current_device"):
                            continue
                        check_task_cancelled(stop_event)
                        sid = str(dev.get("session_id") or "").strip()
                        hashed_id = str(dev.get("hashed_device_id") or "").strip()
                        is_trusted = bool(dev.get("is_trusted_device"))
                        desc = str(dev.get("human_readable_description") or dev.get("display_name") or sid or "未知设备")

                        if is_trusted and hashed_id:
                            tr = http.post(
                                f"{CHATGPT}/backend-api/accounts/trusted_devices/revoke",
                                data=json.dumps({"device_id_hash": hashed_id}),
                                headers=headers,
                                timeout=step_timeout,
                            )
                            t_st = int(getattr(tr, "status_code", 0) or 0)
                            if t_st in (200, 201, 204, 409):
                                revoked_trusted += 1
                                say(f"[踢出设备] 已撤销远程信任设备: {desc}")
                            else:
                                failed_revokes += 1
                                say(f"[踢出设备] 撤销信任设备返回 HTTP {t_st}: {desc}")

                        if sid:
                            sr = http.post(
                                f"{CHATGPT}/backend-api/accounts/sessions/revoke",
                                data=json.dumps({"session_id": sid}),
                                headers=headers,
                                timeout=step_timeout,
                            )
                            s_st = int(getattr(sr, "status_code", 0) or 0)
                            if s_st in (200, 201, 204):
                                revoked_sessions += 1
                                say(f"[踢出设备] 已踢出远程设备会话: {desc}")
                            else:
                                failed_revokes += 1
                                say(f"[踢出设备] 踢出设备 {desc} 返回 HTTP {s_st}")

                    merged_storage = active_storage
                    try:
                        merged_storage = _merge_storage_cookies(active_storage, export_storage_state_json(http))
                    except Exception:
                        pass

                    total_other = sum(1 for d in devices if isinstance(d, dict) and not d.get("is_current_device"))
                    if total_other == 0:
                        msg = f"仅当前设备在线（共 {len(devices)} 台），无需踢出"
                    else:
                        msg = f"已踢出 {revoked_sessions} 台其他设备" + (f"、撤销 {revoked_trusted} 台信任设备" if revoked_trusted else "")
                        if failed_revokes:
                            msg += f"（{failed_revokes} 台失败）"
                    return {
                        "mode": "others",
                        "total_devices": len(devices),
                        "revoked_sessions": revoked_sessions,
                        "revoked_trusted": revoked_trusted,
                        "failed_revokes": failed_revokes,
                        "relogged_in": False,
                        "access_token": active_token,
                        "session_json": active_session_json,
                        "storage_state_json": merged_storage,
                        "message": msg,
                    }
        finally:
            if http is not None:
                _close_quiet(http)

        if need_relogin:
            _ensure_login(force_fresh=True, reason=relogin_reason)
            continue

    raise ProtocolSecurityError("踢出设备未完成（超过认证重试上限）")


def _normalize_e164_phone(raw: str) -> str:
    digits = re.sub(r"\D+", "", str(raw or ""))
    if not digits:
        return ""
    return f"+{digits}"


def _relogin_for_phone_verify(
    state: dict[str, Any],
    *,
    reason: str,
    account: Any,
    proxy_url: str,
    allow_protocol_relogin: bool,
    stop_event: threading.Event | None,
    http_client: str,
    say: Callable[[str], None],
) -> None:
    """Refresh auth storage_state via full protocol login when cookies are missing."""
    check_task_cancelled(stop_event)
    if not allow_protocol_relogin or not _can_protocol_relogin(account):
        raise ProtocolSecurityError(f"{reason}，且无法自动协议重登")
    say(f"[手机接码] {reason}，先执行纯 HTTP 协议登录刷新 auth 会话…")
    res = login_account_via_protocol(
        account,
        proxy_url,
        log=say,
        stop_event=stop_event,
        existing_storage_state_json="",
        allow_cookie_refresh=False,
        http_client=http_client,
    )
    new_ss = str(res.get("storage_state_json") or "").strip()
    if not new_ss:
        raise ProtocolSecurityError("协议登录未返回有效 storage_state")
    state["active_storage"] = new_ss
    state["refreshed_session"] = res
    state["did_full_relogin"] = True


def _build_phone_email_otp_provider(
    account: Any,
    *,
    stop_event: threading.Event | None,
    say: Callable[[str], None],
) -> Callable[[float], str] | None:
    try:
        from adapters.mail_core import HotmailOtpReader

        reader = HotmailOtpReader(account, say, stop_event=stop_event)
        return lambda min_ts: reader.wait_for_code(min_timestamp=min_ts, timeout=120)
    except Exception:
        return None


def _handle_phone_probe_login_step(
    *,
    probe_state: dict[str, Any],
    state: dict[str, Any],
    http: Any,
    ua: str,
    did: str,
    url: str,
    host: str,
    norm_path: str,
    email: str,
    password: str,
    accept_lang: str,
    step_timeout: float,
    account: Any,
    allow_protocol_relogin: bool,
    stop_event: threading.Event | None,
    say: Callable[[str], None],
) -> tuple[str, str, str, bool]:
    """Handle login/password/email-verification pages during phone probe.

    Returns ``(next_url, referer, prev_host, restart_inline_auth)``.
    """
    if not state["inline_device_auth"]:
        if not state["did_inline_device_auth"] and allow_protocol_relogin and _can_protocol_relogin(account):
            return "", "", "", True
        raise ProtocolSecurityError(f"账号 auth 会话已过期（落点 {norm_path}），请先协议登录")

    low_path = norm_path.lower()
    if low_path in ("/log-in", "/create-account") and not probe_state["continue_submitted"]:
        probe_state["continue_submitted"] = True
        probe_state["otp_min_ts"] = time.time() - 5.0
        say("[手机接码] 原地提交邮箱…")
        cont = http.post(
            f"{AUTH}/api/accounts/authorize/continue",
            data=json.dumps({"username": {"kind": "email", "value": email}, "screen_hint": "login"}),
            headers=_api_headers(
                ua,
                url,
                device_id=did,
                lang=accept_lang,
                origin=AUTH,
                target_path="/api/accounts/authorize/continue",
            ),
            timeout=step_timeout,
        )
        if int(getattr(cont, "status_code", 0) or 0) >= 400:
            raise ProtocolSecurityError(
                f"原地认证提交邮箱失败 HTTP {getattr(cont, 'status_code', 0)}: {_extract_error_summary(cont, _resp_json(cont))}"
            )
        probe_state["last_step_data"] = _json(cont)
        _ck, c_next = _page(probe_state["last_step_data"])
        next_url = urljoin(f"{AUTH}/", c_next) if c_next else (f"{AUTH}/log-in/password" if password else f"{AUTH}/email-verification")
        return next_url, url, host, False

    if (low_path == "/log-in/password" or ("/email-verification" in low_path and password)) and password and not probe_state["password_submitted"]:
        probe_state["password_submitted"] = True
        pw_url = url if low_path == "/log-in/password" else f"{AUTH}/log-in/password"
        if low_path != "/log-in/password":
            pw_nav = _get_with_retry(
                http,
                pw_url,
                headers=_nav_headers(ua, url, "same-origin", lang=accept_lang),
                allow_redirects=True,
                timeout=step_timeout,
                retries=DEFAULT_LOGIN_RETRY_COUNT,
            )
            pw_url = str(getattr(pw_nav, "url", "") or pw_url)
        probe_state["otp_min_ts"] = time.time() - 5.0
        say("[手机接码] 原地提交密码校验…")
        pv = http.post(
            f"{AUTH}/api/accounts/password/verify",
            data=json.dumps({"password": password}),
            headers=_api_headers(
                ua,
                pw_url,
                device_id=did,
                lang=accept_lang,
                origin=AUTH,
                target_path="/api/accounts/password/verify",
            ),
            timeout=step_timeout,
        )
        pv_status = int(getattr(pv, "status_code", 0) or 0)
        probe_state["last_step_data"] = _json(pv)
        if pv_status in (200, 201):
            _pk, p_next = _page(probe_state["last_step_data"])
            next_url = urljoin(f"{AUTH}/", p_next) if p_next else f"{AUTH}/email-verification"
            return next_url, pw_url, host, False
        say(f"[手机接码] 原地密码校验返回 HTTP {pv_status}，尝试改用邮箱验证码继续…")
        return f"{AUTH}/email-verification", pw_url, host, False

    if "/email-verification" in low_path and not probe_state["email_otp_resolved"]:
        otp_provider = _build_phone_email_otp_provider(
            account,
            stop_event=stop_event,
            say=say,
        )
        if otp_provider is None:
            raise ProtocolSecurityError("原地认证需要邮箱验证码，但当前账号未配置可用收信通道")
        probe_state["email_otp_resolved"] = True
        say("[手机接码] 原地认证需要邮箱验证码，开始自动取码校验…")
        _ek, e_next, e_data = _complete_email_otp_challenge(
            ua,
            http,
            otp_provider,
            url,
            device_id=did,
            lang=accept_lang,
            min_timestamp=probe_state["otp_min_ts"],
            trigger_send=True,
            step_timeout=step_timeout,
            say=say,
        )
        probe_state["last_step_data"] = e_data if isinstance(e_data, dict) else {}
        next_url = urljoin(f"{AUTH}/", e_next) if e_next else url
        return next_url, url, host, False

    raise ProtocolSecurityError(f"账号 auth 会话已过期（落点 {norm_path}），请先协议登录")


def _probe_add_phone_requirement(
    *,
    state: dict[str, Any],
    http: Any,
    ua: str,
    did: str,
    accept_lang: str,
    email: str,
    password: str,
    totp_secret: str,
    account: Any,
    allow_protocol_relogin: bool,
    step_timeout: float,
    stop_event: threading.Event | None,
    say: Callable[[str], None],
) -> tuple[str, Any, str]:
    """Walk ``/codex/device`` to detect whether OpenAI gates the account on ``/add-phone``.

    Returns ``(outcome_kind, payload, updated_did)`` where *outcome_kind* is one of
    ``"already_verified"``, ``"restart_inline"``, or ``"add_phone"``.
    """
    url = CODEX_DEVICE_URL
    prev_host = urlparse(AUTH).netloc
    referer = f"{AUTH}/"
    visited_interstitials: set[str] = set()
    mfa_resolved = False
    probe_state: dict[str, Any] = {
        "email_otp_resolved": False,
        "password_submitted": False,
        "continue_submitted": False,
        "otp_min_ts": time.time() - 5.0,
        "last_step_data": {},
    }

    say(
        "[手机接码] 启动全新 codex/device 原地认证以获取新鲜手机验证会话…"
        if state["inline_device_auth"]
        else "[手机接码] 探测账号是否需要 OpenAI 手机号验证…"
    )
    for _hop in range(22):
        check_task_cancelled(stop_event)
        if url.startswith("/"):
            url = urljoin(f"https://{prev_host}/", url)
        parsed = urlparse(url)
        host = (parsed.netloc or "").lower()
        norm_path = (parsed.path or "/").rstrip("/") or "/"
        site = "same-origin" if host == prev_host else "cross-site"

        resp = _get_with_retry(
            http,
            url,
            headers=_nav_headers(ua, referer, site, lang=accept_lang),
            allow_redirects=False,
            timeout=step_timeout,
            retries=DEFAULT_LOGIN_RETRY_COUNT,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        loc = str(resp.headers.get("Location") or resp.headers.get("location") or "").strip()
        if status in (301, 302, 303, 307, 308) and loc:
            next_url = urljoin(url, loc)
            if state["inline_device_auth"] and email and "/oauth/authorize" in next_url and "login_hint=" not in next_url:
                sep = "&" if "?" in next_url else "?"
                next_url = f"{next_url}{sep}login_hint={quote(email, safe='')}"
            referer = f"{parsed.scheme or 'https'}://{host}/" if host else referer
            prev_host = host or prev_host
            url = next_url
            continue

        if status >= 400:
            raise ProtocolSecurityError(f"探测手机验证页失败: HTTP {status} ({norm_path})")

        cur_did = _cookie(http, "oai-did", domain_suffix="openai.com") or _cookie(http, "oai-did") or did
        if cur_did:
            did = cur_did
            _seed_device_cookie(http, did, include_auth_domain=True)

        if "/add-phone" in norm_path.lower() or "/phone-verification" in norm_path.lower():
            return "add_phone", url, did

        if norm_path in ("/log-in", "/log-in/password", "/create-account") or "/email-verification" in norm_path.lower():
            nxt, next_ref, next_host, restart_inline = _handle_phone_probe_login_step(
                probe_state=probe_state,
                state=state,
                http=http,
                ua=ua,
                did=did,
                url=url,
                host=host,
                norm_path=norm_path,
                email=email,
                password=password,
                accept_lang=accept_lang,
                step_timeout=step_timeout,
                account=account,
                allow_protocol_relogin=allow_protocol_relogin,
                stop_event=stop_event,
                say=say,
            )
            if restart_inline:
                return "restart_inline", None, did
            referer = next_ref
            prev_host = next_host or prev_host
            url = nxt
            continue

        if "/mfa-challenge/" in norm_path.lower() and totp_secret and not mfa_resolved:
            fid = _mfa_challenge(url, _json(resp) or probe_state["last_step_data"])
            if fid:
                mfa_resolved = True
                say("[手机接码] 遇到 2FA 校验，自动提交 TOTP…")
                _mfa_kind, mfa_next = _complete_totp_challenge(
                    ua,
                    http,
                    fid,
                    totp_secret,
                    url,
                    lang=accept_lang,
                    step_timeout=step_timeout,
                    retry_count=DEFAULT_LOGIN_RETRY_COUNT,
                )
                if mfa_next:
                    referer = url
                    prev_host = host or prev_host
                    url = urljoin(f"{AUTH}/", mfa_next)
                    continue

        html = str(getattr(resp, "text", "") or "")
        if status == 200 and host.endswith("auth.openai.com") and url not in visited_interstitials:
            if norm_path == "/choose-an-account":
                visited_interstitials.add(url)
                say("[手机接码] 选择账号会话…")
                nxt = _select_callback_account(
                    ua, http, url, html, lang=accept_lang, step_timeout=step_timeout
                )
                if nxt:
                    referer = url
                    prev_host = host or prev_host
                    url = nxt
                    continue

        if _is_workspace_interstitial_path(norm_path) or "/deviceauth/callback" in norm_path.lower() or "/consent" in norm_path.lower():
            merged_storage = state["active_storage"]
            try:
                merged_storage = _merge_storage_cookies(state["active_storage"], export_storage_state_json(http))
            except Exception:
                pass
            say("[手机接码] 账号未触发 /add-phone，已通过手机验证，无需消耗接码额度")
            return (
                "already_verified",
                {
                    "phone_status": "already_verified",
                    "phone_number": str(getattr(account, "auth_phone_number", "") or ""),
                    "storage_state_json": merged_storage,
                    "refreshed_session": state["refreshed_session"],
                    "message": "账号已通过手机验证，无需接码",
                },
                did,
            )

        raise ProtocolSecurityError(f"探测手机验证停留在未预期页面: {norm_path}")

    raise ProtocolSecurityError("探测手机验证重定向次数过多，未到达验证页")


def _attempt_single_phone_verification(
    *,
    attempt: int,
    eff_attempts: int,
    state: dict[str, Any],
    http: Any,
    ua: str,
    did: str,
    accept_lang: str,
    add_phone_url: str,
    phone_provider: Any,
    eff_country: int | None,
    eff_sms_timeout: int,
    step_timeout: float,
    account: Any,
    allow_protocol_relogin: bool,
    stop_event: threading.Event | None,
    say: Callable[[str], None],
) -> tuple[str, Any]:
    """Acquire one SMS number, send code, wait for OTP, and validate.

    Returns ``(status_tag, payload)`` where *status_tag* is one of
    ``"verified"``, ``"retry_inline"``, ``"stop"``, or ``"continue"``.
    """
    check_task_cancelled(stop_event)
    phone_raw = phone_provider.get_phone_number(country=eff_country)
    phone_e164 = _normalize_e164_phone(phone_raw or "")
    if not phone_e164:
        if phone_raw:
            _cancel_provider_activation(phone_provider)
        last_err = "HeroSMS 暂无可用手机号（请检查余额/国家/最高价格设置）"
        say(f"[手机接码] 第 {attempt}/{eff_attempts} 次取号失败：{last_err}")
        return "continue", last_err

    say(f"[手机接码] 第 {attempt}/{eff_attempts} 次取号成功：{phone_e164}，正在触发 OpenAI 短信…")
    verified_ok = False
    try:
        send_headers = _api_headers(
            ua,
            add_phone_url or f"{AUTH}/add-phone",
            device_id=did,
            lang=accept_lang,
            origin=AUTH,
            target_path="/api/accounts/add-phone/send",
        )
        send_resp = http.post(
            ADD_PHONE_SEND_URL,
            data=json.dumps({"phone_number": phone_e164}),
            headers=send_headers,
            timeout=step_timeout,
        )
        s_status = int(getattr(send_resp, "status_code", 0) or 0)
        s_body = _resp_json(send_resp)
        if s_status not in (200, 201):
            err_txt = _extract_error_summary(send_resp, s_body)
            last_err = f"发送短信失败 HTTP {s_status}: {err_txt}"
            err_low = err_txt.lower()
            if s_status == 409 and ("invalid_state" in err_low or "sign-in session is no longer valid" in err_low):
                if not state["did_inline_device_auth"] and allow_protocol_relogin and _can_protocol_relogin(account):
                    say(f"[手机接码] {last_err}；停止重复取号，取消当前号并切入全新 codex/device 原地认证…")
                    return "retry_inline", last_err
                say(f"[手机接码] {last_err}；会话状态已失效，停止重复取号并退费")
                return "stop", last_err
            say(f"[手机接码] {last_err}，取消该号并切换下一个…")
            return "continue", last_err

        send_blob = (
            json.dumps(s_body, ensure_ascii=False, default=str)
            + " "
            + str(getattr(send_resp, "text", "") or "")
        ).lower()
        if "whatsapp" in send_blob and "sms" not in send_blob:
            last_err = (
                f"OpenAI 将手机号 {phone_e164} 强制路由至 WhatsApp 通道（HeroSMS 仅支持 SMS），"
                "请更换非 WhatsApp 主流国家码重试"
            )
            say(f"[手机接码] {last_err}，立即取消退费")
            return "stop", last_err

        say(f"[手机接码] 短信已发送至 {phone_e164}，等待 HeroSMS 回传验证码（最多 {eff_sms_timeout}s）…")
        sms_code = _wait_provider_verification_code(
            phone_provider,
            timeout=eff_sms_timeout,
            stop_event=stop_event,
        )
        check_task_cancelled(stop_event)
        cleaned_code = re.sub(r"\D+", "", str(sms_code or ""))
        if not cleaned_code:
            last_err = f"手机号 {phone_e164} 在 {eff_sms_timeout}s 内未收到短信验证码"
            say(f"[手机接码] {last_err}，取消该号退费并切换下一个…")
            return "continue", last_err

        say(f"[手机接码] 已收到短信验证码 ({cleaned_code[:2]}****)，正在提交校验…")
        val_headers = _api_headers(
            ua,
            f"{AUTH}/phone-verification",
            device_id=did,
            lang=accept_lang,
            origin=AUTH,
            target_path="/api/accounts/phone-otp/validate",
        )
        val_resp = http.post(
            PHONE_OTP_VALIDATE_URL,
            data=json.dumps({"code": cleaned_code}),
            headers=val_headers,
            timeout=step_timeout,
        )
        v_status = int(getattr(val_resp, "status_code", 0) or 0)
        v_body = _resp_json(val_resp)
        if v_status in (200, 201):
            verified_ok = True
            try:
                phone_provider.finish()
            except Exception:
                pass
            merged_storage = state["active_storage"]
            try:
                merged_storage = _merge_storage_cookies(state["active_storage"], export_storage_state_json(http))
            except Exception:
                pass
            say(f"[手机接码] 手机号验证通过：{phone_e164}")
            return (
                "verified",
                {
                    "phone_status": "verified",
                    "phone_number": phone_e164,
                    "storage_state_json": merged_storage,
                    "refreshed_session": state["refreshed_session"],
                    "message": f"手机号接码验证成功 ({phone_e164})",
                },
            )

        err_txt = _extract_error_summary(val_resp, v_body)
        last_err = f"短信验证码校验失败 HTTP {v_status}: {err_txt}"
        say(f"[手机接码] {last_err}，取消激活并重试…")
        return "continue", last_err
    finally:
        if not verified_ok:
            _cancel_provider_activation(phone_provider)


def _run_phone_sms_verification_loop(
    *,
    state: dict[str, Any],
    http: Any,
    ua: str,
    did: str,
    accept_lang: str,
    add_phone_url: str,
    phone_provider: Any,
    eff_attempts: int,
    eff_country: int | None,
    eff_sms_timeout: int,
    step_timeout: float,
    account: Any,
    allow_protocol_relogin: bool,
    stop_event: threading.Event | None,
    say: Callable[[str], None],
) -> tuple[dict[str, Any] | None, bool, Any]:
    """Run up to *eff_attempts* HeroSMS phone activations; returns ``(result, need_inline_retry, resolved_provider)``."""
    resolved_provider = _resolve_phone_provider(phone_provider, log=say)
    if resolved_provider is None:
        raise ProtocolSecurityError("OpenAI 要求手机验证，但未配置 HeroSMS API Key（请在「设置与 2FA 工具」中配置）")

    say(f"[手机接码] OpenAI 要求手机验证（{urlparse(add_phone_url).path}），开始调用 HeroSMS 自动接码…")
    last_err = "unknown"
    for attempt in range(1, eff_attempts + 1):
        tag, payload = _attempt_single_phone_verification(
            attempt=attempt,
            eff_attempts=eff_attempts,
            state=state,
            http=http,
            ua=ua,
            did=did,
            accept_lang=accept_lang,
            add_phone_url=add_phone_url,
            phone_provider=resolved_provider,
            eff_country=eff_country,
            eff_sms_timeout=eff_sms_timeout,
            step_timeout=step_timeout,
            account=account,
            allow_protocol_relogin=allow_protocol_relogin,
            stop_event=stop_event,
            say=say,
        )
        if tag == "verified":
            return payload, False, resolved_provider
        last_err = str(payload or last_err)
        if tag == "retry_inline":
            return None, True, resolved_provider
        if tag == "stop":
            break

    raise ProtocolSecurityError(f"手机号接码验证失败（已尝试 {eff_attempts} 次）：{last_err}")


def verify_phone_via_protocol(
    *,
    account: Any,
    storage_state_json: str | dict[str, Any] = "",
    proxy_url: str = "",
    phone_provider: Any = None,
    country: int | None = None,
    max_attempts: int = 5,
    sms_timeout: int = 90,
    allow_protocol_relogin: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    session_factory: Callable[..., Any] | None = None,
    http_client: str = DEFAULT_BACKEND,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
) -> dict[str, Any]:
    """Pure-HTTP account phone verification (HeroSMS) for accounts gated by ``auth.openai.com/add-phone``.

    Walks ``https://auth.openai.com/codex/device`` with the account's auth cookies:
      - If OpenAI does NOT require ``/add-phone`` / ``/phone-verification``, returns
        ``phone_status="already_verified"`` immediately without consuming any SMS balance.
      - If OpenAI requires ``/add-phone``, requests a number from ``phone_provider``, calls
        ``POST /api/accounts/add-phone/send`` and ``POST /api/accounts/phone-otp/validate``,
        refunding/cancelling unsuccessful numbers automatically up to ``max_attempts`` tries.
    """
    say = log or (lambda _m: None)
    check_task_cancelled(stop_event)

    email = str(getattr(account, "email", "") or "").strip()
    totp_secret = extract_totp_secret(str(getattr(account, "openai_totp_secret", "") or ""))
    password = str(getattr(account, "openai_password", "") or "").strip()
    fp_profile, sticky_did = _resolve_fp(email, proxy_url)
    state: dict[str, Any] = {
        "active_storage": _normalize_storage_str(storage_state_json),
        "refreshed_session": {},
        "did_full_relogin": False,
        "inline_device_auth": False,
        "did_inline_device_auth": False,
    }
    if not state["active_storage"]:
        _relogin_for_phone_verify(
            state,
            reason="账号缺少历史 auth Cookie",
            account=account,
            proxy_url=proxy_url,
            allow_protocol_relogin=allow_protocol_relogin,
            stop_event=stop_event,
            http_client=http_client,
            say=say,
        )

    eff_attempts = max(1, min(10, int(max_attempts or 5)))
    eff_sms_timeout = max(20, min(240, int(sms_timeout or 90)))
    eff_country = int(country) if (country is not None and str(country).strip() != "" and int(country) > 0) else None
    active_provider = phone_provider

    for _auth_round in range(3):
        check_task_cancelled(stop_event)
        seed_storage = "" if state["inline_device_auth"] else state["active_storage"]
        http, did, ua = _build_http_with_cookies(
            seed_storage,
            proxy_url,
            fp_profile=fp_profile,
            sticky_did=sticky_did,
            include_auth_domain=True,
            session_factory=session_factory,
            http_client=http_client,
        )
        accept_lang, _oai_lang = _lang_pair(fp_profile)
        try:
            outcome_kind, payload, did = _probe_add_phone_requirement(
                state=state,
                http=http,
                ua=ua,
                did=did,
                accept_lang=accept_lang,
                email=email,
                password=password,
                totp_secret=totp_secret,
                account=account,
                allow_protocol_relogin=allow_protocol_relogin,
                step_timeout=step_timeout,
                stop_event=stop_event,
                say=say,
            )
            if outcome_kind == "already_verified":
                return payload
            if outcome_kind == "restart_inline":
                _close_quiet(http)
                http = None
                state["inline_device_auth"] = True
                state["did_inline_device_auth"] = True
                continue

            verified_res, need_inline_retry, active_provider = _run_phone_sms_verification_loop(
                state=state,
                http=http,
                ua=ua,
                did=did,
                accept_lang=accept_lang,
                add_phone_url=str(payload or ""),
                phone_provider=active_provider,
                eff_attempts=eff_attempts,
                eff_country=eff_country,
                eff_sms_timeout=eff_sms_timeout,
                step_timeout=step_timeout,
                account=account,
                allow_protocol_relogin=allow_protocol_relogin,
                stop_event=stop_event,
                say=say,
            )
            if verified_res is not None:
                return verified_res
            if need_inline_retry:
                _close_quiet(http)
                http = None
                state["inline_device_auth"] = True
                state["did_inline_device_auth"] = True
                continue
        finally:
            if http is not None:
                _close_quiet(http)

    raise ProtocolSecurityError("手机号接码验证未完成（超过认证重试上限）")
