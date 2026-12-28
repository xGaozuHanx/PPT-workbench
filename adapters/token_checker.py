from __future__ import annotations

"""Token checks migrated from the standalone JWT checker.

The module keeps the network boundary injectable so the response classifiers can
be tested without contacting the remote service.  Runtime requests reuse the
project's existing ChatGPT session builder, cookies, and proxy transport.
"""

import re
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlencode, urlparse

from core.core_utils import WIN_CHROME_ACCEPT_LANGUAGE, decode_jwt_payload  # noqa: F401
from adapters.token_checker_common import (  # noqa: F401
    DEFAULT_COUPON,
    DEFAULT_PROMO_COUPONS,
    ELIGIBLE_STATES,
    INELIGIBLE_STATES,
    ME_HEADERS,
    ME_URL,
    OFFLINE_STATES,
    PRESET_PROMO_COUPONS,
    PROMO_HEADERS,
    PROMO_URL,
    TEAM_COUPON,
    V4_CHECK_URL,
    V4_HEADERS,
    _body,
    _body_has_account_deactivated,
    _close_session_safely,
    _default_getter,
    _default_requester,
    _message_from,
    _token_profile,
    build_token_check_session,
    checked_at,
    token_fingerprint,
    token_is_expired,
    token_plan_type,
)
from adapters.token_checker_v4 import (  # noqa: F401
    _TEAM_ROLE_PRIORITY,
    check_v4_campaigns,
    classify_v4_account_type,
    classify_workspace_team_role,
    extract_jwt_user_id,
    fetch_team_workspace_seat_stats,
    revoke_team_workspace_invites,
    summarize_team_role,
)

_PROMO_SHORT_URL_RE = re.compile(r"(?:https?://)?(?:www\.)?chatgpt\.com/p/([A-Za-z0-9_-]{4,64})", re.IGNORECASE)
_PROMO_COUPON_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,80}$")


def normalize_coupon_input(raw: Any) -> str:
    """Extract a clean promo campaign ID or 16-char partner code from a slug or ChatGPT /p/ URL."""
    text = str(raw or "").strip()
    if not text:
        return ""
    m = _PROMO_SHORT_URL_RE.search(text)
    if m:
        return m.group(1).strip()
    if "://" in text or text.lower().startswith(("chatgpt.com/", "chat.openai.com/")):
        try:
            parsed = urlparse(text if "://" in text else f"https://{text}")
            qs = parse_qs(parsed.query)
            for key in ("promo_campaign", "promo_campaign_id", "coupon", "code", "promo"):
                vals = qs.get(key)
                if vals and str(vals[0] or "").strip():
                    return str(vals[0]).strip()
            parts = [p for p in (parsed.path or "").split("/") if p]
            if len(parts) >= 2 and parts[0].lower() in ("p", "promo", "redeem"):
                return parts[1].strip()
        except Exception:
            pass
    text = text.strip().strip("\"'`,;[]()")
    if _PROMO_COUPON_TOKEN_RE.match(text):
        return text
    return ""


def parse_coupon_list(raw: Any, *, fallback: Iterable[str] | None = None) -> list[str]:
    """Parse a list or delimited string of promo campaign IDs / ChatGPT /p/ URLs into unique normalized codes."""
    items: list[str] = []
    if isinstance(raw, str):
        tokens = re.split(r"[\s,，;；\r\n]+", raw.strip())
    elif isinstance(raw, Iterable):
        tokens = []
        for entry in raw:
            if isinstance(entry, str) and re.search(r"[\s,，;；\r\n]", entry.strip()):
                tokens.extend(re.split(r"[\s,，;；\r\n]+", entry.strip()))
            else:
                tokens.append(str(entry or ""))
    else:
        tokens = []
    seen_low: set[str] = set()
    for tok in tokens:
        cid = normalize_coupon_input(tok)
        if not cid:
            continue
        low = cid.lower()
        if low in seen_low:
            continue
        seen_low.add(low)
        items.append(cid)
    if not items and fallback is not None:
        for fb in fallback:
            cid = normalize_coupon_input(fb)
            if cid and cid.lower() not in seen_low:
                seen_low.add(cid.lower())
                items.append(cid)
    return items


