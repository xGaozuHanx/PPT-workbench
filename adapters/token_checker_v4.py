"""ChatGPT accounts/check/v4 campaign, team role, workspace seat stats, and invite revocation."""
from __future__ import annotations

import sys
import time
from typing import Any, Callable, Iterable
from urllib.parse import urlencode

from core.core_utils import decode_jwt_payload


def _tc_hook(name: str, default: Any) -> Any:
    mod = sys.modules.get("adapters.token_checker") or sys.modules.get("adapters.token_checker")
    return getattr(mod, name, default) if mod is not None else default


from adapters.token_checker_common import (
    ME_HEADERS,
    V4_CHECK_URL,
    V4_HEADERS,
    _body,
    _body_has_account_deactivated,
    _close_session_safely,
    _default_getter,
    _default_requester,
    _message_from,
    build_token_check_session,
    checked_at,
    token_is_expired,
)


_TEAM_ROLE_PRIORITY: dict[str, int] = {
    "primary_owner": 5,
    "co_owner": 4,
    "owner": 3,
    "admin": 2,
    "member": 1,
}


def extract_jwt_user_id(access_token: str) -> str:
    """Extract ChatGPT user id (e.g. ``user-...``) from an OpenAI access token JWT."""
    claims = decode_jwt_payload(str(access_token or "").strip())
    if not isinstance(claims, dict):
        return ""
    auth_block = claims.get("https://api.openai.com/auth")
    if isinstance(auth_block, dict):
        uid = str(auth_block.get("chatgpt_user_id") or auth_block.get("user_id") or "").strip()
        if uid:
            return uid
    return str(claims.get("chatgpt_user_id") or claims.get("user_id") or "").strip()


def classify_workspace_team_role(
    raw_role: Any,
    account_owner_id: Any = "",
    current_user_id: Any = "",
) -> tuple[str, bool]:
    """Normalize OpenAI workspace ``account_user_role`` & ``account_owner_id`` into ``(team_role, is_primary_owner)``.

    Returns one of ``primary_owner``, ``co_owner``, ``owner``, ``admin``, ``member``, or ``""``.
    """
    role_low = str(raw_role or "").strip().lower()
    owner_id = str(account_owner_id or "").strip()
    user_id = str(current_user_id or "").strip()
    is_primary = bool(owner_id and user_id and owner_id == user_id)
    if is_primary:
        return "primary_owner", True
    if role_low in ("primary-owner", "primary_owner"):
        return "primary_owner", True
    if role_low in ("account-owner", "owner", "co-owner", "co_owner"):
        if owner_id and user_id:
            return "co_owner", False
        return "owner", False
    if role_low in ("account-admin", "admin"):
        return "admin", False
    if role_low in ("standard-user", "standard_user", "member", "account-member", "user"):
        return "member", False
    return "", False


def summarize_team_role(team_workspaces: Iterable[dict[str, Any]] | None) -> str:
    """Pick the highest-privilege role across Team workspaces (preferring active workspaces)."""
    ws_list = [w for w in (team_workspaces or []) if isinstance(w, dict)]
    if not ws_list:
        return ""
    active_ws = [w for w in ws_list if bool(w.get("active", True)) and not bool(w.get("deactivated", False))]
    candidates = active_ws or ws_list
    best_role = ""
    best_score = 0
    for w in candidates:
        role = str(w.get("team_role") or "").strip().lower()
        if not role:
            role, _ = classify_workspace_team_role(
                w.get("role") or w.get("account_user_role"),
                w.get("account_owner_id"),
                "",
            )
        if w.get("is_primary_owner") is True:
            role = "primary_owner"
        score = _TEAM_ROLE_PRIORITY.get(role, 0)
        if score > best_score:
            best_score = score
            best_role = role
    return best_role


_TEAM_PREMIUM_PLAN_MARKERS = (
    "prolite",
    "pro_lite",
    "pro-lite",
    "business_pro",
    "team_pro",
    "business_premium",
    "team_premium",
)
_TEAM_STANDARD_PLAN_MARKERS = ("team", "business", "enterprise", "edu")


