"""Pure-HTTP ChatGPT account IQ / degrade detection via Sentinel chat-requirements PoW difficulty.

Strictly zero Playwright / Tkinter imports.

Inspects ``POST https://chatgpt.com/backend-api/sentinel/chat-requirements``:
  - ``proofofwork.difficulty`` (hex prefix threshold; fewer leading zeros / larger hex value
    means lower required work -> normal high-IQ account; 4+ leading zeros like ``000032`` or
    ``000001`` indicates flagged / degraded risk).
  - ``persona`` (e.g. ``chatgpt-paid`` vs ``chatgpt-freeaccount``; detects paid-account downgrade).
  - ``turnstile.required``, ``so.required``, ``force_login``.
Optionally checks ``GET https://chatgpt.com/backend-api/models`` on the same keep-alive TLS session.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any, Callable

from core.app_models import MailAccount
from adapters.openai_auth import is_openai_account_deactivated_error
from engines.protocol_login_core import login_account_via_protocol
from core.task_control import check_task_cancelled
from adapters.token_checker import build_token_check_session, check_v4_campaigns, token_is_expired, token_plan_type

from .rt_auth import RtRefreshError, refresh_access_token_via_rt

SENTINEL_CHAT_REQ_URL = "https://chatgpt.com/backend-api/sentinel/chat-requirements"
MODELS_URL = "https://chatgpt.com/backend-api/models"
SESSION_URL = "https://chatgpt.com/api/auth/session"

_PAID_ACCOUNT_TYPES: frozenset[str] = frozenset({"plus", "team", "pro", "business", "enterprise"})
_TEAM_ACCOUNT_TYPES: frozenset[str] = frozenset({"team", "business", "enterprise", "edu"})
_FREE_PERSONAS: frozenset[str] = frozenset({"chatgpt-freeaccount", "chatgpt-noauth", "free", "noauth"})


def _checked_at() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def classify_pow_difficulty(
    difficulty: str,
    *,
    pow_required: bool = True,
    persona: str = "",
    expected_paid: bool = False,
    force_login: bool = False,
    turnstile_required: bool = False,
    so_required: bool = False,
) -> dict[str, Any]:
    """Classify ChatGPT Sentinel PoW difficulty into ``high`` / ``medium`` / ``degraded``."""
    raw = str(difficulty or "").strip().lower()
    if raw.startswith("0x"):
        raw = raw[2:]
    persona_clean = str(persona or "").strip()
    persona_low = persona_clean.lower()
    persona_mismatch = bool(expected_paid and persona_low and persona_low in _FREE_PERSONAS)

    if force_login:
        return {
            "iq_level": "degraded",
            "iq_label": "异常(强制重登)",
            "iq_score": 10,
            "difficulty": raw,
            "leading_zeros": len(raw) - len(raw.lstrip("0")) if raw else 0,
            "expected_hashes": 0,
            "persona_mismatch": persona_mismatch,
            "reason": "Sentinel 返回 force_login=true",
        }

    if not pow_required and not raw:
        if persona_mismatch:
            return {
                "iq_level": "degraded",
                "iq_label": "疑似降智(身份降档)",
                "iq_score": 30,
                "difficulty": "",
                "leading_zeros": 0,
                "expected_hashes": 1,
                "persona_mismatch": True,
                "reason": f"付费号返回 persona={persona_clean}",
            }
        return {
            "iq_level": "high",
            "iq_label": "高智商(免PoW)",
            "iq_score": 100,
            "difficulty": "",
            "leading_zeros": 0,
            "expected_hashes": 1,
            "persona_mismatch": False,
            "reason": "无需 PoW 算力校验",
        }

    leading_zeros = 0
    expected_hashes = 0
    hex_int = -1
    if raw:
        leading_zeros = len(raw) - len(raw.lstrip("0"))
        try:
            hex_int = int(raw, 16)
            space = 16 ** len(raw)
            expected_hashes = max(1, round(space / max(1, hex_int)))
        except ValueError:
            hex_int = -1

    if hex_int < 0:
        level = "unknown"
        label = "未知"
        score = 50
        reason = f"无法解析 PoW difficulty={raw or '-'}"
    elif leading_zeros <= 1:
        level = "high"
        label = "高智商"
        # Map higher hex prefix (easier PoW) to 85..99
        score = 98 if leading_zeros == 0 else (95 if expected_hashes <= 50 else 88)
        reason = f"PoW 难度极低 ({raw}，约 {expected_hashes} 次哈希)"
    elif leading_zeros == 2:
        level = "medium"
        label = "轻度风控"
        score = 70
        reason = f"PoW 难度偏高 ({raw}，约 {expected_hashes} 次哈希)"
    elif leading_zeros == 3:
        level = "medium"
        label = "中度风控"
        score = 52
        reason = f"PoW 难度较高 ({raw}，约 {expected_hashes:,} 次哈希)"
    else:
        level = "degraded"
        label = "疑似降智"
        score = 20 if leading_zeros >= 5 else 30
        reason = f"PoW 难度极高 ({raw}，约 {expected_hashes:,} 次哈希)"

    if persona_mismatch:
        level = "degraded"
        label = "疑似降智(身份降档)"
        score = min(score, 25)
        reason = f"付费号返回 persona={persona_clean}；{reason}"

    return {
        "iq_level": level,
        "iq_label": label,
        "iq_score": score,
        "difficulty": raw,
        "leading_zeros": leading_zeros,
        "expected_hashes": expected_hashes,
        "persona_mismatch": persona_mismatch,
        "reason": reason,
    }


def _safe_json(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _pick_active_team_workspace(session_payload: dict[str, Any] | None) -> tuple[str, str]:
    """Return ``(workspace_id, workspace_name)`` for the first active Team workspace in session metadata."""
    if not isinstance(session_payload, dict):
        return "", ""
    candidates: list[dict[str, Any]] = []
    for key in ("team_workspaces", "v4_workspaces"):
        raw = session_payload.get(key)
        if isinstance(raw, list):
            candidates.extend(w for w in raw if isinstance(w, dict))
    promo = session_payload.get("promo_json")
    if isinstance(promo, dict):
        for key in ("team_workspaces", "v4_workspaces"):
            raw = promo.get(key)
            if isinstance(raw, list):
                candidates.extend(w for w in raw if isinstance(w, dict))
    for w in candidates:
        ws_id = str(w.get("account_id") or w.get("id") or "").strip()
        if not ws_id:
            continue
        plan = str(w.get("plan_type") or "").strip().lower()
        structure = str(w.get("structure") or "").strip().lower()
        active = bool(w.get("active", True)) and not bool(w.get("deactivated", False))
        is_team = any(m in plan for m in _TEAM_ACCOUNT_TYPES) or (
            structure == "workspace" and plan not in ("", "free", "guest")
        )
        if active and is_team:
            return ws_id, str(w.get("name") or "").strip()
    return "", ""


def check_iq_for_account(
    account: MailAccount,
    session_payload: dict[str, Any] | None,
    *,
    proxy_url: str = "",
    auto_relogin: bool = True,
    use_rt_refresh: bool = False,
    on_rt_rotated: Callable[[str], None] | None = None,
    check_models: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
    timeout: int = 20,
    session_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run pure-HTTP Sentinel PoW difficulty & persona IQ check for an account."""
    say = log or (lambda _m: None)
    check_task_cancelled(stop_event)

    sess_in = dict(session_payload or {})
    access_token = str(sess_in.get("access_token") or "").strip()
    storage_state = str(sess_in.get("storage_state_json") or "")
    refreshed_session: dict[str, Any] = {}
    rotated_rt = ""
    rt_refresh_attempted = False
    full_relogin_done = False

    def _try_rt_refresh(reason: str) -> bool:
        nonlocal access_token, rotated_rt, rt_refresh_attempted
        if rt_refresh_attempted or not use_rt_refresh:
            return False
        cur_rt = str(getattr(account, "openai_rt", "") or "").strip()
        if not cur_rt.startswith(("rt_", "rt.")):
            return False
        rt_refresh_attempted = True
        say(f"[智商检测] {reason}，优先使用已保存的 RT 刷新 Access Token…")
        try:
            rt_res = refresh_access_token_via_rt(
                cur_rt,
                email=str(getattr(account, "email", "") or ""),
                proxy_url=proxy_url,
                stop_event=stop_event,
                log=say,
            )
        except RtRefreshError as exc:
            say(f"[智商检测] RT 刷新未通过（{exc}），回退原有重登流程…")
            return False
        except Exception as exc:
            say(f"[智商检测] RT 刷新异常（{exc}），回退原有重登流程…")
            return False
        new_at = str(rt_res.get("access_token") or "").strip()
        new_rt = str(rt_res.get("refresh_token") or cur_rt).strip() or cur_rt
        if new_rt:
            rotated_rt = new_rt
            account.openai_rt = new_rt
            if callable(on_rt_rotated):
                try:
                    on_rt_rotated(new_rt)
                except Exception as save_exc:
                    say(f"[智商检测] 警告：新 RT 实时落库回调失败（{save_exc}），将在返回结果中继续保留新 RT")
        if new_at:
            access_token = new_at
            refreshed_session["access_token"] = new_at
            refreshed_session["token_exp"] = int(rt_res.get("token_exp") or 0)
            if new_rt:
                refreshed_session["openai_rt"] = new_rt
            return True
        return False

    def _do_protocol_relogin(allow_cookie_refresh: bool) -> bool:
        nonlocal access_token, storage_state, full_relogin_done
        if full_relogin_done or not auto_relogin:
            return False
        full_relogin_done = True
        say("[智商检测] Access Token 缺失或已失效，执行纯 HTTP 协议重登…")
        relogin_sess = login_account_via_protocol(
            account,
            proxy_url,
            log=say,
            stop_event=stop_event,
            existing_storage_state_json=storage_state if allow_cookie_refresh else "",
            allow_cookie_refresh=allow_cookie_refresh,
        )
        refreshed_session.update(relogin_sess)
        new_at = str(relogin_sess.get("access_token") or "").strip()
        if new_at:
            access_token = new_at
            storage_state = str(relogin_sess.get("storage_state_json") or storage_state)
            return True
        return False

    if not access_token or token_is_expired(access_token):
        if not _try_rt_refresh("Access Token 缺失或已过期"):
            _do_protocol_relogin(allow_cookie_refresh=True)

    if not access_token:
        raise RuntimeError("缺少有效 Access Token，请先协议登录或配置自动重登")

    factory = session_factory or build_token_check_session
    eff_timeout = max(5, int(timeout or 20))
    acct_type = str(getattr(account, "account_type", "") or "").strip().lower()

    def _headers(tok: str, ws_id: str = "") -> dict[str, str]:
        hdrs = {
            "Authorization": f"Bearer {tok}",
            "Accept": "*/*",
            "Content-Type": "application/json",
            "Origin": "https://chatgpt.com",
            "Referer": "https://chatgpt.com/",
        }
        if ws_id:
            hdrs["ChatGPT-Account-Id"] = ws_id
        return hdrs

    resp = None
    body: dict[str, Any] = {}
    status_code = 0
    models_count = 0
    top_models: list[str] = []
    active_at = access_token
    active_ws_id = ""
    active_ws_name = ""
    v4_detected: dict[str, Any] = {}

    for attempt in range(2):
        check_task_cancelled(stop_event)
        active_at = access_token
        active_ws_id = ""
        active_ws_name = ""
        http = factory(access_token, proxy_url, storage_state)
        try:
            # Multi-workspace Team accounts often hold a Personal (Free) JWT by default.
            # Switch into the active Team workspace via `_account` + `/api/auth/session` so
            # Sentinel evaluates the Team workspace rather than reporting `chatgpt-freeaccount`.
            jwt_plan = token_plan_type(access_token)
            team_ws_id, team_ws_name = _pick_active_team_workspace(sess_in)
            if not team_ws_id and acct_type in _TEAM_ACCOUNT_TYPES and jwt_plan not in _TEAM_ACCOUNT_TYPES:
                try:
                    v4_res = check_v4_campaigns(
                        access_token,
                        proxy_url,
                        storage_state,
                        timeout=min(eff_timeout, 15),
                        session=http,
                    )
                    if isinstance(v4_res, dict) and v4_res.get("status") == "ok":
                        v4_detected = v4_res
                        team_ws_id, team_ws_name = _pick_active_team_workspace(v4_res)
                except Exception:
                    pass

            if team_ws_id and jwt_plan not in _TEAM_ACCOUNT_TYPES:
                cookies_jar = getattr(http, "cookies", None)
                if cookies_jar is not None and callable(getattr(cookies_jar, "set", None)):
                    try:
                        cookies_jar.set("_account", team_ws_id, domain="chatgpt.com")
                        s_resp = http.get(
                            SESSION_URL,
                            headers={
                                "Accept": "application/json",
                                "Referer": "https://chatgpt.com/",
                            },
                            timeout=min(eff_timeout, 15),
                        )
                        if int(getattr(s_resp, "status_code", 0) or 0) == 200:
                            s_body = _safe_json(s_resp)
                            ws_at = str(s_body.get("accessToken") or s_body.get("access_token") or "").strip()
                            if ws_at:
                                active_at = ws_at
                                active_ws_id = team_ws_id
                                active_ws_name = team_ws_name
                                ws_plan = token_plan_type(ws_at)
                                say(
                                    f"[智商检测] 已切换至 Team 工作空间 ({team_ws_name or team_ws_id[:8]} · plan={ws_plan or 'team'})"
                                )
                    except Exception:
                        pass
            elif team_ws_id and jwt_plan in _TEAM_ACCOUNT_TYPES:
                active_ws_id = team_ws_id
                active_ws_name = team_ws_name

            resp = http.post(
                SENTINEL_CHAT_REQ_URL,
                headers=_headers(active_at, active_ws_id),
                data=json.dumps({}),
                timeout=eff_timeout,
            )
            status_code = int(getattr(resp, "status_code", 0) or 0)
            body = _safe_json(resp)
            raw_text = str(getattr(resp, "text", "") or "")[:600]

            if is_openai_account_deactivated_error(body or raw_text):
                raise RuntimeError("账号已被 OpenAI 停用 (account_deactivated)")

            if status_code == 401 and attempt == 0:
                if _try_rt_refresh("Sentinel 返回 401") or _do_protocol_relogin(allow_cookie_refresh=False):
                    continue
                raise RuntimeError("Access Token 已失效 (HTTP 401)，请重新登录")

            if status_code != 200:
                detail = str(body.get("detail") or body.get("error") or raw_text[:140]).strip()
                raise RuntimeError(f"Sentinel 智商检测失败 HTTP {status_code}: {detail or 'unknown'}")

            if check_models:
                try:
                    m_headers = {
                        "Authorization": f"Bearer {active_at}",
                        "Accept": "application/json",
                        "Referer": "https://chatgpt.com/",
                    }
                    if active_ws_id:
                        m_headers["ChatGPT-Account-Id"] = active_ws_id
                    m_resp = http.get(
                        MODELS_URL,
                        headers=m_headers,
                        timeout=min(eff_timeout, 12),
                    )
                    if int(getattr(m_resp, "status_code", 0) or 0) == 200:
                        m_body = _safe_json(m_resp)
                        models_list = m_body.get("models") if isinstance(m_body.get("models"), list) else []
                        models_count = len(models_list)
                        slugs = [
                            str(m.get("slug") or "").strip()
                            for m in models_list
                            if isinstance(m, dict) and str(m.get("slug") or "").strip()
                        ]
                        top_models = slugs[:8]
                except Exception:
                    pass
            break
        finally:
            close = getattr(http, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

    pow_obj = body.get("proofofwork") if isinstance(body.get("proofofwork"), dict) else {}
    turnstile_obj = body.get("turnstile") if isinstance(body.get("turnstile"), dict) else {}
    so_obj = body.get("so") if isinstance(body.get("so"), dict) else {}
    persona = str(body.get("persona") or "").strip()
    pow_required = bool(pow_obj.get("required"))
    difficulty = str(pow_obj.get("difficulty") or "").strip()
    force_login = bool(body.get("force_login"))
    tested_plan = token_plan_type(active_at)
    if tested_plan:
        expected_paid = tested_plan in _PAID_ACCOUNT_TYPES
    else:
        expected_paid = acct_type in _PAID_ACCOUNT_TYPES

    graded = classify_pow_difficulty(
        difficulty,
        pow_required=pow_required,
        persona=persona,
        expected_paid=expected_paid,
        force_login=force_login,
        turnstile_required=bool(turnstile_obj.get("required")),
        so_required=bool(so_obj.get("required")),
    )
    if acct_type in _TEAM_ACCOUNT_TYPES and tested_plan in ("free", "guest") and not active_ws_id:
        graded["reason"] = f"{graded['reason']}（当前以个人空间 Token 检测，未切入 Team 工作区）"

    result = {
        **graded,
        "persona": persona,
        "pow_required": pow_required,
        "turnstile_required": bool(turnstile_obj.get("required")),
        "so_required": bool(so_obj.get("required")),
        "force_login": force_login,
        "models_count": models_count,
        "top_models": top_models,
        "workspace_id": active_ws_id,
        "workspace_name": active_ws_name,
        "tested_plan_type": tested_plan or acct_type,
        "http_status": status_code,
        "checked_at": _checked_at(),
        "rotated_rt": rotated_rt,
        "refreshed_session": refreshed_session,
        "v4_detected": v4_detected,
    }
    diff_disp = result["difficulty"] or "无PoW"
    ws_note = f" · 工作区={active_ws_name or active_ws_id[:8]}" if active_ws_id else ""
    say(
        f"[智商检测] {result['iq_label']} · PoW={diff_disp} · persona={persona or '-'}{ws_note}"
        + (f" · 模型={models_count}" if models_count else "")
    )
    return result