def classify_me_response(http_status: int, body: dict | None = None) -> dict[str, str]:
    body = body if isinstance(body, dict) else {}
    if 200 <= int(http_status or 0) < 300 and body.get("object") == "user":
        parts = [str(body.get(key) or "").strip() for key in ("email", "name", "country")]
        parts = [part for part in parts if part]
        return {
            "status": "available",
            "detail": f"用户信息读取成功：{' / '.join(parts)}" if parts else "用户信息读取成功，Token 当前可用",
        }
    if int(http_status or 0) in (401, 403) and _body_has_account_deactivated(body):
        return {
            "status": "deactivated",
            "detail": _message_from(body, "账号已被 OpenAI 停用 (account_deactivated)"),
        }
    if int(http_status or 0) == 401:
        return {"status": "expired_or_invalid", "detail": _message_from(body, "认证失败：Token 已过期、撤销或无效")}
    if int(http_status or 0) == 403:
        return {"status": "forbidden", "detail": _message_from(body, "权限或风控拒绝，暂时无法判断是否过期")}
    if int(http_status or 0) == 429:
        return {"status": "rate_limited", "detail": _message_from(body, "请求被限流，暂时无法判断是否过期")}
    if 400 <= int(http_status or 0) < 500:
        return {"status": "business_error", "detail": _message_from(body, f"HTTP {http_status}，请求未被接口接受")}
    return {"status": "unknown", "detail": _message_from(body, f"HTTP {http_status or '未知'}，无法判断")}


def classify_promo_response(body: dict | None, coupon: str = DEFAULT_COUPON) -> dict[str, Any]:
    result: dict[str, Any] = {
        "campaign_id": coupon or DEFAULT_COUPON,
        "status": "unknown",
        "eligible": None,
        "state": "",
        "checked_at": checked_at(),
        "error": "",
        "detail": "",
        "reason": "",
        "redeemed": False,
        "redeemed_at": "",
        "redeemed_by_user": False,
        "redeemed_by_workspace": False,
    }
    if not isinstance(body, dict):
        result["error"] = "invalid_response"
        return result

    state = str(body.get("state") or body.get("status") or body.get("eligibility") or "").strip().lower()
    explicit = body.get("eligible")
    reason = str(
        body.get("ineligibility_reason")
        or body.get("reason")
        or body.get("message")
        or ""
    ).strip()[:200]
    if reason:
        result["reason"] = reason
    if state in ELIGIBLE_STATES or explicit is True:
        result.update(status="eligible", eligible=True, state=state or "eligible")
    elif state in OFFLINE_STATES:
        result.update(status="offline", eligible=False, state=state, detail="活动已下线")
    elif state in INELIGIBLE_STATES or explicit is False:
        result.update(status="not_eligible", eligible=False, state=state or "not_eligible")
    else:
        result.update(status="unknown", eligible=None, state=state or "unknown", error="unrecognized_state")

    redemption = body.get("redemption")
    if isinstance(redemption, dict):
        redeemed_by_user = bool(redemption.get("redeemed_by_user"))
        redeemed_by_workspace = bool(redemption.get("redeemed_by_workspace"))
        redeemed_any = bool(redemption.get("redeemed")) or redeemed_by_user or redeemed_by_workspace
        redeemed_at = str(redemption.get("redeemed_at") or "").strip()
        result["redeemed_by_user"] = redeemed_by_user
        result["redeemed_by_workspace"] = redeemed_by_workspace
        result["redeemed"] = redeemed_any
        result["redeemed_at"] = redeemed_at
        date_tag = f" ({redeemed_at[:10]})" if len(redeemed_at) >= 10 else ""
        if redeemed_by_user:
            result["detail"] = f"已兑换{date_tag}"
        elif redeemed_by_workspace:
            result["detail"] = f"已兑换（工作区{date_tag}）"
        elif redeemed_any:
            result["detail"] = f"已兑换{date_tag}"
        elif not result["detail"]:
            result["detail"] = "未兑换"
    elif state in ("redeemed", "already_redeemed"):
        result["redeemed"] = True
        if not result["detail"]:
            result["detail"] = "已兑换"
    return result


def check_me_token(
    access_token: str,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    *,
    timeout: int = 20,
    session=None,
    session_factory: Callable | None = None,
    session_get: Callable | None = None,
    raise_on_transport_error: bool = False,
) -> dict[str, Any]:
    token = str(access_token or "").strip()
    profile = _token_profile(token)
    plan_type = token_plan_type(token) or "unknown"
    base: dict[str, Any] = {
        "fingerprint": token_fingerprint(token),
        "status": "unknown",
        "email": profile.get("email", ""),
        "name": profile.get("name", ""),
        "user_id": "",
        "phone_number": "",
        "country": profile.get("country", ""),
        "plan_type": plan_type,
        "created": 0,
        "http_status": 0,
        "checked_at": checked_at(),
        "detail": "",
    }
    if not token:
        base.update(status="unknown", detail="missing_access_token")
        return base

    owns_session = session is None
    active_session = session
    try:
        factory = session_factory or build_token_check_session
        getter = session_get or _default_getter
        if active_session is None:
            active_session = factory(token, proxy_url, storage_state_json)
        response = getter(active_session, ME_URL, headers={**ME_HEADERS, "Authorization": f"Bearer {token}"}, timeout=max(1, int(timeout or 20)))
        body = _body(response)
        classified = classify_me_response(int(getattr(response, "status_code", 0) or 0), body)
        raw_created = body.get("created") if isinstance(body, dict) else 0
        try:
            created_ts = int(float(raw_created or 0))
            if created_ts < 0:
                created_ts = 0
        except (TypeError, ValueError):
            created_ts = 0
        base.update(
            status=classified["status"],
            detail=classified["detail"],
            http_status=int(getattr(response, "status_code", 0) or 0),
            email=str(body.get("email") or base["email"]),
            name=str(body.get("name") or ""),
            user_id=str(body.get("id") or ""),
            phone_number=str(body.get("phone_number") or "").strip(),
            country=str(body.get("country") or base["country"]),
            created=created_ts,
        )
        return base
    except Exception as exc:
        if raise_on_transport_error:
            raise
        base.update(status="unknown", detail=f"exception:{type(exc).__name__}")
        return base
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)


