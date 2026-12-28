"""Pure-HTTP OpenAI Device Code authorization (Scenario A: approve external user code).

Strictly zero Playwright / Tkinter imports.

Flow aligned with live ``https://auth.openai.com/codex/device``:
  1. ``GET https://auth.openai.com/codex/device`` (or ``/basispoints/device`` for Office)
     -> ``302 /api/accounts/deviceauth/authorize`` (sets ``oai-device-auth`` cookie)
     -> ``307 /oauth/authorize?...&redirect_uri=https://auth.openai.com/deviceauth/callback``
  2. Walk ``auth.openai.com`` interstitials using the account's saved cookies
     (auto-refreshing via pure-HTTP protocol login if cookies are missing/expired):
     - ``/choose-an-account`` -> ``_select_callback_account``
     - ``/mfa-challenge/<id>`` -> ``_complete_totp_challenge`` (when TOTP secret is saved)
     - ``/sign-in-with-chatgpt/codex/consent`` / ``/workspace`` -> inspect
       ``beta_settings.codex_device_code_auth`` (auto-enabling via ChatGPT user settings
       when personal workspace has it disabled) and submit ``/api/accounts/workspace/select``
  3. On ``/deviceauth/callback?code=<W>&state=<P>``, submit
     ``POST https://auth.openai.com/api/accounts/deviceauth/authorize_code`` with
     ``decision=grant``, ``device_code``, ``user_code``, ``authorization_code``, ``state``.
  4. If OpenAI enforces Sentinel / Cloudflare challenge on ``authorize_code``, raise
     ``DeviceAuthNeedsBrowserError`` carrying any refreshed session so the task engine can
     seamlessly fall back to Playwright browser approval.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
import uuid
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse

from core.app_models import MailAccount
from engines.protocol_login_core import login_account_via_protocol
from engines.protocol_login_core.adapter import _has_mailbox_otp_source
from engines.protocol_login_core.fingerprint_store import (
    resolve_sticky_profile_dict,
)
from engines.protocol_login_core.http_backend import DEFAULT_BACKEND
from engines.protocol_login_core.protocol_login import (
    AUTH,
    CHATGPT,
    DEFAULT_LOGIN_RETRY_COUNT,
    DEFAULT_STEP_TIMEOUT,
    ProtocolLoginCancelled,
    ProtocolLoginError,
    _STALE_CF_COOKIES,
    _api_headers,
    _complete_email_otp_challenge,
    _complete_totp_challenge,
    _cookie,
    _get_with_retry,
    _is_workspace_interstitial_path,
    _json,
    _lang_pair,
    _mfa_challenge,
    _nav_headers,
    _seed_device_cookie,
    _select_callback_account,
    _select_workspace,
    _workspace_id,
    account_id_from_access_token,
    create_login_session,
    export_storage_state_json,
    extract_totp_secret,
)
from core.device_auth_utils import (  # noqa: F401
    CODEX_DEVICE_URL,
    DEVICE_AUTHORIZE_CODE_URL,
    OFFICE_CLIENT_ID,
    OFFICE_DEVICE_URL,
    _COMPACT_CODE_RE,
    _DEVICEAUTH_ERROR_MAP,
    _HYPHEN_CODE_RE,
    detect_device_client,
    format_deviceauth_error,
    normalize_device_user_code,
)
from core.task_control import TaskCancelledError, check_task_cancelled


class DeviceAuthError(RuntimeError):
    """Raised when device code authorization fails cleanly."""


class DeviceAuthNeedsBrowserError(DeviceAuthError):
    """Raised when pure-HTTP device auth hits Sentinel / Cloudflare and should fall back to Playwright."""

    def __init__(self, message: str, *, refreshed_session: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.refreshed_session: dict[str, Any] = dict(refreshed_session or {})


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


def _has_auth_session_cookies(cookies: list[dict[str, Any]]) -> bool:
    for c in cookies:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "")
        dom = str(c.get("domain") or "").lower()
        if "openai.com" in dom and (
            name.startswith("__Host-usc_")
            or name.startswith("usc_")
            or name in {"__Host-unified_session_manifest", "unified_session_manifest", "oai-sc", "login_session"}
        ):
            return True
    return False


def _extract_device_id(cookies: list[dict[str, Any]], fallback: str = "") -> str:
    for c in cookies:
        if isinstance(c, dict) and str(c.get("name") or "") == "oai-did":
            val = str(c.get("value") or "").strip()
            if val:
                return val
    return fallback or str(uuid.uuid4())


def _seed_cookies_into_http(http: Any, cookies: list[dict[str, Any]], device_id: str) -> None:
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
    _seed_device_cookie(http, device_id, include_auth_domain=True)


def _decode_client_auth_session(http: Any) -> dict[str, Any]:
    raw = _cookie(http, "oai-client-auth-session", domain_suffix="openai.com") or _cookie(
        http, "oai-client-auth-session"
    )
    if not raw:
        return {}
    cleaned = unquote(raw).strip().strip('"')
    for segment in cleaned.split(".")[:2]:
        try:
            data = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return {}


def _inspect_workspace_device_auth_state(
    http: Any,
    html: str = "",
    step_data: dict[str, Any] | None = None,
    preferred_workspace_id: str = "",
) -> tuple[str, str | None, bool | None, str]:
    """Inspect workspaces in ``step_data``, ``oai-client-auth-session`` cookie, or consent HTML.

    Returns ``(workspace_id, workspace_kind, codex_device_code_auth_enabled, workspace_name)``.
    For Codex / external device code authorization, active Team/organization workspaces are
    strictly preferred over free personal workspaces so Team accounts do not get authorized
    as ``Codex Free``.
    """
    data = _decode_client_auth_session(http)
    workspaces: list[dict[str, Any]] = []
    sd = step_data if isinstance(step_data, dict) else {}
    sd_page = sd.get("page") if isinstance(sd.get("page"), dict) else {}
    sd_payload = sd_page.get("payload") if isinstance(sd_page.get("payload"), dict) else {}
    sd_sess = sd.get("oai-client-auth-session") if isinstance(sd.get("oai-client-auth-session"), dict) else {}
    for holder in (
        sd,
        sd_payload,
        sd_page,
        sd_sess,
        data,
        data.get("page") if isinstance(data.get("page"), dict) else {},
    ):
        if isinstance(holder, dict) and isinstance(holder.get("workspaces"), list):
            workspaces = [w for w in holder["workspaces"] if isinstance(w, dict) and w.get("id")]
            if workspaces:
                break

    if workspaces:
        def _enabled(w: dict[str, Any]) -> bool | None:
            for container in (w.get("settings"), w.get("beta_settings"), w):
                if not isinstance(container, dict):
                    continue
                for key in ("enable_device_code_auth", "codex_device_code_auth"):
                    if key in container and container.get(key) is not None:
                        return bool(container.get(key))
            return None

        def _is_personal(w: dict[str, Any]) -> bool:
            return (
                bool(w.get("is_personal"))
                or str(w.get("kind") or "").lower() == "personal"
                or str(w.get("structure") or "").lower() == "personal"
            )

        org_workspaces = [w for w in workspaces if not _is_personal(w)]
        personal_workspaces = [w for w in workspaces if _is_personal(w)]
        pref = str(preferred_workspace_id or "").strip()

        chosen = next((w for w in workspaces if pref and str(w.get("id") or "").strip() == pref), None)
        if chosen is None:
            # Prefer Team/organization workspaces over personal (which is usually Free on Team accounts)
            chosen = next((w for w in org_workspaces if _enabled(w) is True), None)
        if chosen is None:
            chosen = next((w for w in org_workspaces if _enabled(w) is None), None)
        if chosen is None and org_workspaces:
            chosen = org_workspaces[0]
        if chosen is None:
            chosen = next((w for w in personal_workspaces if _enabled(w) is True), None)
        if chosen is None:
            chosen = personal_workspaces[0] if personal_workspaces else workspaces[0]

        ws_id = str(chosen.get("id") or "").strip()
        ws_kind = str(chosen.get("kind") or ("personal" if _is_personal(chosen) else "organization")).lower()
        ws_name = str(chosen.get("name") or chosen.get("title") or "").strip()
        return ws_id, ws_kind, _enabled(chosen), ws_name

    # Fallback: check SSR HTML for disabled hints (including localized consent error banners)
    ws_id = _workspace_id(http, html=html, step_data=step_data)
    low = (html or "").lower()
    if (
        "deviceauthdisabledforusercodexandoffice" in low
        or '"enable_device_code_auth":false' in low
        or '"codex_device_code_auth":false' in low
        or "enable device code sign-in for codex" in low
        or ("#settings/security" in low and "device-auth" in low)
    ):
        return ws_id, "personal", False, ""
    if "deviceauthdisabled" in low:
        return ws_id, "organization", False, ""
    return ws_id, None, None, ""


def enable_codex_device_code_setting(
    access_token: str,
    storage_state_json: str | dict[str, Any] = "",
    *,
    workspace_id: str = "",
    proxy_url: str = "",
    fingerprint_profile: dict[str, str] | None = None,
    http_client: str = DEFAULT_BACKEND,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    session_factory: Callable[..., Any] | None = None,
) -> bool:
    """Pure-HTTP toggle for ChatGPT Security -> ``enable_device_code_auth``.

    Verified live endpoint:
      ``PATCH https://chatgpt.com/backend-api/settings/account_user_setting?feature=enable_device_code_auth&value=true``
      -> HTTP 200 ``{"enable_device_code_auth": true}`` (updates ``settings.enable_device_code_auth``
      in ``GET /backend-api/settings/user`` and immediately unblocks ``/codex/device``).
    """
    say = log or (lambda _m: None)
    token = str(access_token or "").strip()
    if not token:
        return False
    check_task_cancelled(stop_event)

    cookies = _parse_storage_cookies(storage_state_json)
    did = _extract_device_id(cookies, str((fingerprint_profile or {}).get("device_id") or ""))
    if session_factory is not None:
        http = session_factory(proxy_url, device_id=did, fingerprint_profile=fingerprint_profile)
    else:
        http = create_login_session(
            proxy_url,
            device_id=did,
            fingerprint_profile=fingerprint_profile,
            http_client=http_client,
        )
    ua = str(getattr(http, "headers", {}).get("user-agent") or "").strip() or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    accept_lang, _ = _lang_pair(fingerprint_profile)
    acct_id = str(workspace_id or "").strip() or account_id_from_access_token(token)
    try:
        _seed_cookies_into_http(http, cookies, did)
        headers = _api_headers(
            ua,
            f"{CHATGPT}/#settings/Security",
            did,
            json_body=False,
            lang=accept_lang,
            origin=CHATGPT,
        )
        headers["authorization"] = f"Bearer {token}"
        headers["oai-device-id"] = did
        if acct_id:
            headers["chatgpt-account-id"] = acct_id

        say("[设备码授权] 尝试自动开启账号安全设置 enable_device_code_auth…")
        url = (
            f"{CHATGPT}/backend-api/settings/account_user_setting"
            "?feature=enable_device_code_auth&value=true"
        )
        resp = http.patch(url, headers=headers, timeout=20)
        status = int(getattr(resp, "status_code", 0) or 0)
        body = _json(resp)
        if 200 <= status < 300 and body.get("enable_device_code_auth", True) is not False:
            say(f"[设备码授权] 已自动开启 enable_device_code_auth (HTTP {status})")
            return True

        say(f"[设备码授权] 自动开启 enable_device_code_auth 返回 HTTP {status}")
        return False
    except TaskCancelledError:
        raise
    except Exception as exc:
        say(f"[设备码授权] 自动开启 enable_device_code_auth 异常: {exc}")
        return False
    finally:
        close = getattr(http, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


def _refresh_device_auth_session(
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
        raise DeviceAuthError("账号缺少有效的 auth.openai.com 会话，请先执行纯 HTTP 协议登录")
    say("[设备码授权] 账号缺少有效登录态，先执行纯 HTTP 协议登录刷新 Session…")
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
        raise DeviceAuthError(f"协议重登失败，无法继续设备码授权: {exc}") from exc
    state["refreshed_session"] = dict(refreshed or {})
    state["access_token"] = str(state["refreshed_session"].get("access_token") or state["access_token"]).strip()
    state["storage_state_json"] = str(
        state["refreshed_session"].get("storage_state_json") or state["storage_state_json"]
    )
    state["cookies"] = _parse_storage_cookies(state["storage_state_json"])
    if not allow_cookie_refresh:
        state["did_full_relogin"] = True


def _build_device_auth_otp_provider(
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


def _try_enable_device_auth_setting(
    state: dict[str, Any],
    *,
    ws_id_hint: str = "",
    ws_kind_hint: str | None = None,
    account: MailAccount,
    proxy_url: str,
    fp_profile: dict[str, str],
    auto_relogin: bool,
    auto_enable_setting: bool,
    stop_event: threading.Event | None,
    http_client: str,
    session_factory: Callable[..., Any] | None,
    say: Callable[[str], None],
) -> bool:
    """Attempt to toggle ``enable_device_code_auth`` once, refreshing expired access tokens if needed."""
    if not auto_enable_setting or state["tried_enable_setting"]:
        return False
    state["tried_enable_setting"] = True
    if not state["access_token"] and auto_relogin and not state["did_full_relogin"]:
        _refresh_device_auth_session(
            state,
            account=account,
            proxy_url=proxy_url,
            auto_relogin=auto_relogin,
            allow_cookie_refresh=True,
            stop_event=stop_event,
            http_client=http_client,
            say=say,
        )
    ws_target = ws_id_hint if ws_kind_hint and ws_kind_hint != "personal" else ""
    enabled_ok = enable_codex_device_code_setting(
        state["access_token"],
        state["storage_state_json"],
        workspace_id=ws_target,
        proxy_url=proxy_url,
        fingerprint_profile=fp_profile,
        http_client=http_client,
        stop_event=stop_event,
        log=say,
        session_factory=session_factory,
    )
    if not enabled_ok and auto_relogin and not state["did_full_relogin"]:
        say("[设备码授权] 尝试刷新登录态后再次自动开启 enable_device_code_auth…")
        _refresh_device_auth_session(
            state,
            account=account,
            proxy_url=proxy_url,
            auto_relogin=auto_relogin,
            allow_cookie_refresh=False,
            stop_event=stop_event,
            http_client=http_client,
            say=say,
        )
        enabled_ok = enable_codex_device_code_setting(
            state["access_token"],
            state["storage_state_json"],
            workspace_id=ws_target,
            proxy_url=proxy_url,
            fingerprint_profile=fp_profile,
            http_client=http_client,
            stop_event=stop_event,
            log=say,
            session_factory=session_factory,
        )
    return enabled_ok


def _open_device_auth_http(
    cookies: list[dict[str, Any]],
    *,
    fp_device_id: str,
    fp_profile: dict[str, str],
    proxy_url: str,
    http_client: str,
    session_factory: Callable[..., Any] | None,
) -> tuple[Any, str, str, str, str]:
    """Create and cookie-seed an HTTP session for one device-auth attempt."""
    did = _extract_device_id(cookies, fp_device_id)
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
    _seed_cookies_into_http(http, cookies, did)
    return http, did, ua, accept_lang, oai_lang


def _handle_device_auth_mfa(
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
    """Resolve ``/mfa-challenge/`` (and optional email OTP handoff); return ``(next_url, referer, step_data)``."""
    fid = _mfa_challenge(url, _json(resp))
    if not fid:
        return None
    say("[设备码授权] 检测到 2FA 挑战，自动提交 TOTP 验证码…")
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
            say("[设备码授权] 2FA 后触发邮箱验证码，正在接力验证…")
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
        raise DeviceAuthError("2FA 后 OpenAI 要求邮箱验证码，请先重新协议登录")
    if mfa_next:
        return mfa_next, url, next_step_data
    return "", url, next_step_data


def _handle_device_auth_workspace(
    *,
    state: dict[str, Any],
    http: Any,
    ua: str,
    did: str,
    url: str,
    html: str,
    step_data: dict[str, Any],
    accept_lang: str,
    oai_lang: str,
    eff_timeout: float,
    auto_enable_setting: bool,
    enable_setting_fn: Callable[..., bool],
    say: Callable[[str], None],
) -> tuple[str, str, str, str, str]:
    """Inspect workspace device-auth setting and submit workspace selection.

    Returns ``(next_url, restart_reason, chosen_ws_id, chosen_ws_name, chosen_ws_kind)``.
    """
    ws_id, ws_kind, dev_auth_enabled, ws_name = _inspect_workspace_device_auth_state(
        http, html=html, step_data=step_data
    )
    if dev_auth_enabled is False:
        if ws_kind == "personal" and enable_setting_fn(ws_id_hint=ws_id, ws_kind_hint=ws_kind):
            return "", "setting_enabled", "", "", ""
        if ws_kind == "organization":
            raise DeviceAuthError(
                f"该 Team/企业工作区 ({ws_name or ws_id[:8]}) 未开启设备码登录，需工作区管理员开启"
            )
        raise DeviceAuthError(
            "该账号未开启「Codex 设备码登录」(Settings -> Security -> Enable device code authorization for Codex)，"
            "自动开启未生效，请点「Cookie 登录打开」手动开启后重试"
        )
    if dev_auth_enabled is None and ws_kind == "personal" and auto_enable_setting and not state["tried_enable_setting"]:
        if enable_setting_fn(ws_id_hint=ws_id, ws_kind_hint=ws_kind):
            return "", "setting_enabled", "", "", ""
    if not ws_id:
        return "", "", "", "", ""

    ws_label = f"{ws_name} ({ws_kind or 'workspace'})" if ws_name else (ws_kind or ws_id[:8])
    say(f"[设备码授权] 确认工作区授权：{ws_label}…")
    try:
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
    except ProtocolLoginError as exc:
        if "deviceauth_disabled" in str(exc).lower():
            if enable_setting_fn(ws_id_hint=ws_id, ws_kind_hint=ws_kind):
                say("[设备码授权] 已开启安全开关，正在重新进入设备码授权…")
                return "", "setting_enabled", ws_id, ws_name, (ws_kind or "")
            if ws_kind == "organization":
                raise DeviceAuthError(
                    "该 Team/企业工作区未开启设备码登录 (deviceauth_disabled)，需工作区管理员开启"
                ) from exc
            raise DeviceAuthError(
                "该账号未开启「Codex 设备码登录」(deviceauth_disabled)，自动开启未生效，"
                "请点「Cookie 登录打开」-> 设置 -> 安全 手动开启后重试"
            ) from exc
        raise
    return nxt or "", "", ws_id, ws_name, (ws_kind or "")


def _walk_device_auth_to_callback(
    *,
    state: dict[str, Any],
    http: Any,
    ua: str,
    did: str,
    entry_url: str,
    accept_lang: str,
    oai_lang: str,
    eff_timeout: float,
    totp_secret: str,
    auto_relogin: bool,
    auto_enable_setting: bool,
    eff_otp_provider: Callable[[float], str] | None,
    cancel_check: Callable[[], bool] | None,
    stop_event: threading.Event | None,
    enable_setting_fn: Callable[..., bool],
    say: Callable[[str], None],
) -> dict[str, str]:
    """Walk redirects and auth.openai.com interstitials until ``/deviceauth/callback`` or restart."""
    url = entry_url
    referer = f"{CHATGPT}/"
    prev_host = "chatgpt.com"
    visited_interstitials: set[str] = set()
    mfa_resolved = False
    step_data: dict[str, Any] = {}
    res = {
        "restart_reason": "",
        "auth_code": "",
        "auth_state": "",
        "callback_url": "",
        "chosen_ws_id": "",
        "chosen_ws_name": "",
        "chosen_ws_kind": "",
    }

    for _hop in range(18):
        check_task_cancelled(stop_event)
        parsed = urlparse(url)
        host = (parsed.netloc or "").lower()
        norm_path = (parsed.path or "/").rstrip("/") or "/"

        if host.endswith("auth.openai.com") and norm_path.endswith("/deviceauth/callback"):
            qs = parse_qs(parsed.query)
            res["auth_code"] = str((qs.get("code") or [""])[0]).strip()
            res["auth_state"] = str((qs.get("state") or [""])[0]).strip()
            res["callback_url"] = url
            site = "same-origin" if prev_host == host else "none"
            _get_with_retry(
                http,
                url,
                headers=_nav_headers(ua, referer, site, lang=accept_lang),
                allow_redirects=False,
                timeout=eff_timeout,
                retries=1,
            )
            return res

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
            raise DeviceAuthNeedsBrowserError(
                "纯 HTTP 访问设备授权页遇到 Cloudflare 挑战，需切浏览器完成",
                refreshed_session=state["refreshed_session"],
            )

        if status in (301, 302, 303, 307, 308) and loc:
            next_url = urljoin(url, loc)
            next_parsed = urlparse(next_url)
            next_path = (next_parsed.path or "").rstrip("/")
            if (next_parsed.netloc or "").lower().endswith("auth.openai.com") and next_path.endswith("/deviceauth/callback"):
                qs = parse_qs(next_parsed.query)
                res["auth_code"] = str((qs.get("code") or [""])[0]).strip()
                res["auth_state"] = str((qs.get("state") or [""])[0]).strip()
                res["callback_url"] = next_url
                _get_with_retry(
                    http,
                    next_url,
                    headers=_nav_headers(ua, url, "same-origin", lang=accept_lang),
                    allow_redirects=False,
                    timeout=eff_timeout,
                    retries=1,
                )
                return res
            referer = f"{parsed.scheme or 'https'}://{host}/" if host else referer
            prev_host = host or prev_host
            url = next_url
            continue

        if status >= 400:
            raise DeviceAuthError(f"打开设备授权页失败: HTTP {status} ({norm_path})")

        if norm_path in ("/log-in", "/create-account") or "/email-verification" in norm_path.lower():
            if auto_relogin and not state["did_full_relogin"]:
                say(f"[设备码授权] auth.openai.com 会话已过期（落点 {norm_path}），触发完整协议重登…")
                res["restart_reason"] = "relogin"
                return res
            raise DeviceAuthError(f"账号登录态已过期（停在 {norm_path}），请先执行纯 HTTP 协议登录")

        if "/add-phone" in norm_path.lower() or "/phone-verification" in norm_path.lower():
            raise DeviceAuthError("OpenAI 要求手机验证，无法自动完成设备码授权")

        if "/mfa-challenge/" in norm_path.lower() and totp_secret and not mfa_resolved:
            mfa_out = _handle_device_auth_mfa(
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
                say("[设备码授权] 选择账号会话…")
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
                nxt, restart_reason, ws_id, ws_name, ws_kind = _handle_device_auth_workspace(
                    state=state,
                    http=http,
                    ua=ua,
                    did=did,
                    url=url,
                    html=html,
                    step_data=step_data,
                    accept_lang=accept_lang,
                    oai_lang=oai_lang,
                    eff_timeout=eff_timeout,
                    auto_enable_setting=auto_enable_setting,
                    enable_setting_fn=enable_setting_fn,
                    say=say,
                )
                if ws_id:
                    res["chosen_ws_id"] = ws_id
                    res["chosen_ws_name"] = ws_name
                    res["chosen_ws_kind"] = ws_kind
                if restart_reason:
                    res["restart_reason"] = restart_reason
                    return res
                if nxt:
                    referer = url
                    prev_host = host or prev_host
                    url = nxt
                    continue

        raise DeviceAuthNeedsBrowserError(
            f"纯 HTTP 设备授权停在未识别页面（{norm_path} HTTP {status}），需切浏览器处理",
            refreshed_session=state["refreshed_session"],
        )

    return res


def _submit_device_auth_code(
    *,
    http: Any,
    ua: str,
    did: str,
    accept_lang: str,
    eff_timeout: float,
    dashed_code: str,
    compact_code: str,
    resolved_client: str,
    walk: dict[str, str],
    refreshed_session: dict[str, Any],
    say: Callable[[str], None],
) -> dict[str, Any]:
    """POST ``/api/accounts/deviceauth/authorize_code`` and assemble the result payload."""
    form_fields: list[tuple[str, str]] = [
        ("user_code", dashed_code),
        ("user_code_text", compact_code),
    ]
    for idx, ch in enumerate(compact_code, start=1):
        form_fields.append((f"character_{idx}", ch))
    form_fields.extend(
        [
            ("decision", "grant"),
            ("device_code", compact_code),
            ("authorization_code", walk["auth_code"]),
            ("state", walk["auth_state"]),
        ]
    )
    if resolved_client == "basispoints":
        form_fields.append(("client_id", OFFICE_CLIENT_ID))

    post_headers = _api_headers(
        ua,
        walk["callback_url"] or f"{AUTH}/deviceauth/callback",
        did,
        json_body=False,
        lang=accept_lang,
        origin=AUTH,
        target_path="/api/accounts/deviceauth/authorize_code",
    )
    post_headers["content-type"] = "application/x-www-form-urlencoded;charset=UTF-8"
    post_headers["accept"] = "*/*"

    say(f"[设备码授权] 提交设备码 {dashed_code} 确认授权…")
    post_resp = http.post(
        DEVICE_AUTHORIZE_CODE_URL,
        data=urlencode(form_fields),
        headers=post_headers,
        allow_redirects=False,
        timeout=eff_timeout,
    )
    post_status = int(getattr(post_resp, "status_code", 0) or 0)
    if 200 <= post_status < 300:
        new_storage_state = export_storage_state_json(http)
        say(f"[设备码授权] 授权成功！设备码 {dashed_code} 已确认 (HTTP {post_status})")
        return {
            "status": "authorized",
            "mode": "protocol",
            "user_code": dashed_code,
            "client": resolved_client,
            "workspace_id": walk["chosen_ws_id"],
            "workspace_name": walk["chosen_ws_name"],
            "workspace_kind": walk["chosen_ws_kind"],
            "storage_state_json": new_storage_state,
            "refreshed_session": refreshed_session,
        }

    err_body = _json(post_resp)
    raw_text = str(getattr(post_resp, "text", "") or "")
    msg, needs_browser = format_deviceauth_error(post_status, err_body, raw_text)
    if needs_browser:
        raise DeviceAuthNeedsBrowserError(msg, refreshed_session=refreshed_session)
    raise DeviceAuthError(msg)


def _execute_device_auth_attempt(
    *,
    state: dict[str, Any],
    account: MailAccount,
    entry_url: str,
    resolved_client: str,
    dashed_code: str,
    compact_code: str,
    fp_profile: dict[str, str],
    fp_device_id: str,
    proxy_url: str,
    http_client: str,
    eff_timeout: float,
    totp_secret: str,
    auto_relogin: bool,
    auto_enable_setting: bool,
    eff_otp_provider: Callable[[float], str] | None,
    cancel_check: Callable[[], bool] | None,
    stop_event: threading.Event | None,
    session_factory: Callable[..., Any] | None,
    say: Callable[[str], None],
) -> dict[str, Any] | None:
    """Run one pure-HTTP device-auth attempt; returns result dict or ``None`` to retry."""
    http, did, ua, accept_lang, oai_lang = _open_device_auth_http(
        state["cookies"],
        fp_device_id=fp_device_id,
        fp_profile=fp_profile,
        proxy_url=proxy_url,
        http_client=http_client,
        session_factory=session_factory,
    )
    try:
        say(f"[设备码授权] 进入设备授权入口 ({resolved_client} · 设备码 {dashed_code})…")
        walk = _walk_device_auth_to_callback(
            state=state,
            http=http,
            ua=ua,
            did=did,
            entry_url=entry_url,
            accept_lang=accept_lang,
            oai_lang=oai_lang,
            eff_timeout=eff_timeout,
            totp_secret=totp_secret,
            auto_relogin=auto_relogin,
            auto_enable_setting=auto_enable_setting,
            eff_otp_provider=eff_otp_provider,
            cancel_check=cancel_check,
            stop_event=stop_event,
            enable_setting_fn=lambda **kw: _try_enable_device_auth_setting(
                state,
                account=account,
                proxy_url=proxy_url,
                fp_profile=fp_profile,
                auto_relogin=auto_relogin,
                auto_enable_setting=auto_enable_setting,
                stop_event=stop_event,
                http_client=http_client,
                session_factory=session_factory,
                say=say,
                **kw,
            ),
            say=say,
        )
        if walk["restart_reason"] == "relogin":
            _refresh_device_auth_session(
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
        if walk["restart_reason"] == "setting_enabled":
            return None
        if not walk["auth_code"] or not walk["auth_state"]:
            raise DeviceAuthError(
                "未能从 /deviceauth/callback 获取 authorization_code 或 state，请重试"
            )
        return _submit_device_auth_code(
            http=http,
            ua=ua,
            did=did,
            accept_lang=accept_lang,
            eff_timeout=eff_timeout,
            dashed_code=dashed_code,
            compact_code=compact_code,
            resolved_client=resolved_client,
            walk=walk,
            refreshed_session=state["refreshed_session"],
            say=say,
        )
    finally:
        close = getattr(http, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


def authorize_device_code_via_protocol(
    account: MailAccount,
    session_payload: dict[str, Any] | None,
    *,
    user_code: str,
    client: str = "",
    proxy_url: str = "",
    auto_relogin: bool = True,
    auto_enable_setting: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    http_client: str = DEFAULT_BACKEND,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    session_factory: Callable[..., Any] | None = None,
    email_otp_provider: Callable[[float], str] | None = None,
) -> dict[str, Any]:
    """Approve an external OpenAI device user code purely over HTTP.

    Returns ``{"status": "authorized", "mode": "protocol", "user_code": "XXXX-XXXXX",
    "client": ..., "storage_state_json": ..., "refreshed_session": {...}}``.
    """
    say = log or (lambda _m: None)
    check_task_cancelled(stop_event)

    resolved_client = detect_device_client(user_code, client)
    dashed_code, compact_code = normalize_device_user_code(user_code)
    entry_url = OFFICE_DEVICE_URL if resolved_client == "basispoints" else CODEX_DEVICE_URL

    email = str(getattr(account, "email", "") or "").strip()
    if not email:
        raise DeviceAuthError("账号缺少邮箱地址")

    sess_in = dict(session_payload or {})
    storage_state_json = str(sess_in.get("storage_state_json") or "")
    state: dict[str, Any] = {
        "access_token": str(sess_in.get("access_token") or "").strip(),
        "storage_state_json": storage_state_json,
        "cookies": _parse_storage_cookies(storage_state_json),
        "refreshed_session": {},
        "did_full_relogin": False,
        "tried_enable_setting": False,
    }
    if not _has_auth_session_cookies(state["cookies"]):
        _refresh_device_auth_session(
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
    eff_otp_provider, otp_reader_box = _build_device_auth_otp_provider(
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
        for _attempt in range(4):
            check_task_cancelled(stop_event)
            result = _execute_device_auth_attempt(
                state=state,
                account=account,
                entry_url=entry_url,
                resolved_client=resolved_client,
                dashed_code=dashed_code,
                compact_code=compact_code,
                fp_profile=fp_profile,
                fp_device_id=fp_device_id,
                proxy_url=proxy_url,
                http_client=http_client,
                eff_timeout=eff_timeout,
                totp_secret=totp_secret,
                auto_relogin=auto_relogin,
                auto_enable_setting=auto_enable_setting,
                eff_otp_provider=eff_otp_provider,
                cancel_check=cancel_check,
                stop_event=stop_event,
                session_factory=session_factory,
                say=say,
            )
            if result is not None:
                return result
        raise DeviceAuthError("设备码授权重试次数超限，请稍后重试")
    finally:
        for reader in otp_reader_box:
            try:
                reader.close()
            except Exception:
                pass