def classify_workspace_seat_tier(plan_type: Any) -> str:
    """Classify a workspace plan_type into Team seat tier: 'premium' (ProLite) | 'standard' | ''."""
    plan = str(plan_type or "").strip().lower()
    if not plan:
        return ""
    if any(m in plan for m in _TEAM_PREMIUM_PLAN_MARKERS):
        return "premium"
    if any(m in plan for m in _TEAM_STANDARD_PLAN_MARKERS):
        return "standard"
    return ""


def summarize_team_seat_tier(team_workspaces: Iterable[dict[str, Any]] | None) -> str:
    """Resolve Team seat tier across workspaces (preferring active workspaces and 'premium' over 'standard')."""
    ws_list = [w for w in (team_workspaces or []) if isinstance(w, dict)]
    if not ws_list:
        return ""
    active_ws = [w for w in ws_list if bool(w.get("active", True)) and not bool(w.get("deactivated", False))]
    for pool in (active_ws, ws_list):
        if not pool:
            continue
        found_standard = False
        for w in pool:
            tier = str(w.get("seat_tier") or "").strip().lower()
            if tier not in ("premium", "standard"):
                tier = classify_workspace_seat_tier(w.get("plan_type"))
            if tier == "premium":
                return "premium"
            if tier == "standard":
                found_standard = True
        if found_standard:
            return "standard"
    return ""