def check_promo_token(
    access_token: str,
    coupon: str = DEFAULT_COUPON,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    *,
    timeout: int = 15,
    session=None,
    session_factory: Callable | None = None,
    session_get: Callable | None = None,
    raise_on_transport_error: bool = False,
    known_plan_type: str = "",
    has_team_workspace: bool | None = None,
) -> dict[str, Any]:
    token = str(access_token or "").strip()
    coupon = normalize_coupon_input(coupon) or str(coupon or DEFAULT_COUPON).strip() or DEFAULT_COUPON
    jwt_plan_type = token_plan_type(token)
    effective_plan = str(known_plan_type or "").strip().lower() or jwt_plan_type
    if not token:
        return {"campaign_id": coupon, "status": "unknown", "eligible": None, "state": "", "error": "missing_access_token", "detail": "", "checked_at": checked_at()}
    coupon_low = coupon.lower()
    is_team_coupon = coupon_low.startswith(("team-", "business-"))
    is_personal_paid_coupon = coupon_low.startswith(("plus-", "go-", "pro-"))
    already_team_plan = (
        bool(has_team_workspace)
        if has_team_workspace is not None
        else any(m in effective_plan for m in ("team", "business", "enterprise", "edu"))
    )
    if is_team_coupon:
        if already_team_plan:
            return {
                "campaign_id": coupon,
                "status": "skipped",
                "eligible": None,
                "state": "",
                "error": "non_free_account",
                "detail": f"已有活跃 Team 工作区（plan={effective_plan or 'team'}）",
                "checked_at": checked_at(),
            }
    elif is_personal_paid_coupon:
        if effective_plan and effective_plan not in ("free", "guest"):
            return {
                "campaign_id": coupon,
                "status": "skipped",
                "eligible": None,
                "state": "",
                "error": "non_free_account",
                "detail": f"非 Free 账号（plan={effective_plan}）",
                "checked_at": checked_at(),
            }

    owns_session = session is None
    active_session = session
    try:
        factory = session_factory or build_token_check_session
        getter = session_get or _default_getter
        if active_session is None:
            active_session = factory(token, proxy_url, storage_state_json)
        # 浏览器真实定价页流程用的就是 true（HAR 抓包确认），保持一致避免服务端按
        # "非链接带入优惠券"分支返回不同资格结果。
        query = urlencode({"coupon": coupon, "is_coupon_from_query_param": "true"})
        response = getter(
            active_session,
            f"{PROMO_URL}?{query}",
            headers={**PROMO_HEADERS, "Authorization": f"Bearer {token}"},
            timeout=max(1, int(timeout or 15)),
        )
        if int(getattr(response, "status_code", 0) or 0) != 200:
            return {
                "campaign_id": coupon,
                "status": "http_error",
                "eligible": None,
                "state": "",
                "error": f"http_{int(getattr(response, 'status_code', 0) or 0)}",
                "detail": "",
                "response_body": str(getattr(response, "text", "") or "")[:400],
                "checked_at": checked_at(),
            }
        try:
            body = response.json()
        except Exception:
            return {
                "campaign_id": coupon,
                "status": "unknown",
                "eligible": None,
                "state": "",
                "error": "invalid_json",
                "detail": "",
                "checked_at": checked_at(),
            }
        if not isinstance(body, dict):
            return {
                "campaign_id": coupon,
                "status": "unknown",
                "eligible": None,
                "state": "",
                "error": "invalid_response",
                "detail": "",
                "response_body": str(body)[:400],
                "checked_at": checked_at(),
            }
        result = classify_promo_response(body, coupon)
        result["response_body"] = str(getattr(response, "text", "") or "")[:400]
        return result
    except Exception as exc:
        if raise_on_transport_error:
            raise
        return {
            "campaign_id": coupon,
            "status": "unknown",
            "eligible": None,
            "state": "",
            "error": f"exception:{type(exc).__name__}",
            "detail": "",
            "checked_at": checked_at(),
        }
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)


