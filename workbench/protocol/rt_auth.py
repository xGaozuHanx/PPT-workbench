"""Pure-HTTP OpenAI Refresh Token (RT) acquisition via Codex OAuth PKCE flow.

Strictly zero Playwright / Tkinter imports.

Flow aligned with Codex CLI OAuth PKCE:
  1. Generate PKCE ``code_verifier`` / ``code_challenge`` (S256) and ``state``,
     and build ``https://auth.openai.com/oauth/authorize`` with
     ``scope=openid email profile offline_access`` and ``redirect_uri=http://localhost:1455/auth/callback``.
  2. Walk ``auth.openai.com`` redirects & interstitials using the account's saved
     session cookies (auto-refreshing via pure-HTTP protocol login if cookies are
     missing/expired):
     - ``/choose-an-account`` -> ``_select_callback_account``
     - ``/mfa-challenge/<id>`` -> ``_complete_totp_challenge`` (when TOTP secret is saved)
     - ``/workspace`` / ``/sign-in-with-chatgpt/codex/consent`` -> ``_select_workspace``
       (prefers active Team/organization workspace when present, otherwise personal)
  3. Capture the ``302`` redirect to ``http://localhost:1455/auth/callback?code=...``
     (never dialing localhost) and exchange ``code`` + ``code_verifier`` via
     ``POST https://auth.openai.com/oauth/token`` for ``refresh_token`` (RT).
  4. If OpenAI enforces Cloudflare / unrecognized UI challenge, raise
     ``RtAuthNeedsBrowserError`` carrying any refreshed session so the task engine
     can fall back to Playwright browser RT authorization.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from core.app_models import MailAccount
from core.core_utils import pkce_code_challenge, random_urlsafe_string
from adapters.openai_auth import DEFAULT_CLIENT_ID, DEFAULT_REDIRECT_URI
from engines.protocol_login_core import login_account_via_protocol
from engines.protocol_login_core.adapter import _has_mailbox_otp_source
from engines.protocol_login_core.fingerprint_store import (
    resolve_sticky_profile_dict,
)
from engines.protocol_login_core.http_backend import DEFAULT_BACKEND
from engines.protocol_login_core.login_helpers import _api_headers
from engines.protocol_login_core.protocol_login import (
    AUTH,
    CHATGPT,
    DEFAULT_LOGIN_RETRY_COUNT,
    DEFAULT_STEP_TIMEOUT,
    ProtocolLoginCancelled,
    ProtocolLoginError,
    _complete_email_otp_challenge,
    _complete_totp_challenge,
    _get_with_retry,
    _is_workspace_interstitial_path,
    _json,
    _lang_pair,
    _mfa_challenge,
    _nav_headers,
    _select_callback_account,
    _select_workspace,
    create_login_session,
    export_storage_state_json,
    extract_totp_secret,
)
from core.task_control import TaskCancelledError, check_task_cancelled

from .device_auth import (
    _extract_device_id,
    _has_auth_session_cookies,
    _inspect_workspace_device_auth_state,
    _parse_storage_cookies,
    _seed_cookies_into_http,
)

# Prefer standard OIDC token endpoint first; keep legacy path as fallback
RT_TOKEN_ENDPOINTS: tuple[str, ...] = (
    f"{AUTH}/oauth/token",
    f"{AUTH}/api/oauth/oauth2/token",
)


class RtAuthError(RuntimeError):
    """Raised when RT acquisition fails cleanly."""


class RtRefreshError(RtAuthError):
    """Raised when exchanging an existing RT for a fresh Access Token fails."""

    def __init__(self, message: str, *, invalid_grant: bool = False) -> None:
        super().__init__(message)
        self.invalid_grant = bool(invalid_grant)


class RtAuthNeedsBrowserError(RtAuthError):
    """Raised when pure-HTTP RT flow hits Cloudflare or an unknown page and should fall back to Playwright."""

    def __init__(self, message: str, *, refreshed_session: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.refreshed_session: dict[str, Any] = dict(refreshed_session or {})


def _build_pkce_authorize_url(
    email: str,
    *,
    code_challenge: str,
    state: str,
    client_id: str = DEFAULT_CLIENT_ID,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    include_login_prompt: bool = False,
) -> str:
    params: dict[str, str] = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": "openid email profile offline_access",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "id_token_add_organizations": "true",
        "codex_cli_simplified_flow": "true",
    }
    if email:
        params["login_hint"] = email
    if include_login_prompt:
        params["prompt"] = "login"
    return f"{AUTH}/oauth/authorize?{urlencode(params)}"


def _extract_callback_code(url: str, expected_state: str = "") -> tuple[str, str]:
    """Return ``(code, error_desc)`` if *url* is the localhost OAuth callback, else ``("", "")``."""
    raw = str(url or "").strip()
    if not raw.startswith(DEFAULT_REDIRECT_URI):
        return "", ""
    parsed = urlparse(raw)
    qs = parse_qs(parsed.query)
    err = str((qs.get("error") or [""])[0]).strip()
    err_desc = str((qs.get("error_description") or [""])[0]).strip()
    if err:
        return "", f"{err}: {err_desc}" if err_desc else err
    code = str((qs.get("code") or [""])[0]).strip()
    state = str((qs.get("state") or [""])[0]).strip()
    if expected_state and state != expected_state:
        return "", "OAuth state 不匹配"
    return code, ""


def _decode_jwt_exp(token: str) -> int:
    parts = str(token or "").strip().split(".")
    if len(parts) < 2:
        return 0
    try:
        seg = parts[1]
        seg += "=" * ((4 - len(seg) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(seg.encode("ascii")).decode("utf-8"))
        if isinstance(payload, dict):
            return max(0, int(payload.get("exp") or 0))
    except Exception:
        return 0
    return 0


def _exchange_code_for_rt(
    http: Any,
    *,
    code: str,
    code_verifier: str,
    ua: str,
    accept_lang: str,
    timeout: float,
    client_id: str = DEFAULT_CLIENT_ID,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
) -> dict[str, Any]:
    form_body = urlencode(
        {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": str(code),
            "redirect_uri": redirect_uri,
            "code_verifier": str(code_verifier),
        }
    )
    headers = {
        "user-agent": ua,
        "accept": "application/json",
        "accept-language": accept_lang,
        "content-type": "application/x-www-form-urlencoded",
        "origin": AUTH,
        "referer": f"{AUTH}/",
    }
    last_err = ""
    for endpoint in RT_TOKEN_ENDPOINTS:
        try:
            resp = http.post(endpoint, data=form_body, headers=headers, timeout=timeout)
            status = int(getattr(resp, "status_code", 0) or 0)
            body = _json(resp)
            if 200 <= status < 300 and isinstance(body, dict):
                rt = str(body.get("refresh_token") or "").strip()
                if rt:
                    return body
                last_err = f"{endpoint} HTTP {status} 响应缺少 refresh_token"
                # Single-use authorization_code may already be consumed on 2xx; never replay on another endpoint.
                break
            err_msg = ""
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict):
                    err_msg = str(err.get("message") or err.get("code") or "")
                else:
                    err_msg = str(body.get("error_description") or err or body.get("detail") or "")
            last_err = f"{endpoint} HTTP {status} {err_msg[:160]}".strip()
            if status in (404, 405):
                continue
            break
        except Exception as exc:
            last_err = f"{endpoint} {exc}"
            # Network timeout/reset after dispatch may have consumed the single-use code; stop safely.
            break
    raise RtAuthError(f"OAuth Code 换取 Refresh Token 失败: {last_err[:280]}")


def _refresh_rt_auth_session(
    state: dict[str, Any],
    *,
    account: MailAccount,
    proxy_url: str,
    auto_relogin: bool,
    allow_cookie_refresh: bool,
    stop_event: threading.Event | None,
    http_client: str,
    say: Callable[[str], None],
) -> None:
    """Refresh auth.openai.com cookies via pure-HTTP protocol login and update *state*."""
    if not auto_relogin:
        raise RtAuthError("账号缺少有效的 auth.openai.com 会话，请先执行纯 HTTP 协议登录")
    say("[协议RT] 账号缺少有效登录态，先执行纯 HTTP 协议登录刷新 Session…")
    try:
        refreshed = login_account_via_protocol(
            account,
            proxy_url,
            log=say,
            stop_event=stop_event,
            existing_storage_state_json=state["storage_state_json"] if allow_cookie_refresh else "",
            allow_cookie_refresh=allow_cookie_refresh,
            http_client=http_client,
        )
    except ProtocolLoginCancelled:
        raise TaskCancelledError() from None
    except ProtocolLoginError as exc:
        raise RtAuthError(f"协议重登失败，无法继续获取 RT: {exc}") from exc
    state["refreshed_session"] = dict(refreshed or {})
    state["storage_state_json"] = str(
        state["refreshed_session"].get("storage_state_json") or state["storage_state_json"]
    )
    state["cookies"] = _parse_storage_cookies(state["storage_state_json"])
    if not allow_cookie_refresh:
        state["did_full_relogin"] = True


def _build_rt_auth_otp_provider(
    account: MailAccount,
    *,
    email_otp_provider: Callable[[float], str] | None,
    proxy_url: str,
    stop_event: threading.Event | None,
    say: Callable[[str], None],
) -> tuple[Callable[[float], str] | None, list[Any]]:
    """Return ``(otp_provider, reader_box)`` for 2FA -> email OTP handoffs."""
    otp_reader_box: list[Any] = []
    if callable(email_otp_provider):
        return email_otp_provider, otp_reader_box
    if not _has_mailbox_otp_source(account):
        return None, otp_reader_box

    def _default_fetch_email_otp(min_ts: float) -> str:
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
        return str(
            otp_reader_box[0].wait_for_code(
                min_ts,
                timeout=120,
                timestamp_grace_seconds=2,
            )
            or ""
        )

    return _default_fetch_email_otp, otp_reader_box


def _try_rt_inline_password_verify(
    *,
    http: Any,
    ua: str,
    did: str,
    url: str,
    password_raw: str,
    oauth_state: str,
    accept_lang: str,
    eff_timeout: float,
    say: Callable[[str], None],
) -> tuple[str, str, dict[str, Any] | None]:
    """Submit inline password verification on ``/log-in/password``; returns ``(auth_code, next_url, step_data)``."""
    say("[协议RT] OAuth 授权页要求密码校验（/log-in/password），正在原地提交密码…")
    pv_resp = http.post(
        f"{AUTH}/api/accounts/password/verify",
        data=json.dumps({"password": password_raw}),
        headers=_api_headers(
            ua,
            url,
            did,
            lang=accept_lang,
            origin=AUTH,
            target_path="/api/accounts/password/verify",
        ),
        timeout=eff_timeout,
    )
    pv_status = int(getattr(pv_resp, "status_code", 0) or 0)
    pv_data = _json(pv_resp)
    if 200 <= pv_status < 300 and isinstance(pv_data, dict):
        pv_next = str(pv_data.get("continue_url") or "").strip()
        if pv_next:
            pv_next = urljoin(url, pv_next)
            cb_code, cb_err = _extract_callback_code(pv_next, oauth_state)
            if cb_err:
                raise RtAuthError(f"OAuth 授权回调返回错误: {cb_err}")
            if cb_code:
                return cb_code, "", pv_data
            return "", pv_next, pv_data
    say(f"[协议RT] 原地密码校验返回 HTTP {pv_status}，回退完整协议重登…")
    return "", "", pv_data if isinstance(pv_data, dict) else None


def _handle_rt_auth_mfa(
    *,
    ua: str,
    http: Any,
    did: str,
    url: str,
    resp: Any,
    totp_secret: str,
    accept_lang: str,
    eff_timeout: float,
    eff_otp_provider: Callable[[float], str] | None,
    cancel_check: Callable[[], bool] | None,
    stop_event: threading.Event | None,
    say: Callable[[str], None],
) -> tuple[str, str, dict[str, Any] | None] | None:
    """Resolve ``/mfa-challenge/`` (and optional email OTP handoff); returns ``(next_url, referer, step_data)``."""
    fid = _mfa_challenge(url, _json(resp))
    if not fid:
        return None
    say("[协议RT] 检测到 2FA 挑战，自动提交 TOTP 验证码…")
    mfa_started_ts = time.time() - 5.0
    mfa_data: dict[str, Any] = {}
    mfa_kind, mfa_next = _complete_totp_challenge(
        ua,
        http,
        fid,
        totp_secret,
        url,
        lang=accept_lang,
        step_timeout=eff_timeout,
        retry_count=DEFAULT_LOGIN_RETRY_COUNT,
        say=say,
        response_data_out=mfa_data,
        cancel_requested=cancel_check,
        stop_event=stop_event,
    )
    next_step_data: dict[str, Any] | None = mfa_data or None
    if "email" in mfa_kind or "/email-verification" in mfa_next.lower() or "email-otp" in mfa_next.lower():
        if callable(eff_otp_provider):
            say("[协议RT] 2FA 后触发邮箱验证码，正在接力验证…")
            _ek, e_next, e_data = _complete_email_otp_challenge(
                ua,
                http,
                eff_otp_provider,
                mfa_next or f"{AUTH}/email-verification",
                device_id=did,
                lang=accept_lang,
                min_timestamp=mfa_started_ts,
                step_timeout=eff_timeout,
                trigger_send=("email-otp/send" in mfa_next.lower()),
                say=say,
            )
            if isinstance(e_data, dict) and e_data:
                next_step_data = e_data
            if e_next:
                return e_next, (mfa_next or url), next_step_data
        raise RtAuthError("2FA 后 OpenAI 要求邮箱验证码，请先重新协议登录")
    if mfa_next:
        return mfa_next, url, next_step_data
    return "", url, next_step_data


def _walk_rt_oauth_to_code(
    *,
    state: dict[str, Any],
    http: Any,
    ua: str,
    did: str,
    entry_url: str,
    oauth_state: str,
    password_raw: str,
    totp_secret: str,
    accept_lang: str,
    oai_lang: str,
    eff_timeout: float,
    auto_relogin: bool,
    eff_otp_provider: Callable[[float], str] | None,
    cancel_check: Callable[[], bool] | None,
    stop_event: threading.Event | None,
    say: Callable[[str], None],
) -> dict[str, str]:
    """Walk PKCE OAuth redirects & interstitials until localhost callback ``code`` or relogin."""
    url = entry_url
    referer = f"{CHATGPT}/"
    prev_host = "chatgpt.com"
    visited_interstitials: set[str] = set()
    password_resolved = False
    mfa_resolved = False
    step_data: dict[str, Any] = {}
    res = {
        "restart_reason": "",
        "auth_code": "",
        "chosen_ws_id": "",
        "chosen_ws_name": "",
        "chosen_ws_kind": "",
    }

    for _hop in range(18):
        check_task_cancelled(stop_event)
        cb_code, cb_err = _extract_callback_code(url, oauth_state)
        if cb_err:
            raise RtAuthError(f"OAuth 授权回调返回错误: {cb_err}")
        if cb_code:
            res["auth_code"] = cb_code
            return res

        parsed = urlparse(url)
        host = (parsed.netloc or "").lower()
        norm_path = (parsed.path or "/").rstrip("/") or "/"
        site = (
            "same-origin"
            if prev_host == host
            else ("same-site" if prev_host.endswith("openai.com") and host.endswith("openai.com") else "none")
        )
        resp = _get_with_retry(
            http,
            url,
            headers=_nav_headers(ua, referer, site, lang=accept_lang),
            allow_redirects=False,
            timeout=eff_timeout,
            retries=DEFAULT_LOGIN_RETRY_COUNT,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        loc = str(resp.headers.get("Location") or resp.headers.get("location") or "").strip()

        if status == 403 and (
            str(resp.headers.get("cf-mitigated") or "").lower() == "challenge"
            or "just a moment" in str(getattr(resp, "text", "") or "").lower()
        ):
            raise RtAuthNeedsBrowserError(
                "纯 HTTP 访问 OAuth 授权页遇到 Cloudflare 挑战，需切浏览器完成",
                refreshed_session=state["refreshed_session"],
            )

        if status in (301, 302, 303, 307, 308) and loc:
            next_url = urljoin(url, loc)
            cb_code, cb_err = _extract_callback_code(next_url, oauth_state)
            if cb_err:
                raise RtAuthError(f"OAuth 授权回调返回错误: {cb_err}")
            if cb_code:
                res["auth_code"] = cb_code
                return res
            referer = f"{parsed.scheme or 'https'}://{host}/" if host else referer
            prev_host = host or prev_host
            url = next_url
            continue

        if status >= 400:
            raise RtAuthError(f"打开 OAuth 授权页失败: HTTP {status} ({norm_path})")

        if norm_path == "/log-in/password" and password_raw and not password_resolved:
            password_resolved = True
            pv_code, pv_next, pv_data = _try_rt_inline_password_verify(
                http=http,
                ua=ua,
                did=did,
                url=url,
                password_raw=password_raw,
                oauth_state=oauth_state,
                accept_lang=accept_lang,
                eff_timeout=eff_timeout,
                say=say,
            )
            if pv_data:
                step_data = pv_data
            if pv_code:
                res["auth_code"] = pv_code
                return res
            if pv_next:
                referer = url
                prev_host = host or prev_host
                url = pv_next
                continue

        if norm_path in ("/log-in", "/create-account") or norm_path.startswith("/log-in/") or "/email-verification" in norm_path.lower():
            if auto_relogin and not state["did_full_relogin"]:
                say(f"[协议RT] auth.openai.com 会话已过期（落点 {norm_path}），触发完整协议重登…")
                res["restart_reason"] = "relogin"
                return res
            raise RtAuthError(f"账号登录态已过期（停在 {norm_path}），请先执行纯 HTTP 协议登录")

        if "/add-phone" in norm_path.lower() or "/phone-verification" in norm_path.lower():
            raise RtAuthError("OpenAI 要求手机验证，无法自动获取 RT")

        if "/mfa-challenge/" in norm_path.lower() and totp_secret and not mfa_resolved:
            mfa_out = _handle_rt_auth_mfa(
                ua=ua,
                http=http,
                did=did,
                url=url,
                resp=resp,
                totp_secret=totp_secret,
                accept_lang=accept_lang,
                eff_timeout=eff_timeout,
                eff_otp_provider=eff_otp_provider,
                cancel_check=cancel_check,
                stop_event=stop_event,
                say=say,
            )
            if mfa_out is not None:
                mfa_resolved = True
                mfa_next, mfa_ref, mfa_step = mfa_out
                if mfa_step:
                    step_data = mfa_step
                if mfa_next:
                    referer = mfa_ref
                    prev_host = host or prev_host
                    url = mfa_next
                    continue

        html = str(getattr(resp, "text", "") or "")
        if status == 200 and host.endswith("auth.openai.com") and url not in visited_interstitials:
            if norm_path == "/choose-an-account":
                visited_interstitials.add(url)
                say("[协议RT] 选择账号会话…")
                sel_data: dict[str, Any] = {}
                nxt = _select_callback_account(
                    ua, http, url, html, lang=accept_lang, step_timeout=eff_timeout, response_data_out=sel_data
                )
                if sel_data:
                    step_data = sel_data
                if nxt:
                    referer = url
                    prev_host = host or prev_host
                    url = nxt
                    continue
            elif _is_workspace_interstitial_path(norm_path):
                visited_interstitials.add(url)
                ws_id, ws_kind, _dev_flag, ws_name = _inspect_workspace_device_auth_state(
                    http, html=html, step_data=step_data
                )
                if ws_id:
                    res["chosen_ws_id"] = ws_id
                    res["chosen_ws_name"] = ws_name
                    res["chosen_ws_kind"] = ws_kind or ""
                    ws_label = f"{ws_name} ({ws_kind or 'workspace'})" if ws_name else (ws_kind or ws_id[:8])
                    say(f"[协议RT] 确认授权工作区：{ws_label}…")
                    nxt = _select_workspace(
                        ua,
                        http,
                        did,
                        url,
                        lang=accept_lang,
                        oai_language=oai_lang,
                        html=html,
                        step_data=step_data,
                        workspace_id=ws_id,
                        step_timeout=eff_timeout,
                    )
                    if nxt:
                        referer = url
                        prev_host = host or prev_host
                        url = nxt
                        continue

        raise RtAuthNeedsBrowserError(
            f"纯 HTTP RT 授权停在未识别页面（{norm_path} HTTP {status}），需切浏览器处理",
            refreshed_session=state["refreshed_session"],
        )

    return res


def _execute_rt_auth_attempt(
    *,
    state: dict[str, Any],
    account: MailAccount,
    email: str,
    fp_profile: dict[str, str],
    fp_device_id: str,
    proxy_url: str,
    http_client: str,
    eff_timeout: float,
    totp_secret: str,
    auto_relogin: bool,
    eff_otp_provider: Callable[[float], str] | None,
    cancel_check: Callable[[], bool] | None,
    stop_event: threading.Event | None,
    session_factory: Callable[..., Any] | None,
    say: Callable[[str], None],
) -> dict[str, Any] | None:
    """Run one pure-HTTP PKCE RT acquisition attempt; returns result dict or ``None`` to retry."""
    did = _extract_device_id(state["cookies"], fp_device_id)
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
    accept_lang, oai_lang = _lang_pair(fp_profile)
    code_verifier = random_urlsafe_string(64)
    code_challenge = pkce_code_challenge(code_verifier)
    oauth_state = random_urlsafe_string(24)
    entry_url = _build_pkce_authorize_url(
        email,
        code_challenge=code_challenge,
        state=oauth_state,
    )

    try:
        _seed_cookies_into_http(http, state["cookies"], did)
        say("[协议RT] 发起纯 HTTP Codex OAuth PKCE 授权…")
        walk = _walk_rt_oauth_to_code(
            state=state,
            http=http,
            ua=ua,
            did=did,
            entry_url=entry_url,
            oauth_state=oauth_state,
            password_raw=str(getattr(account, "openai_password", "") or "").strip(),
            totp_secret=totp_secret,
            accept_lang=accept_lang,
            oai_lang=oai_lang,
            eff_timeout=eff_timeout,
            auto_relogin=auto_relogin,
            eff_otp_provider=eff_otp_provider,
            cancel_check=cancel_check,
            stop_event=stop_event,
            say=say,
        )
        if walk["restart_reason"] == "relogin":
            _refresh_rt_auth_session(
                state,
                account=account,
                proxy_url=proxy_url,
                auto_relogin=auto_relogin,
                allow_cookie_refresh=False,
                stop_event=stop_event,
                http_client=http_client,
                say=say,
            )
            return None

        if not walk["auth_code"]:
            raise RtAuthNeedsBrowserError(
                "纯 HTTP RT 授权未能获取回调 authorization_code，需切浏览器处理",
                refreshed_session=state["refreshed_session"],
            )

        say("[协议RT] 已取得 OAuth 授权码，正在纯 HTTP 换取 Refresh Token (RT)…")
        token_data = _exchange_code_for_rt(
            http,
            code=walk["auth_code"],
            code_verifier=code_verifier,
            ua=ua,
            accept_lang=accept_lang,
            timeout=eff_timeout,
        )
        rt = str(token_data.get("refresh_token") or "").strip()
        if not rt:
            raise RtAuthError("OAuth Token 响应未返回 refresh_token")

        try:
            latest_storage = export_storage_state_json(http)
        except Exception:
            latest_storage = state["storage_state_json"]

        say("[协议RT] 纯 HTTP 获取 Refresh Token (RT) 成功（密钥不写入日志）")
        return {
            "status": "authorized",
            "mode": "protocol",
            "refresh_token": rt,
            "oauth_access_token": str(token_data.get("access_token") or "").strip(),
            "id_token": str(token_data.get("id_token") or "").strip(),
            "expires_in": token_data.get("expires_in"),
            "workspace_id": walk["chosen_ws_id"],
            "workspace_name": walk["chosen_ws_name"],
            "workspace_kind": walk["chosen_ws_kind"],
            "storage_state_json": latest_storage or state["storage_state_json"],
            "refreshed_session": state["refreshed_session"],
        }
    finally:
        try:
            http.close()
        except Exception:
            pass


def authorize_rt_via_protocol(
    account: MailAccount,
    session_payload: dict[str, Any] | None,
    *,
    proxy_url: str = "",
    auto_relogin: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    http_client: str = DEFAULT_BACKEND,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    session_factory: Callable[..., Any] | None = None,
    email_otp_provider: Callable[[float], str] | None = None,
) -> dict[str, Any]:
    """Obtain an OpenAI OAuth ``refresh_token`` (RT) purely over HTTP via PKCE."""
    say = log or (lambda _m: None)
    check_task_cancelled(stop_event)

    email = str(getattr(account, "email", "") or "").strip()
    if not email:
        raise RtAuthError("账号缺少邮箱地址")

    sess_in = dict(session_payload or {})
    storage_state_json = str(sess_in.get("storage_state_json") or "")
    state: dict[str, Any] = {
        "storage_state_json": storage_state_json,
        "cookies": _parse_storage_cookies(storage_state_json),
        "refreshed_session": {},
        "did_full_relogin": False,
    }
    if not _has_auth_session_cookies(state["cookies"]):
        _refresh_rt_auth_session(
            state,
            account=account,
            proxy_url=proxy_url,
            auto_relogin=auto_relogin,
            allow_cookie_refresh=False,
            stop_event=stop_event,
            http_client=http_client,
            say=say,
        )

    fp_profile, fp_device_id = resolve_sticky_profile_dict(email=email)
    eff_otp_provider, otp_reader_box = _build_rt_auth_otp_provider(
        account,
        email_otp_provider=email_otp_provider,
        proxy_url=proxy_url,
        stop_event=stop_event,
        say=say,
    )
    cancel_check = (lambda: bool(stop_event.is_set())) if stop_event is not None else None
    totp_raw = str(getattr(account, "openai_totp_secret", "") or "").strip()
    totp_secret = extract_totp_secret(totp_raw) if totp_raw else ""
    eff_timeout = max(5.0, min(90.0, float(step_timeout or DEFAULT_STEP_TIMEOUT)))

    try:
        for _attempt in range(3):
            check_task_cancelled(stop_event)
            result = _execute_rt_auth_attempt(
                state=state,
                account=account,
                email=email,
                fp_profile=fp_profile,
                fp_device_id=fp_device_id,
                proxy_url=proxy_url,
                http_client=http_client,
                eff_timeout=eff_timeout,
                totp_secret=totp_secret,
                auto_relogin=auto_relogin,
                eff_otp_provider=eff_otp_provider,
                cancel_check=cancel_check,
                stop_event=stop_event,
                session_factory=session_factory,
                say=say,
            )
            if result is not None:
                return result
        raise RtAuthError("纯 HTTP 获取 RT 重试次数超限")
    finally:
        for reader in otp_reader_box:
            try:
                reader.close()
            except Exception:
                pass


_RT_INVALID_GRANT_MARKERS: tuple[str, ...] = (
    "invalid_grant",
    "refresh_token_reused",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "token_revoked",
    "invalid_refresh_token",
)


def refresh_access_token_via_rt(
    openai_rt: str,
    *,
    email: str = "",
    proxy_url: str = "",
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    http_client: str = DEFAULT_BACKEND,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    client_id: str = DEFAULT_CLIENT_ID,
    session_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Exchange a stored OpenAI ``refresh_token`` (``rt_...``) for a fresh Access Token over pure HTTP.

    OpenAI rotates refresh tokens on use; callers MUST persist the returned
    ``refresh_token`` immediately so subsequent refreshes keep working.
    """
    say = log or (lambda _m: None)
    check_task_cancelled(stop_event)

    rt = str(openai_rt or "").strip()
    if not rt or not rt.startswith(("rt_", "rt.")):
        raise RtRefreshError("账号缺少有效的 OpenAI Refresh Token (rt_... / rt.1...)", invalid_grant=True)

    fp_profile, fp_device_id = resolve_sticky_profile_dict(email=email or rt[:24])

    eff_timeout = max(10.0, float(step_timeout or DEFAULT_STEP_TIMEOUT))
    if session_factory is not None:
        http = session_factory(proxy_url, device_id=fp_device_id, fingerprint_profile=fp_profile)
    else:
        http = create_login_session(
            proxy_url,
            device_id=fp_device_id,
            fingerprint_profile=fp_profile,
            http_client=http_client,
        )
    ua = str(getattr(http, "headers", {}).get("user-agent") or "").strip() or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    accept_lang, _oai_lang = _lang_pair(fp_profile)

    form_body = urlencode(
        {
            "grant_type": "refresh_token",
            "client_id": str(client_id or DEFAULT_CLIENT_ID),
            "refresh_token": rt,
        }
    )
    headers = {
        "user-agent": ua,
        "accept": "application/json",
        "accept-language": accept_lang,
        "content-type": "application/x-www-form-urlencoded",
        "origin": AUTH,
        "referer": f"{AUTH}/",
    }

    last_err = ""
    try:
        for endpoint in RT_TOKEN_ENDPOINTS:
            check_task_cancelled(stop_event)
            try:
                resp = http.post(endpoint, data=form_body, headers=headers, timeout=eff_timeout)
            except TaskCancelledError:
                raise
            except Exception as exc:
                last_err = f"{endpoint} {exc}"
                # Never replay a single-use refresh_token after an uncertain transport failure,
                # otherwise OpenAI refresh_token_reused protection can revoke the entire token family.
                break

            status = int(getattr(resp, "status_code", 0) or 0)
            body = _json(resp)
            if 200 <= status < 300 and isinstance(body, dict):
                new_at = str(body.get("access_token") or "").strip()
                if new_at:
                    new_rt = str(body.get("refresh_token") or rt).strip() or rt
                    rotated = new_rt != rt
                    try:
                        expires_in = max(0, int(body.get("expires_in") or 0))
                    except (TypeError, ValueError):
                        expires_in = 0
                    token_exp = _decode_jwt_exp(new_at)
                    if not token_exp and expires_in > 0:
                        token_exp = int(time.time()) + expires_in
                    say(
                        "[RT刷新] 已用 RT 换取全新 Access Token"
                        + ("（RT 已自动轮转更新）" if rotated else "")
                    )
                    return {
                        "access_token": new_at,
                        "refresh_token": new_rt,
                        "openai_rt": new_rt,
                        "rt_rotated": rotated,
                        "id_token": str(body.get("id_token") or "").strip(),
                        "expires_in": expires_in,
                        "token_exp": token_exp,
                        "endpoint": endpoint,
                    }
                last_err = f"{endpoint} HTTP {status} 响应缺少 access_token"
                # 2xx response may already have rotated the RT server-side; do not replay.
                break

            err_code = ""
            err_msg = ""
            if isinstance(body, dict):
                err = body.get("error")
                if isinstance(err, dict):
                    err_code = str(err.get("code") or err.get("type") or "")
                    err_msg = str(err.get("message") or err_code or "")
                else:
                    err_code = str(err or "")
                    err_msg = str(body.get("error_description") or err_code or body.get("detail") or "")
            raw_hint = f"{err_code} {err_msg}".strip()
            lowered = raw_hint.lower()
            if status in (400, 401, 403) and any(m in lowered for m in _RT_INVALID_GRANT_MARKERS):
                raise RtRefreshError(
                    f"RT 已失效或已在别处轮转 ({raw_hint[:120] or f'HTTP {status}'})，请重新获取 RT",
                    invalid_grant=True,
                )
            last_err = f"{endpoint} HTTP {status} {raw_hint[:160]}".strip()
            if status in (404, 405):
                continue
            break

        raise RtRefreshError(f"RT 刷新 Access Token 失败: {last_err[:280]}")
    finally:
        try:
            http.close()
        except Exception:
            pass
