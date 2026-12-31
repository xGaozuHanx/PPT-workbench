"""Dynamic SQLite WHERE / ORDER BY query builder for account filtering."""
from __future__ import annotations

from datetime import datetime, timedelta
import time
from typing import Any

from .session_compaction import _iter_chunks


def build_account_filter_clause(
    *,
    group: str = "",
    account_type: str = "",
    stage: str = "",
    rt_filter: str = "",
    mfa_filter: str = "",
    phone_filter: str = "",
    iq_filter: str = "",
    promo_filter: str = "",
    time_filter: str = "",
    search: str = "",
    sort_by: str = "updated_at",
    sort_dir: str = "desc",
) -> tuple[str, list[Any], str, str]:
    """Build parameterized SQL WHERE/ORDER BY clauses for accounts/session queries."""
    where: list[str] = []
    params: list[Any] = []
    now_ts = int(time.time())

    if group and group not in ("全部", "all", "ALL"):
        where.append("a.group_name = ?")
        params.append(group)

    acct_type = str(account_type or "").strip().lower()
    if acct_type and acct_type not in ("全部", "all"):
        if acct_type == "paid":
            where.append("a.account_type COLLATE NOCASE IN ('team', 'plus', 'pro', 'business', 'enterprise')")
        elif acct_type == "free":
            where.append("(a.account_type = '' OR a.account_type COLLATE NOCASE = 'free')")
        elif acct_type == "team_primary_owner":
            where.append("COALESCE(s.team_role, '') = 'primary_owner'")
        elif acct_type == "team_owner":
            where.append("COALESCE(s.team_role, '') IN ('primary_owner', 'co_owner', 'owner')")
        elif acct_type == "team_member":
            where.append("COALESCE(s.team_role, '') = 'member'")
        else:
            where.append("a.account_type COLLATE NOCASE = ?")
            params.append(acct_type)

    if stage and stage not in ("全部", "all", "ALL"):
        if stage == "has_session":
            where.append("COALESCE(s.has_session, 0) = 1")
        elif stage == "no_session":
            where.append("COALESCE(s.has_session, 0) = 0")
        elif stage == "token_valid":
            where.append("(COALESCE(s.access_token, '') != '' AND (COALESCE(s.token_exp, 0) = 0 OR s.token_exp > ?))")
            params.append(now_ts + 60)
        elif stage == "token_expired":
            where.append("(COALESCE(s.access_token, '') != '' AND COALESCE(s.token_exp, 0) > 0 AND s.token_exp <= ?)")
            params.append(now_ts + 60)
        elif stage == "expiring_soon":
            where.append("(COALESCE(s.plan_exp, 0) > ? AND COALESCE(s.plan_exp, 0) <= ?)")
            params.extend([now_ts, now_ts + 7 * 86400])
        elif stage == "expiring_3d":
            where.append("(COALESCE(s.plan_exp, 0) > ? AND COALESCE(s.plan_exp, 0) <= ?)")
            params.extend([now_ts, now_ts + 3 * 86400])
        elif stage == "plan_expired":
            where.append("(COALESCE(s.plan_exp, 0) > 0 AND COALESCE(s.plan_exp, 0) <= ?)")
            params.append(now_ts)
        elif stage == "has_link":
            where.append("COALESCE(s.paylink_url, '') != ''")
        elif stage == "alive":
            where.append("COALESCE(s.liveness_status, '') IN ('alive', 'available', '正常')")
        else:
            where.append("a.status LIKE ?")
            params.append(f"%{stage}%")

    if rt_filter in ("has_rt", "有 RT"):
        where.append("a.openai_rt != ''")
    elif rt_filter in ("no_rt", "无 RT"):
        where.append("COALESCE(a.openai_rt, '') = ''")

    if mfa_filter in ("has_mfa", "有 2FA"):
        where.append("(a.openai_mfa_enabled = 1 OR COALESCE(a.openai_totp_secret, '') != '')")
    elif mfa_filter in ("no_mfa", "无 2FA"):
        where.append("(a.openai_mfa_enabled = 0 AND COALESCE(a.openai_totp_secret, '') = '')")

    if phone_filter in ("has_phone", "已接码", "1", "true"):
        where.append("COALESCE(a.auth_phone_number, '') != ''")
    elif phone_filter in ("no_phone", "未接码", "0", "false"):
        where.append("COALESCE(a.auth_phone_number, '') = ''")

    if iq_filter in ("high", "medium", "degraded"):
        where.append("COALESCE(s.iq_status, '') = ?")
        params.append(iq_filter)
    elif iq_filter == "unchecked":
        where.append("COALESCE(s.iq_status, '') = ''")

    pf = str(promo_filter or "").strip()
    pf_low = pf.lower()
    valid_pj = "CASE WHEN json_valid(s.promo_json) THEN s.promo_json ELSE '{}' END"
    elig_arr = f"CASE WHEN json_type({valid_pj}, '$.promo_eligible_coupons') = 'array' THEN json_extract({valid_pj}, '$.promo_eligible_coupons') ELSE '[]' END"
    v4_arr = f"CASE WHEN json_type({valid_pj}, '$.v4_campaigns') = 'array' THEN json_extract({valid_pj}, '$.v4_campaigns') ELSE '[]' END"
    pv4_arr = f"CASE WHEN json_type({valid_pj}, '$.promo_v4_campaigns') = 'array' THEN json_extract({valid_pj}, '$.promo_v4_campaigns') ELSE '[]' END"
    if pf_low == "eligible":
        where.append("COALESCE(s.promo_eligible, 0) = 1")
    elif pf_low == "not_eligible":
        where.append("COALESCE(s.promo_eligible, 0) = -1")
    elif pf_low in ("exclude_eligible", "no_trial"):
        where.append("COALESCE(s.promo_eligible, 0) != 1")
    elif pf_low == "unchecked":
        where.append(
            f"(COALESCE(s.promo_eligible, 0) = 0 "
            f"AND COALESCE(json_extract({valid_pj}, '$.promo_checked_at'), '') = '' "
            f"AND COALESCE(json_extract({valid_pj}, '$.promo_check_checked_at'), '') = '' "
            f"AND COALESCE(json_extract({valid_pj}, '$.promo_status'), '') = '' "
            f"AND COALESCE(json_extract({valid_pj}, '$.promo_team_status'), '') = '' "
            f"AND COALESCE(json_extract({valid_pj}, '$.promo_plus_status'), '') = '')"
        )
    elif pf_low == "redeemed":
        where.append(
            f"(COALESCE(json_extract({valid_pj}, '$.promo_summary_state'), '') = 'redeemed' "
            f"OR (json_type({valid_pj}, '$.promo_redeemed_coupons') = 'array' AND json_array_length(json_extract({valid_pj}, '$.promo_redeemed_coupons')) > 0) "
            f"OR COALESCE(s.promo_json, '') LIKE '%\"redeemed_by_user\": true%' "
            f"OR COALESCE(s.promo_json, '') LIKE '%\"redeemed_by_user\":true%' "
            f"OR COALESCE(s.promo_json, '') LIKE '%\"redeemed_by_workspace\": true%' "
            f"OR COALESCE(s.promo_json, '') LIKE '%\"redeemed_by_workspace\":true%')"
        )
    elif pf_low == "offline":
        where.append(
            f"(COALESCE(json_extract({valid_pj}, '$.promo_summary_state'), '') = 'offline' "
            f"OR (json_type({valid_pj}, '$.promo_offline_coupons') = 'array' AND json_array_length(json_extract({valid_pj}, '$.promo_offline_coupons')) > 0) "
            f"OR COALESCE(json_extract({valid_pj}, '$.promo_status'), '') = 'offline' "
            f"OR COALESCE(json_extract({valid_pj}, '$.promo_team_status'), '') = 'offline' "
            f"OR COALESCE(json_extract({valid_pj}, '$.promo_plus_status'), '') = 'offline')"
        )
    elif pf_low in ("team", "team-1-month-free"):
        where.append(
            f"(COALESCE(json_extract({valid_pj}, '$.promo_team_status'), '') = 'eligible' "
            f"OR EXISTS (SELECT 1 FROM json_each({elig_arr}) WHERE lower(value) = 'team-1-month-free') "
            f"OR EXISTS (SELECT 1 FROM json_each({v4_arr}) WHERE lower(value) = 'team-1-month-free') "
            f"OR EXISTS (SELECT 1 FROM json_each({pv4_arr}) WHERE lower(value) = 'team-1-month-free'))"
        )
    elif pf_low in ("plus", "plus-1-month-free"):
        where.append(
            f"(COALESCE(json_extract({valid_pj}, '$.promo_plus_status'), '') = 'eligible' "
            f"OR EXISTS (SELECT 1 FROM json_each({elig_arr}) WHERE lower(value) = 'plus-1-month-free') "
            f"OR EXISTS (SELECT 1 FROM json_each({v4_arr}) WHERE lower(value) = 'plus-1-month-free') "
            f"OR EXISTS (SELECT 1 FROM json_each({pv4_arr}) WHERE lower(value) = 'plus-1-month-free'))"
        )
    elif pf_low == "plus_discount":
        where.append(
            f"(EXISTS (SELECT 1 FROM json_each({elig_arr}) WHERE lower(value) LIKE 'plus-%' AND lower(value) != 'plus-1-month-free') "
            f"OR EXISTS (SELECT 1 FROM json_each({v4_arr}) WHERE lower(value) LIKE 'plus-%' AND lower(value) != 'plus-1-month-free') "
            f"OR EXISTS (SELECT 1 FROM json_each({pv4_arr}) WHERE lower(value) LIKE 'plus-%' AND lower(value) != 'plus-1-month-free'))"
        )
    elif pf_low == "go":
        where.append(
            f"(EXISTS (SELECT 1 FROM json_each({elig_arr}) WHERE lower(value) LIKE 'go-%') "
            f"OR EXISTS (SELECT 1 FROM json_each({v4_arr}) WHERE lower(value) LIKE 'go-%') "
            f"OR EXISTS (SELECT 1 FROM json_each({pv4_arr}) WHERE lower(value) LIKE 'go-%'))"
        )
    elif pf and pf_low not in ("all", "全部"):
        where.append(
            f"(EXISTS (SELECT 1 FROM json_each({elig_arr}) WHERE lower(value) = ?) "
            f"OR EXISTS (SELECT 1 FROM json_each({v4_arr}) WHERE lower(value) = ?) "
            f"OR EXISTS (SELECT 1 FROM json_each({pv4_arr}) WHERE lower(value) = ?))"
        )
        params.extend([pf_low, pf_low, pf_low])

    if time_filter in ("24h", "7d", "30d"):
        days = {"24h": 1, "7d": 7, "30d": 30}[time_filter]
        cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat(timespec="seconds")
        where.append("a.updated_at >= ?")
        params.append(cutoff)

    q = str(search or "").strip()
    if q:
        if q in ("有 RT", "有RT"):
            where.append("a.openai_rt != ''")
        elif q in ("无 RT", "无RT"):
            where.append("COALESCE(a.openai_rt, '') = ''")
        elif q in ("已接码", "有手机", "已绑手机"):
            where.append("COALESCE(a.auth_phone_number, '') != ''")
        elif q in ("未接码", "无手机", "未绑手机"):
            where.append("COALESCE(a.auth_phone_number, '') = ''")
        else:
            where.append(
                "(a.email LIKE ? OR a.status LIKE ? OR a.account_type LIKE ? OR a.group_name LIKE ? OR a.last_activity LIKE ? OR a.auth_phone_number LIKE ? OR a.notes LIKE ?)"
            )
            like = f"%{q}%"
            params.extend([like, like, like, like, like, like, like])

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    sort_map = {
        "email": "a.email",
        "group": "a.group_name",
        "status": "a.status",
        "account_type": "a.account_type",
        "created_at": "a.created_at",
        "updated_at": "a.updated_at",
        "token_exp": "COALESCE(s.token_exp, 0)",
        "openai_created_ts": "COALESCE(s.openai_created_ts, 0)",
        "plan_exp": "COALESCE(s.plan_exp, 0)",
        "link_attempt_count": "a.link_attempt_count",
    }
    order_col = sort_map.get(sort_by, "a.updated_at")
    order_dir = "ASC" if str(sort_dir).lower() == "asc" else "DESC"
    if sort_by == "plan_exp":
        order_expr = f"(CASE WHEN COALESCE(s.plan_exp, 0) > 0 THEN 0 ELSE 1 END) ASC, COALESCE(s.plan_exp, 0) {order_dir}"
    elif sort_by == "openai_created_ts":
        order_expr = f"(CASE WHEN COALESCE(s.openai_created_ts, 0) > 0 THEN 0 ELSE 1 END) ASC, COALESCE(s.openai_created_ts, 0) {order_dir}"
    else:
        order_expr = f"{order_col} {order_dir}"
    return where_sql, params, order_expr, order_dir