def check_promos_token(
    access_token: str,
    coupons: Iterable[str] = DEFAULT_PROMO_COUPONS,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    *,
    include_v4: bool = True,
    timeout: int = 15,
    session=None,
    session_factory: Callable | None = None,
    session_get: Callable | None = None,
    raise_on_transport_error: bool = False,
) -> dict[str, Any]:
    coupon_list: list[str] = []
    for raw in coupons or ():
        cid = str(raw or "").strip()
        if cid and cid not in coupon_list:
            coupon_list.append(cid)
    if not coupon_list:
        coupon_list = [DEFAULT_COUPON]

    factory = session_factory or build_token_check_session
    active_session = session
    owns_session = False
    if active_session is None and str(access_token or "").strip():
        active_session = factory(access_token, proxy_url, storage_state_json)
        owns_session = True

    results: dict[str, dict[str, Any]] = {}
    v4: dict[str, Any] = {}
    try:
        for cid in coupon_list:
            results[cid] = check_promo_token(
                access_token,
                cid,
                proxy_url,
                storage_state_json,
                timeout=timeout,
                session=active_session,
                session_factory=factory,
                session_get=session_get,
                raise_on_transport_error=raise_on_transport_error,
            )
        if include_v4:
            v4 = check_v4_campaigns(
                access_token,
                proxy_url,
                storage_state_json,
                timeout=max(timeout, 20),
                session=active_session,
                session_factory=factory,
                session_get=session_get,
                raise_on_transport_error=raise_on_transport_error,
            )
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)

    eligible_coupons = [cid for cid in coupon_list if str((results.get(cid) or {}).get("status") or "") == "eligible"]
    primary = results.get(eligible_coupons[0]) if eligible_coupons else results.get(coupon_list[0], {})
    return {
        "coupons": coupon_list,
        "results": results,
        "eligible_coupons": eligible_coupons,
        "v4": v4,
        "v4_campaigns": list(v4.get("campaigns") or []),
        "primary": primary,
    }


def build_check_payload(
    me: dict[str, Any],
    promo: dict[str, Any],
    *,
    promos: dict[str, dict[str, Any]] | None = None,
    v4: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Flatten check results into fields compatible with Session JSON exports."""
    promo_map = {str(k): dict(v) for k, v in (promos or {}).items() if isinstance(v, dict)}
    if not promo_map and isinstance(promo, dict):
        cid = str(promo.get("campaign_id") or DEFAULT_COUPON).strip() or DEFAULT_COUPON
        if str(promo.get("status") or "") not in ("", "not_run"):
            promo_map[cid] = dict(promo)
    eligible_coupons = [cid for cid, item in promo_map.items() if str(item.get("status") or "") == "eligible"]
    v4_campaigns = list((v4 or {}).get("campaigns") or []) if isinstance(v4, dict) else []
    payload: dict[str, Any] = {
        "me_check_status": str(me.get("status") or "unknown"),
        "me_check_http_status": int(me.get("http_status") or 0),
        "me_check_checked_at": str(me.get("checked_at") or ""),
        "me_check_detail": str(me.get("detail") or ""),
        "me_check_email": str(me.get("email") or ""),
        "me_check_name": str(me.get("name") or ""),
        "me_check_user_id": str(me.get("user_id") or ""),
        "me_check_country": str(me.get("country") or ""),
        "me_check_plan_type": str(me.get("plan_type") or "unknown"),
        "me_check_fingerprint": str(me.get("core.fingerprint") or ""),
        "promo_check_status": str(promo.get("status") or "unknown"),
        "promo_check_eligible": promo.get("eligible"),
        "promo_check_state": str(promo.get("state") or ""),
        "promo_check_campaign_id": str(promo.get("campaign_id") or DEFAULT_COUPON),
        "promo_check_checked_at": str(promo.get("checked_at") or ""),
        "promo_check_error": str(promo.get("error") or ""),
        "promo_check_detail": str(promo.get("detail") or ""),
        "promo_check_redeemed_by_user": bool(promo.get("redeemed_by_user")),
        "promo_check_redeemed_by_workspace": bool(promo.get("redeemed_by_workspace")),
        "promo_eligible_coupons": eligible_coupons,
        "promo_v4_campaigns": v4_campaigns,
        "promo_checks": promo_map,
        "token_check": dict(me),
        "promo_check": dict(promo),
    }
    if TEAM_COUPON in promo_map:
        payload["promo_team_status"] = str(promo_map[TEAM_COUPON].get("status") or "unknown")
    if DEFAULT_COUPON in promo_map:
        payload["promo_plus_status"] = str(promo_map[DEFAULT_COUPON].get("status") or "unknown")
    if isinstance(v4, dict) and v4:
        payload["promo_v4_check"] = dict(v4)
    return payload
