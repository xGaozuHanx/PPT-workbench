"""Pure-HTTP ChatGPT / Codex remaining quota probe via ``/backend-api/wham/usage``.

Supports Plus, Team, Pro, and Free accounts with automatic Team workspace header
resolution, RT silent refresh (both ``rt_`` and ``rt.1``), and optional protocol
re-login fallback on 401/expired tokens.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from core.app_models import MailAccount
from core.core_utils import (
    WIN_CHROME_ACCEPT_LANGUAGE,
    WIN_CHROME_SEC_CH_UA,
    WIN_CHROME_SEC_CH_UA_MOBILE,
    WIN_CHROME_SEC_CH_UA_PLATFORM,
    WIN_CHROME_USER_AGENT,
    decode_jwt_payload,
    open_win_chrome_curl_session,
)
from core.task_control import TaskCancelledError, check_task_cancelled
from adapters.token_checker import token_is_expired

from .login import ProtocolLoginCancelled, ProtocolLoginError, login_account_via_protocol
from .rt_auth import RtRefreshError, refresh_access_token_via_rt

WHAM_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
V4_CHECK_URL = "https://chatgpt.com/backend-api/accounts/check/v4-2023-04-27"


def format_quota_window_label(limit_window_seconds: int) -> str:
    sec = max(0, int(limit_window_seconds or 0))
    if sec <= 0:
        return "窗口"
    if sec == 18000:
        return "5h"
    if sec == 604800:
        return "周"
    if sec % 86400 == 0:
        return f"{sec // 86400}天"
    if sec % 3600 == 0:
        return f"{sec // 3600}h"
    if sec % 60 == 0:
        return f"{sec // 60}m"
    return f"{sec}s"


def _normalize_window(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    try:
        used_pct = float(raw.get("used_percent") or 0)
    except (TypeError, ValueError):
        used_pct = 0.0
    used_pct = max(0.0, min(100.0, used_pct))
    rem_pct = max(0.0, min(100.0, round(100.0 - used_pct, 1)))
    used_val: int | float = int(used_pct) if used_pct.is_integer() else round(used_pct, 1)
    rem_val: int | float = int(rem_pct) if rem_pct.is_integer() else rem_pct
    try:
        win_sec = max(0, int(raw.get("limit_window_seconds") or 0))
    except (TypeError, ValueError):
        win_sec = 0
    try:
        reset_after = max(0, int(raw.get("reset_after_seconds") or 0))
    except (TypeError, ValueError):
        reset_after = 0
    try:
        reset_at = max(0, int(raw.get("reset_at") or 0))
    except (TypeError, ValueError):
        reset_at = 0
    return {
        "label": format_quota_window_label(win_sec),
        "limit_window_seconds": win_sec,
        "used_percent": used_val,
        "remaining_percent": rem_val,
        "reset_after_seconds": reset_after,
        "reset_at": reset_at,
    }


def _build_summary_text(
    *,
    allowed: bool,
    limit_reached: bool,
    primary: dict[str, Any] | None,
    secondary: dict[str, Any] | None,
) -> str:
    parts: list[str] = []
    if primary:
        parts.append(f"{primary['label']} 剩 {primary['remaining_percent']}%")
    if secondary:
        parts.append(f"{secondary['label']} 剩 {secondary['remaining_percent']}%")
    base = " / ".join(parts) if parts else ("可用" if allowed else "已限流")
    if limit_reached or not allowed:
        return f"已限流 ({base})"
    return base


def normalize_wham_usage(
    payload: dict[str, Any],
    *,
    workspace_id: str = "",
    workspace_name: str = "",
    checked_at: str = "",
) -> dict[str, Any]:
    """Normalize ``/backend-api/wham/usage`` JSON into a compact, UI-friendly quota record."""
    rate = payload.get("rate_limit") if isinstance(payload.get("rate_limit"), dict) else {}
    allowed = bool(rate.get("allowed", True))
    limit_reached = bool(rate.get("limit_reached", False))
    primary = _normalize_window(rate.get("primary_window"))
    secondary = _normalize_window(rate.get("secondary_window"))

    raw_models = payload.get("model_usage") if isinstance(payload.get("model_usage"), dict) else {}
    model_usage: dict[str, dict[str, Any]] = {}
    for model_name, info in raw_models.items():
        if not isinstance(info, dict):
            continue
        model_usage[str(model_name)] = {
            "available": bool(info.get("available", True)),
            "available_at": info.get("available_at"),
            "credits_would_enable": bool(info.get("credits_would_enable", False)),
        }

    raw_credits = payload.get("credits") if isinstance(payload.get("credits"), dict) else {}
    credits = {
        "has_credits": bool(raw_credits.get("has_credits", False)),
        "unlimited": bool(raw_credits.get("unlimited", False)),
        "overage_limit_reached": bool(raw_credits.get("overage_limit_reached", False)),
        "balance": raw_credits.get("balance"),
        "approx_local_messages": raw_credits.get("approx_local_messages"),
        "approx_cloud_messages": raw_credits.get("approx_cloud_messages"),
    }

    raw_spend = payload.get("spend_control") if isinstance(payload.get("spend_control"), dict) else {}
    spend_control = {
        "reached": bool(raw_spend.get("reached", False)),
        "individual_limit": raw_spend.get("individual_limit"),
    }

    acct_id = str(payload.get("account_id") or workspace_id or "").strip()
    plan_type = str(payload.get("plan_type") or "").strip()
    ts = str(checked_at or "").strip() or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    summary_text = _build_summary_text(
        allowed=allowed,
        limit_reached=limit_reached,
        primary=primary,
        secondary=secondary,
    )

    return {
        "plan_type": plan_type,
        "account_id": acct_id,
        "workspace_id": str(workspace_id or acct_id or "").strip(),
        "workspace_name": str(workspace_name or "").strip(),
        "allowed": allowed,
        "limit_reached": limit_reached,
        "rate_limit_reached_type": str(payload.get("rate_limit_reached_type") or "").strip(),
        "primary_window": primary,
        "secondary_window": secondary,
        "model_usage": model_usage,
        "credits": credits,
        "spend_control": spend_control,
        "summary_text": summary_text,
        "checked_at": ts,
    }


def _resolve_team_workspace_from_session(
    account: MailAccount,
    session_payload: dict[str, Any],
    token: str,
) -> tuple[str, str]:
    """Resolve preferred Team workspace (account_id, name) from saved session or JWT claims."""
    is_team = str(getattr(account, "account_type", "") or "").strip().lower() == "team"
    promo = session_payload.get("promo_json") if isinstance(session_payload.get("promo_json"), dict) else session_payload
    for key in ("team_workspaces", "v4_workspaces"):
        ws_list = promo.get(key) if isinstance(promo, dict) else None
        if not isinstance(ws_list, list):
            continue
        for ws in ws_list:
            if not isinstance(ws, dict):
                continue
            ws_id = str(ws.get("id") or ws.get("account_id") or "").strip()
            ws_plan = str(ws.get("plan_type") or "").strip().lower()
            ws_struct = str(ws.get("structure") or "").strip().lower()
            ws_name = str(ws.get("name") or "").strip()
            if ws_id and (ws_plan == "team" or ws_struct == "workspace" or "business" in ws_plan):
                return ws_id, ws_name

    # Fallback: JWT auth claim often carries chatgpt_account_id for OAuth / workspace tokens
    claims = decode_jwt_payload(token) if token else {}
    auth_block = claims.get("https://api.openai.com/auth") if isinstance(claims, dict) else None
    if isinstance(auth_block, dict):
        jwt_acct_id = str(auth_block.get("chatgpt_account_id") or "").strip()
        jwt_plan = str(auth_block.get("chatgpt_plan_type") or "").strip().lower()
        if jwt_acct_id and (is_team or "team" in jwt_plan or "business" in jwt_plan):
            return jwt_acct_id, ""

    if is_team:
        acct_info = session_payload.get("account_info")
        if isinstance(acct_info, dict):
            cand = str(acct_info.get("account_id") or "").strip()
            if cand:
                return cand, ""
    return "", ""


def _pick_initial_token(session_payload: dict[str, Any]) -> str:
    """Prefer unexpired OAuth access token (works best for Team wham/usage), then web access_token."""
    for key in ("oauth_access_token", "access_token"):
        tok = str(session_payload.get(key) or "").strip()
        if tok and not token_is_expired(tok, leeway_seconds=60):
            return tok
    for key in ("access_token", "oauth_access_token"):
        tok = str(session_payload.get(key) or "").strip()
        if tok:
            return tok
    return ""


def _build_wham_headers(token: str, workspace_id: str = "") -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": WIN_CHROME_USER_AGENT,
        "Accept": "application/json",
        "Accept-Language": WIN_CHROME_ACCEPT_LANGUAGE,
        "Sec-CH-UA": WIN_CHROME_SEC_CH_UA,
        "Sec-CH-UA-Mobile": WIN_CHROME_SEC_CH_UA_MOBILE,
        "Sec-CH-UA-Platform": WIN_CHROME_SEC_CH_UA_PLATFORM,
    }
    if workspace_id:
        headers["chatgpt-account-id"] = workspace_id
    return headers


def _probe_v4_team_workspace(http: Any, token: str, timeout: float = 15.0) -> tuple[str, str]:
    """Query /backend-api/accounts/check/v4 when a Team account lacks cached workspace_id."""
    try:
        resp = http.get(V4_CHECK_URL, headers=_build_wham_headers(token), timeout=timeout)
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            return "", ""
        data = resp.json()
        accounts = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(accounts, dict):
            return "", ""
        for ws_id, entry in accounts.items():
            if not isinstance(entry, dict) or ws_id == "default":
                continue
            acct_obj = entry.get("account") if isinstance(entry.get("account"), dict) else {}
            ent_obj = entry.get("entitlement") if isinstance(entry.get("entitlement"), dict) else {}
            plan = str(acct_obj.get("plan_type") or ent_obj.get("subscription_plan") or "").strip().lower()
            struct = str(acct_obj.get("structure") or "").strip().lower()
            if struct == "workspace" or "team" in plan or "business" in plan:
                if acct_obj.get("is_deactivated"):
                    continue
                return str(acct_obj.get("account_id") or ws_id).strip(), str(acct_obj.get("name") or "").strip()
    except Exception:
        return "", ""
    return "", ""


def check_quota_for_account(
    account: MailAccount,
    session_payload: dict[str, Any] | None,
    *,
    proxy_url: str = "",
    auto_relogin: bool = True,
    use_rt_refresh: bool = True,
    on_rt_rotated: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Query real-time ChatGPT / Codex remaining quota for a Plus, Team, Pro, or Free account."""
    say = log or (lambda _m: None)
    check_task_cancelled(stop_event)

    sess = dict(session_payload or {})
    token = _pick_initial_token(sess)
    storage_state = str(sess.get("storage_state_json") or "")
    refreshed_session: dict[str, Any] = {}
    rotated_rt = ""
    rt_attempted = False
    relogin_attempted = False

    def _try_rt_refresh(reason: str) -> bool:
        nonlocal token, rotated_rt, rt_attempted
        if rt_attempted or not use_rt_refresh:
            return False
        cur_rt = str(getattr(account, "openai_rt", "") or sess.get("openai_rt") or "").strip()
        if not cur_rt.startswith(("rt_", "rt.")):
            return False
        rt_attempted = True
        say(f"[额度查询] {reason}，优先使用已保存的 RT 静默刷新 Token…")
        try:
            rt_res = refresh_access_token_via_rt(
                cur_rt,
                email=str(getattr(account, "email", "") or ""),
                proxy_url=proxy_url,
                stop_event=stop_event,
                log=say,
            )
            new_at = str(rt_res.get("access_token") or "").strip()
            new_rt = str(rt_res.get("refresh_token") or cur_rt).strip() or cur_rt
            if new_rt and new_rt != cur_rt:
                rotated_rt = new_rt
                if callable(on_rt_rotated):
                    try:
                        on_rt_rotated(new_rt)
                    except Exception:
                        pass
            if new_at:
                token = new_at
                refreshed_session["oauth_access_token"] = new_at
                if rt_res.get("id_token"):
                    refreshed_session["id_token"] = str(rt_res["id_token"]).strip()
                if new_rt:
                    refreshed_session["openai_rt"] = new_rt
                return True
        except RtRefreshError as exc:
            say(f"[额度查询] RT 刷新未通过（{exc}），继续回退…")
        return False

    def _try_protocol_relogin(reason: str) -> bool:
        nonlocal token, storage_state, relogin_attempted
        if relogin_attempted or not auto_relogin:
            return False
        relogin_attempted = True
        say(f"[额度查询] {reason}，尝试纯 HTTP 协议登录刷新 Session…")
        try:
            res = login_account_via_protocol(
                account,
                proxy_url,
                log=say,
                stop_event=stop_event,
                existing_storage_state_json=storage_state,
                allow_cookie_refresh=True,
            )
        except ProtocolLoginCancelled:
            raise TaskCancelledError() from None
        except ProtocolLoginError as exc:
            raise RuntimeError(f"额度查询前协议重登失败: {exc}") from exc
        if isinstance(res, dict) and res.get("access_token"):
            refreshed_session.update(res)
            token = str(res["access_token"]).strip()
            storage_state = str(res.get("storage_state_json") or storage_state)
            return True
        return False

    if not token or token_is_expired(token, leeway_seconds=60):
        if not _try_rt_refresh("缺少有效 Token"):
            _try_protocol_relogin("缺少有效 Token")
    if not token:
        raise ValueError("缺少有效 Access Token，请先执行协议登录或获取 RT")

    ws_id, ws_name = _resolve_team_workspace_from_session(account, sess, token)
    is_team = str(getattr(account, "account_type", "") or "").strip().lower() == "team"

    http = open_win_chrome_curl_session(proxy_url=proxy_url)
    try:
        for attempt in range(3):
            check_task_cancelled(stop_event)
            if is_team and not ws_id:
                ws_id, ws_name = _probe_v4_team_workspace(http, token, timeout=min(timeout, 15.0))
                if ws_id:
                    say(f"[额度查询] 已识别 Team 工作区: {ws_name or ws_id}")

            resp = http.get(
                WHAM_USAGE_URL,
                headers=_build_wham_headers(token, workspace_id=ws_id),
                timeout=timeout,
            )
            status = int(getattr(resp, "status_code", 0) or 0)
            if status == 200:
                body = resp.json()
                if not isinstance(body, dict):
                    raise RuntimeError("wham/usage 响应结构异常")
                quota = normalize_wham_usage(body, workspace_id=ws_id, workspace_name=ws_name)
                say(
                    f"[额度查询] 成功: {quota['summary_text']}"
                    + (f" (plan={quota['plan_type']})" if quota["plan_type"] else "")
                )
                return {
                    "quota": quota,
                    "refreshed_session": refreshed_session,
                    "rotated_rt": rotated_rt,
                }

            body_text = str(getattr(resp, "text", "") or "")
            if status in (401, 403) and attempt < 2:
                lower_txt = body_text.lower()
                if "account_deactivated" in lower_txt or "account has been deactivated" in lower_txt:
                    raise RuntimeError("账号已被 OpenAI 停用 (account_deactivated)")
                if _try_rt_refresh(f"wham/usage 返回 HTTP {status}"):
                    ws_id, ws_name = _resolve_team_workspace_from_session(account, sess, token)
                    continue
                if _try_protocol_relogin(f"wham/usage 返回 HTTP {status}"):
                    ws_id, ws_name = _resolve_team_workspace_from_session(account, sess, token)
                    continue

            raise RuntimeError(f"wham/usage 请求失败 HTTP {status}: {body_text[:220]}")
    finally:
        try:
            http.close()
        except Exception:
            pass

    raise RuntimeError("额度查询重试次数超限")