def classify_v4_account_type(
    workspaces: list[dict[str, Any]] | None,
    plan_types: list[str] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Resolve highest-tier active account_type (team / pro / plus / free) from v4 accounts payload."""
    ws_list = [w for w in (workspaces or []) if isinstance(w, dict)]
    team_markers = ("team", "business", "enterprise", "edu")

    active_team: list[dict[str, Any]] = []
    has_active_pro = False
    has_active_plus = False
    has_free = False

    for w in ws_list:
        plan = str(w.get("plan_type") or "").strip().lower()
        structure = str(w.get("structure") or "").strip().lower()
        active = bool(w.get("active", True)) and not bool(w.get("deactivated", False))
        if any(m in plan for m in team_markers) or (structure == "workspace" and plan not in ("", "free", "guest")):
            if active:
                active_team.append(w)
            continue
        if "pro" in plan:
            if active:
                has_active_pro = True
            continue
        if "plus" in plan:
            if active:
                has_active_plus = True
            continue
        if plan in ("free", "guest", "none", "no_plan", "basic"):
            has_free = True

    if active_team:
        return "team", active_team
    if has_active_pro:
        return "pro", []
    if has_active_plus:
        return "plus", []
    if has_free:
        return "free", []

    if not ws_list and plan_types:
        low_plans = [str(p or "").strip().lower() for p in plan_types if str(p or "").strip()]
        if any(any(m in p for m in team_markers) for p in low_plans):
            return "team", []
        if any("pro" in p for p in low_plans):
            return "pro", []
        if any("plus" in p for p in low_plans):
            return "plus", []
        if any(p in ("free", "guest", "none", "no_plan", "basic") for p in low_plans):
            return "free", []
    return "", []


def check_v4_campaigns(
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
    base: dict[str, Any] = {
        "status": "unknown",
        "http_status": 0,
        "campaigns": [],
        "campaign_details": [],
        "entitlement_trial": None,
        "applied_discounts": [],
        "personal_plan_type": "",
        "plan_types": [],
        "workspaces": [],
        "team_workspaces": [],
        "has_team_workspace": False,
        "team_role": "",
        "detected_account_type": "",
        "checked_at": checked_at(),
        "error": "",
    }
    if not token:
        base["error"] = "missing_access_token"
        return base
    owns_session = session is None
    active_session = session
    try:
        factory = session_factory or _tc_hook("build_token_check_session", build_token_check_session)
        getter = session_get or _tc_hook("_default_getter", _default_getter)
        if active_session is None:
            active_session = factory(token, proxy_url, storage_state_json)
        response = getter(
            active_session,
            V4_CHECK_URL,
            headers={**V4_HEADERS, "Authorization": f"Bearer {token}"},
            timeout=max(1, int(timeout or 20)),
        )
        http_status = int(getattr(response, "status_code", 0) or 0)
        base["http_status"] = http_status
        if http_status != 200:
            base.update(status="http_error", error=f"http_{http_status}")
            return base
        body = _body(response)
        accounts = body.get("accounts")
        if not isinstance(accounts, dict):
            base.update(status="unknown", error="invalid_response")
            return base
        campaigns: list[str] = []
        campaign_details: list[dict[str, Any]] = []
        seen_detail_ids: set[str] = set()
        entitlement_trial: dict[str, Any] | None = None
        applied_discounts: list[dict[str, Any]] = []
        seen_applied: set[str] = set()
        personal_plan_type = ""
        plan_types: list[str] = []
        workspaces: list[dict[str, Any]] = []
        current_user_id = extract_jwt_user_id(token)
        paid_markers = ("team", "business", "enterprise", "edu", "plus", "pro")
        for account_id_key, entry in accounts.items():
            if not isinstance(entry, dict):
                continue
            acct = entry.get("account") if isinstance(entry.get("account"), dict) else {}
            ent = entry.get("entitlement") if isinstance(entry.get("entitlement"), dict) else {}
            plan_type = str(acct.get("plan_type") or "").strip().lower()
            structure = str(acct.get("structure") or "").strip().lower()
            name = str(acct.get("name") or "").strip()
            raw_role = str(acct.get("account_user_role") or acct.get("role") or "").strip().lower()
            owner_id = str(acct.get("account_owner_id") or "").strip()
            ws_team_role, is_primary_owner = classify_workspace_team_role(raw_role, owner_id, current_user_id)
            is_deactivated = bool(acct.get("is_deactivated"))
            has_active_sub = ent.get("has_active_subscription")
            if has_active_sub is None and "has_active_subscription" in acct:
                has_active_sub = acct.get("has_active_subscription")
            is_paid_plan = any(m in plan_type for m in paid_markers)
            active = (not is_deactivated) and (has_active_sub is not False if is_paid_plan else True)
            if structure == "personal" or account_id_key == "default":
                if plan_type and (not personal_plan_type or (active and personal_plan_type in ("free", "guest"))):
                    personal_plan_type = plan_type if active else "free"
            if plan_type and plan_type not in plan_types:
                plan_types.append(plan_type)
            if plan_type or structure or name:
                last_sub = entry.get("last_active_subscription") if isinstance(entry.get("last_active_subscription"), dict) else {}
                raw_hard_exp = str(ent.get("expires_at") or "").strip()
                raw_renews_at = str(ent.get("renews_at") or "").strip()
                raw_cancels_at = str(ent.get("cancels_at") or "").strip()
                sub_will_renew = last_sub.get("will_renew") if isinstance(last_sub.get("will_renew"), bool) else None
                if sub_will_renew is None:
                    if raw_cancels_at:
                        sub_will_renew = False
                    elif raw_renews_at:
                        sub_will_renew = True
                # OpenAI adds a +6h internal webhook grace buffer to entitlement.expires_at;
                # cancels_at / renews_at matches /backend-api/subscriptions active_until and Billing UI.
                if sub_will_renew is False and raw_cancels_at:
                    canonical_exp = raw_cancels_at
                elif raw_cancels_at and not raw_renews_at:
                    canonical_exp = raw_cancels_at
                elif raw_renews_at:
                    canonical_exp = raw_renews_at
                else:
                    canonical_exp = raw_hard_exp

                ws_item: dict[str, Any] = {
                    "account_id": str(acct.get("account_id") or account_id_key or "").strip(),
                    "plan_type": plan_type,
                    "structure": structure,
                    "name": name,
                    "active": active,
                    "deactivated": is_deactivated,
                    "expires_at": canonical_exp,
                }
                if raw_hard_exp and raw_hard_exp != canonical_exp:
                    ws_item["hard_expires_at"] = raw_hard_exp
                if raw_renews_at:
                    ws_item["renews_at"] = raw_renews_at
                if raw_cancels_at:
                    ws_item["cancels_at"] = raw_cancels_at
                if sub_will_renew is not None:
                    ws_item["will_renew"] = sub_will_renew
                if ent.get("is_delinquent") is True:
                    ws_item["is_delinquent"] = True
                if ent.get("billing_period"):
                    ws_item["billing_period"] = str(ent.get("billing_period") or "").strip()
                if ent.get("billing_currency"):
                    ws_item["billing_currency"] = str(ent.get("billing_currency") or "").strip()
                if raw_role:
                    ws_item["role"] = raw_role
                if owner_id:
                    ws_item["account_owner_id"] = owner_id
                if ws_team_role:
                    ws_item["team_role"] = ws_team_role
                    ws_item["is_primary_owner"] = is_primary_owner
                ws_seat_tier = classify_workspace_seat_tier(plan_type)
                if ws_seat_tier:
                    ws_item["seat_tier"] = ws_seat_tier
                workspaces.append(ws_item)

            trial_raw = ent.get("trial")
            if trial_raw and entitlement_trial is None:
                if isinstance(trial_raw, dict):
                    entitlement_trial = {
                        "id": str(trial_raw.get("promo_campaign_id") or trial_raw.get("id") or trial_raw.get("type") or "").strip(),
                        "type": str(trial_raw.get("type") or "").strip(),
                        "plan_type": str(trial_raw.get("plan_type") or plan_type).strip().lower(),
                        "expires_at": str(trial_raw.get("expires_at") or trial_raw.get("end_at") or "").strip(),
                    }
                else:
                    entitlement_trial = {"id": str(trial_raw).strip(), "type": str(trial_raw).strip(), "plan_type": plan_type}

            raw_discounts: list[dict[str, Any]] = []
            if isinstance(ent.get("discount"), dict):
                raw_discounts.append(ent["discount"])
            if isinstance(ent.get("applied_discounts"), list):
                raw_discounts.extend(d for d in ent["applied_discounts"] if isinstance(d, dict))
            for d_item in raw_discounts:
                dcid = str(d_item.get("promo_campaign_id") or d_item.get("coupon") or d_item.get("id") or "").strip()
                if not dcid or dcid.lower() in seen_applied:
                    continue
                seen_applied.add(dcid.lower())
                applied_discounts.append(
                    {
                        "promo_campaign_id": dcid,
                        "plan_type": plan_type,
                        "percent_off": d_item.get("percent_off") if d_item.get("percent_off") is not None else d_item.get("discount_percent"),
                        "amount_off": d_item.get("amount_off"),
                        "currency": str(d_item.get("currency") or "").strip(),
                        "ends_at": str(d_item.get("ends_at") or d_item.get("expires_at") or "").strip(),
                    }
                )

            eligible = entry.get("eligible_promo_campaigns")
            eligible_items: list[tuple[str, Any]] = []
            if isinstance(eligible, dict):
                eligible_items = [(str(k or ""), v) for k, v in eligible.items()]
            elif isinstance(eligible, list):
                eligible_items = [("", v) for v in eligible]
            for key, value in eligible_items:
                if isinstance(value, dict):
                    cid = str(value.get("id") or value.get("promo_campaign_id") or key or "").strip()
                else:
                    cid = str(value or key or "").strip()
                if not cid:
                    continue
                if cid not in campaigns:
                    campaigns.append(cid)
                if cid.lower() not in seen_detail_ids:
                    seen_detail_ids.add(cid.lower())
                    detail_item: dict[str, Any] = {"id": cid, "family": str(key or "").strip()}
                    if isinstance(value, dict):
                        for fld in (
                            "plan_type",
                            "discount_type",
                            "discount_percent",
                            "percent_off",
                            "duration_months",
                            "duration_days",
                            "trial_days",
                            "title",
                            "description",
                            "expires_at",
                            "end_at",
                            "currency",
                            "discounted_price",
                        ):
                            if value.get(fld) not in (None, ""):
                                detail_item[fld] = value.get(fld)
                    campaign_details.append(detail_item)
        detected_type, team_workspaces = classify_v4_account_type(workspaces, plan_types)
        team_role = summarize_team_role(team_workspaces)
        team_seat_tier = summarize_team_seat_tier(team_workspaces)
        base.update(
            status="ok",
            campaigns=campaigns,
            campaign_details=campaign_details,
            entitlement_trial=entitlement_trial,
            applied_discounts=applied_discounts,
            personal_plan_type=personal_plan_type,
            plan_types=plan_types,
            workspaces=workspaces,
            team_workspaces=team_workspaces,
            has_team_workspace=bool(team_workspaces),
            team_role=team_role,
            team_seat_tier=team_seat_tier,
            detected_account_type=detected_type,
        )
        return base
    except Exception as exc:
        if raise_on_transport_error:
            raise
        base.update(status="unknown", error=f"exception:{type(exc).__name__}")
        return base
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)


def fetch_team_workspace_seat_stats(
    access_token: str,
    workspace_id: str,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    *,
    workspace_name: str = "",
    timeout: int = 20,
    session=None,
    session_factory: Callable | None = None,
    session_get: Callable | None = None,
    raise_on_transport_error: bool = False,
) -> dict[str, Any]:
    """Fetch Team workspace seat usage and historical invite / kick counts via read-only OpenAI endpoints."""
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    base: dict[str, Any] = {
        "status": "unknown",
        "http_status": 0,
        "workspace_id": ws_id,
        "workspace_name": str(workspace_name or "").strip(),
        "seats_in_use": 0,
        "seats_entitled": 0,
        "total_invites_sent": 0,
        "accepted_total": 0,
        "kicked_or_left": 0,
        "pending_invites": 0,
        "kicked_emails": [],
        "pending_emails": [],
        "pending_invites_detail": [],
        "checked_at": checked_at(),
        "error": "",
    }
    if not token or not ws_id:
        base["error"] = "missing_token_or_workspace_id"
        return base

    owns_session = session is None
    active_session = session
    req_timeout = max(1, int(timeout or 20))
    try:
        factory = session_factory or _tc_hook("build_token_check_session", build_token_check_session)
        getter = session_get or _tc_hook("_default_getter", _default_getter)
        if active_session is None:
            active_session = factory(token, proxy_url, storage_state_json)

        def _get_json(path: str) -> tuple[int, dict[str, Any]]:
            url = f"https://chatgpt.com{path}"
            target_path = path.split("?", 1)[0]
            resp = getter(
                active_session,
                url,
                headers={
                    **ME_HEADERS,
                    "Authorization": f"Bearer {token}",
                    "ChatGPT-Account-Id": ws_id,
                    "x-openai-target-path": target_path,
                    "x-openai-target-route": target_path,
                },
                timeout=req_timeout,
            )
            st = int(getattr(resp, "status_code", 0) or 0)
            return st, (_body(resp) if st == 200 else {})

        # 1) Subscription seat entitlement, usage & authoritative billing period end (active_until)
        sub_st, sub_body = _get_json(f"/backend-api/subscriptions?account_id={ws_id}")
        base["http_status"] = sub_st
        if sub_st in (401, 403):
            base.update(status="forbidden" if sub_st == 403 else "unauthorized", error=f"http_{sub_st}")
            return base
        sub_dict = sub_body if isinstance(sub_body, dict) else {}
        seats_in_use = int(sub_dict.get("seats_in_use") or 0)
        seats_entitled = int(sub_dict.get("seats_entitled") or sub_dict.get("seats") or 0)
        sub_plan_type = str(sub_dict.get("plan_type") or "").strip().lower()
        raw_seat_capacity = sub_dict.get("seat_capacity")
        seat_capacity: list[dict[str, Any]] = []
        if isinstance(raw_seat_capacity, list):
            for cap_entry in raw_seat_capacity:
                if not isinstance(cap_entry, dict):
                    continue
                cap_clean: dict[str, Any] = {}
                cap_type = str(cap_entry.get("type") or cap_entry.get("seat_type") or "").strip().lower()
                if cap_type:
                    cap_clean["type"] = cap_type
                for num_key in ("paid", "used", "quantity", "entitled", "seats_in_use", "seats_entitled"):
                    if cap_entry.get(num_key) is not None:
                        try:
                            cap_clean[num_key] = int(cap_entry[num_key])
                        except (TypeError, ValueError):
                            pass
                if cap_clean:
                    seat_capacity.append(cap_clean)
        sub_ent = sub_dict.get("entitlement") if isinstance(sub_dict.get("entitlement"), dict) else {}
        sub_active_until = str(sub_dict.get("active_until") or "").strip()
        sub_active_start = str(sub_dict.get("active_start") or "").strip()
        sub_renews_at = str(sub_ent.get("renews_at") or "").strip()
        sub_cancels_at = str(sub_ent.get("cancels_at") or "").strip()
        sub_hard_expires_at = str(sub_ent.get("expires_at") or "").strip()
        sub_will_renew = sub_dict.get("will_renew") if isinstance(sub_dict.get("will_renew"), bool) else None
        if sub_will_renew is None:
            last_sub_blk = sub_dict.get("last_active_subscription") if isinstance(sub_dict.get("last_active_subscription"), dict) else {}
            if isinstance(last_sub_blk.get("will_renew"), bool):
                sub_will_renew = last_sub_blk["will_renew"]
        sub_is_delinquent = bool(sub_dict.get("is_delinquent") or sub_ent.get("is_delinquent"))
        sub_billing_period = str(sub_dict.get("billing_period") or sub_ent.get("billing_period") or "").strip()
        sub_billing_currency = str(sub_dict.get("billing_currency") or sub_ent.get("billing_currency") or "").strip()
        canonical_sub_exp = (
            sub_active_until
            or (sub_cancels_at if sub_will_renew is False and sub_cancels_at else "")
            or sub_renews_at
            or sub_cancels_at
            or sub_hard_expires_at
        )

        # 2) Current workspace members (paginated up to 500)
        cur_emails: set[str] = set()
        members_detail: list[dict[str, str]] = []
        users_total = 0
        offset = 0
        for _ in range(5):
            u_st, u_body = _get_json(f"/backend-api/accounts/{ws_id}/users?offset={offset}&limit=100")
            if u_st in (401, 403):
                base.update(status="forbidden" if u_st == 403 else "unauthorized", http_status=u_st, error=f"http_{u_st}")
                return base
            if u_st != 200:
                base.update(status="http_error", http_status=u_st, error=f"users_http_{u_st}")
                return base
            items = u_body.get("items") if isinstance(u_body.get("items"), list) else []
            users_total = int(u_body.get("total") or len(cur_emails) + len(items))
            for u in items:
                if isinstance(u, dict):
                    em = str(u.get("email") or "").strip().lower()
                    if em and em not in cur_emails:
                        cur_emails.add(em)
                        members_detail.append(
                            {
                                "id": str(u.get("id") or u.get("user_id") or "").strip(),
                                "email": em,
                                "name": str(u.get("name") or "").strip(),
                                "role": str(u.get("role") or "").strip(),
                                "created_time": str(u.get("created_time") or u.get("created") or "").strip(),
                            }
                        )
            if not items or len(cur_emails) >= users_total:
                break
            offset += len(items)
        if seats_in_use <= 0 and users_total > 0:
            seats_in_use = users_total

        # 3) Historical + pending invites (include_expired=true exposes full invite history)
        all_invites: list[dict[str, Any]] = []
        offset = 0
        for _ in range(10):
            i_st, i_body = _get_json(
                f"/backend-api/accounts/{ws_id}/invites?offset={offset}&limit=100&include_expired=true"
            )
            if i_st in (401, 403):
                base.update(status="forbidden" if i_st == 403 else "unauthorized", http_status=i_st, error=f"http_{i_st}")
                return base
            if i_st != 200:
                base.update(status="http_error", http_status=i_st, error=f"invites_http_{i_st}")
                return base
            items = [x for x in (i_body.get("items") or []) if isinstance(x, dict)]
            all_invites.extend(items)
            inv_total = int(i_body.get("total") or len(all_invites))
            if not items or len(all_invites) >= inv_total:
                break
            offset += len(items)

        accepted_counts: dict[str, int] = {}
        accepted_total = 0
        pending_emails: list[str] = []
        pending_invites_detail: list[dict[str, str]] = []
        for inv in all_invites:
            st_val = inv.get("status")
            em = str(inv.get("email_address") or inv.get("email") or "").strip().lower()
            if st_val == 3:
                accepted_total += 1
                if em:
                    accepted_counts[em] = accepted_counts.get(em, 0) + 1
            elif st_val == 2:
                if em and em not in pending_emails:
                    pending_emails.append(em)
                    pending_invites_detail.append(
                        {
                            "id": str(inv.get("id") or inv.get("invite_id") or "").strip(),
                            "email_address": em,
                            "created_time": str(inv.get("created_time") or inv.get("created_at") or "").strip(),
                        }
                    )

        kicked_emails: list[str] = []
        kicked_or_left = 0
        for em, cnt in accepted_counts.items():
            departures = max(0, cnt - (1 if em in cur_emails else 0))
            if departures > 0:
                kicked_or_left += departures
                kicked_emails.append(f"{em} (×{departures})" if departures > 1 else em)

        base.update(
            status="ok",
            http_status=200,
            seats_in_use=seats_in_use,
            seats_entitled=seats_entitled,
            plan_type=sub_plan_type,
            seat_capacity=seat_capacity,
            total_invites_sent=len(all_invites),
            accepted_total=accepted_total,
            kicked_or_left=kicked_or_left,
            pending_invites=len(pending_emails),
            kicked_emails=kicked_emails,
            pending_emails=pending_emails,
            pending_invites_detail=pending_invites_detail,
            members_detail=members_detail,
            active_start=sub_active_start,
            active_until=sub_active_until,
            expires_at=canonical_sub_exp,
            renews_at=sub_renews_at,
            cancels_at=sub_cancels_at,
            hard_expires_at=sub_hard_expires_at,
            will_renew=sub_will_renew,
            is_delinquent=sub_is_delinquent,
            billing_period=sub_billing_period,
            billing_currency=sub_billing_currency,
        )
        return base
    except Exception as exc:
        if raise_on_transport_error:
            raise
        base.update(status="unknown", error=f"exception:{type(exc).__name__}")
        return base
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)


def revoke_team_workspace_invites(
    access_token: str,
    workspace_id: str,
    target_emails: Iterable[str] | None = None,
    pending_invites_detail: list[dict[str, Any]] | None = None,
    proxy_url: str = "",
    storage_state_json: str | dict = "",
    *,
    timeout: int = 20,
    session=None,
    session_factory: Callable | None = None,
    session_request: Callable | None = None,
    raise_on_transport_error: bool = False,
) -> dict[str, Any]:
    """Revoke pending Team workspace invitations by email, with invite-id DELETE fallback."""
    token = str(access_token or "").strip()
    ws_id = str(workspace_id or "").strip()
    base: dict[str, Any] = {
        "status": "unknown",
        "http_status": 0,
        "workspace_id": ws_id,
        "revoked": [],
        "failed": [],
        "revoked_count": 0,
        "failed_count": 0,
        "checked_at": checked_at(),
        "error": "",
    }
    if not token or not ws_id:
        base["error"] = "missing_token_or_workspace_id"
        return base

    owns_session = session is None
    active_session = session
    req_timeout = max(1, int(timeout or 20))
    try:
        factory = session_factory or _tc_hook("build_token_check_session", build_token_check_session)
        requester = session_request or _tc_hook("_default_requester", _default_requester)
        if active_session is None:
            active_session = factory(token, proxy_url, storage_state_json)

        def _headers(target_path: str, *, json_body: bool = False) -> dict[str, str]:
            hdrs = {
                **ME_HEADERS,
                "Authorization": f"Bearer {token}",
                "ChatGPT-Account-Id": ws_id,
                "x-openai-target-path": target_path,
                "x-openai-target-route": target_path,
            }
            if json_body:
                hdrs["Content-Type"] = "application/json"
            return hdrs

        id_by_email: dict[str, str] = {}
        detail_emails: list[str] = []
        for item in pending_invites_detail or ():
            if not isinstance(item, dict):
                continue
            em = str(item.get("email_address") or item.get("email") or "").strip().lower()
            inv_id = str(item.get("id") or item.get("invite_id") or "").strip()
            if not em:
                continue
            if inv_id and not id_by_email.get(em):
                id_by_email[em] = inv_id
            if em not in detail_emails:
                detail_emails.append(em)

        fetched_live_invites = False

        def _fetch_pending_invites() -> tuple[int, str, list[str]]:
            nonlocal fetched_live_invites
            fetched_live_invites = True
            list_path = f"/backend-api/accounts/{ws_id}/invites"
            resp = requester(
                active_session,
                "GET",
                f"https://chatgpt.com{list_path}?offset=0&limit=100",
                headers=_headers(list_path),
                timeout=req_timeout,
            )
            st = int(getattr(resp, "status_code", 0) or 0)
            if st != 200:
                return st, f"http_{st}" if st in (401, 403) else f"invites_http_{st}", []
            body = _body(resp)
            items = [x for x in (body.get("items") or []) if isinstance(x, dict)]
            live_emails: list[str] = []
            for inv in items:
                st_val = inv.get("status")
                if st_val is not None and st_val != 2:
                    continue
                em = str(inv.get("email_address") or inv.get("email") or "").strip().lower()
                if not em:
                    continue
                inv_id = str(inv.get("id") or inv.get("invite_id") or "").strip()
                if inv_id and not id_by_email.get(em):
                    id_by_email[em] = inv_id
                if em not in live_emails:
                    live_emails.append(em)
            return 200, "", live_emails

        cleaned_targets: list[str] = []
        for raw_em in target_emails or ():
            em = str(raw_em or "").strip().lower()
            if em and em not in cleaned_targets:
                cleaned_targets.append(em)

        if cleaned_targets:
            targets = cleaned_targets
        elif detail_emails:
            targets = detail_emails
        else:
            list_st, list_err, live_emails = _fetch_pending_invites()
            base["http_status"] = list_st
            if list_st != 200:
                status_name = (
                    "forbidden"
                    if list_st == 403
                    else "unauthorized"
                    if list_st == 401
                    else "http_error"
                )
                base.update(status=status_name, error=list_err)
                return base
            targets = live_emails

        if not targets:
            base.update(
                status="ok",
                http_status=200,
                revoked=[],
                failed=[],
                revoked_count=0,
                failed_count=0,
            )
            return base

        invites_path = f"/backend-api/accounts/{ws_id}/invites"
        invites_url = f"https://chatgpt.com{invites_path}"
        revoked: list[str] = []
        failed: list[dict[str, str]] = []
        last_status = 200

        for em in targets:
            try:
                resp = requester(
                    active_session,
                    "DELETE",
                    invites_url,
                    headers=_headers(invites_path, json_body=True),
                    json={"email_address": em},
                    timeout=req_timeout,
                )
                st = int(getattr(resp, "status_code", 0) or 0)
                last_status = st or last_status
                if 200 <= st < 300:
                    revoked.append(em)
                    continue

                if st in (404, 405):
                    inv_id = id_by_email.get(em, "")
                    if not inv_id and not fetched_live_invites:
                        _fetch_pending_invites()
                        inv_id = id_by_email.get(em, "")
                    if inv_id:
                        fb_path = f"{invites_path}/{inv_id}"
                        fb_resp = requester(
                            active_session,
                            "DELETE",
                            f"https://chatgpt.com{fb_path}",
                            headers=_headers(fb_path),
                            timeout=req_timeout,
                        )
                        fb_st = int(getattr(fb_resp, "status_code", 0) or 0)
                        last_status = fb_st or last_status
                        if 200 <= fb_st < 300:
                            revoked.append(em)
                            continue
                        fb_err = _message_from(_body(fb_resp), f"http_{fb_st}")
                        failed.append({"email": em, "error": fb_err})
                        continue

                err_msg = _message_from(_body(resp), f"http_{st}")
                failed.append({"email": em, "error": err_msg})
            except Exception as exc:
                if raise_on_transport_error:
                    raise
                failed.append({"email": em, "error": f"exception:{type(exc).__name__}"})

        base.update(
            status="ok",
            http_status=last_status,
            revoked=revoked,
            failed=failed,
            revoked_count=len(revoked),
            failed_count=len(failed),
        )
        return base
    except Exception as exc:
        if raise_on_transport_error:
            raise
        base.update(status="unknown", error=f"exception:{type(exc).__name__}")
        return base
    finally:
        if owns_session and active_session is not None:
            _close_session_safely(active_session)

