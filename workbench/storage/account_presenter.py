"""Account & session row serialization, rehydration, and API summary DTO projection."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from core.app_models import MailAccount

from .session_compaction import (
    _AccountRecord,
    _CORE_SESSION_KEYS,
    _compute_promo_eligible_flag,
    _json_dumps,
    _json_loads,
    _parse_int,
    compact_session_json,
    compact_storage_state_json,
    extract_plan_expiry,
    extract_team_role,
    jwt_exp_unix,
    parse_iso_to_unix,
    parse_storage_state_cookies,
)


def _apply_clear_fields(target: dict[str, Any], clear_fields: Iterable[str]) -> None:
    clear_set = {str(f or "").strip() for f in (clear_fields or ()) if str(f or "").strip()}
    if not clear_set:
        return
    for field in clear_set:
        if field in ("access_token", "accessToken"):
            target["access_token"] = ""
            target.pop("accessToken", None)
        elif field == "token_exp":
            target["token_exp"] = 0
        elif field == "openai_created_ts":
            target["openai_created_ts"] = 0
        elif field == "plan_exp":
            target["plan_exp"] = 0
        elif field in (
            "plan_expires_at",
            "session_json",
            "storage_state_json",
            "liveness_status",
            "iq_status",
            "iq_difficulty",
        ):
            target[field] = ""
        elif field in ("paylink_url", "url", "checkout_url"):
            target["paylink_url"] = ""
            target.pop("url", None)
            target.pop("checkout_url", None)
        elif field in ("paylink_mode", "payment_link_type"):
            target["paylink_mode"] = ""
            target.pop("payment_link_type", None)
        elif field == "iq_json":
            target["iq_json"] = {}
            target.pop("iq", None)
        elif field == "quota_json":
            target["quota_json"] = {}
            target.pop("quota", None)
        elif field == "promo_json":
            target["promo_json"] = {}
            for k in list(target.keys()):
                if k.startswith(("promo_", "token_check_", "me_", "v4_")) or k in (
                    "promos",
                    "team_workspaces",
                    "has_team_workspace",
                    "team_role",
                    "team_seat_stats",
                ):
                    target.pop(k, None)
        elif field == "trial_json":
            target["trial_json"] = {}
            for k in list(target.keys()):
                if k.startswith("trial_check") or k == "trial_checked_at":
                    target.pop(k, None)
        else:
            target.pop(field, None)
            if isinstance(target.get("promo_json"), dict):
                target["promo_json"].pop(field, None)
            if isinstance(target.get("trial_json"), dict):
                target["trial_json"].pop(field, None)


def _split_session_payload(payload: dict[str, Any], *, paylink_url_fallback: str = "") -> dict[str, Any]:
    """Normalize a legacy/runtime session dict into structured SQL columns + compacted payloads."""
    access_token = str(payload.get("access_token") or payload.get("accessToken") or "").strip()
    jwt_exp = jwt_exp_unix(access_token)
    token_exp = jwt_exp if jwt_exp > 0 else _parse_int(payload.get("token_exp"))
    openai_created_ts = _parse_int(payload.get("openai_created_ts") or payload.get("me_check_created"))

    raw_session_json = payload.get("session_json") or ""
    session_json = compact_session_json(raw_session_json) if raw_session_json else ""

    raw_storage_state = payload.get("storage_state_json") or ""
    storage_state_json = compact_storage_state_json(raw_storage_state) if raw_storage_state else ""

    raw_liveness = payload.get("liveness_status")
    if not raw_liveness and isinstance(payload.get("adapters.account_liveness"), dict):
        raw_liveness = payload["account_liveness"].get("status")
    liveness_status = str(raw_liveness or "").strip()

    iq_obj: dict[str, Any] = dict(_json_loads(payload.get("iq_json"), {}))
    if isinstance(payload.get("iq"), dict):
        iq_obj.update(payload["iq"])
    iq_status = str(payload.get("iq_status") or iq_obj.get("iq_level") or "").strip().lower()
    iq_difficulty = str(payload.get("iq_difficulty") or iq_obj.get("difficulty") or "").strip().lower()

    quota_obj: dict[str, Any] = dict(_json_loads(payload.get("quota_json"), {}))
    if isinstance(payload.get("quota"), dict):
        quota_obj.update(payload["quota"])

    structured_keys: set[str] = {"iq", "quota"}
    promo_obj: dict[str, Any] = dict(_json_loads(payload.get("promo_json"), {}))
    for k, v in payload.items():
        if k == "promo_json":
            continue
        if k.startswith(("promo_", "token_check_", "me_", "v4_")) or k in (
            "promos",
            "team_workspaces",
            "has_team_workspace",
            "team_role",
            "team_seat_stats",
        ):
            promo_obj[k] = v
            structured_keys.add(k)

    team_role = extract_team_role(promo_obj, session_json=session_json, access_token=access_token)
    if team_role:
        promo_obj["team_role"] = team_role

    plan_exp, plan_expires_at = extract_plan_expiry(
        {
            **promo_obj,
            "plan_exp": payload.get("plan_exp"),
            "plan_expires_at": payload.get("plan_expires_at"),
        }
    )

    trial_obj: dict[str, Any] = dict(_json_loads(payload.get("trial_json"), {}))
    for k, v in payload.items():
        if k == "trial_json":
            continue
        if k.startswith("trial_check") or k == "trial_checked_at":
            trial_obj[k] = v
            structured_keys.add(k)

    paylink_url = str(
        payload.get("paylink_url")
        or payload.get("url")
        or payload.get("checkout_url")
        or paylink_url_fallback
        or ""
    ).strip()
    paylink_mode = str(payload.get("paylink_mode") or payload.get("payment_link_type") or "").strip()

    has_session = 1 if (access_token or storage_state_json.strip()) else 0
    promo_eligible = _compute_promo_eligible_flag(promo_obj, trial_obj)

    extra: dict[str, Any] = {}
    for k, v in payload.items():
        if k in _CORE_SESSION_KEYS or k in structured_keys:
            continue
        extra[k] = v

    return {
        "access_token": access_token,
        "token_exp": token_exp,
        "openai_created_ts": openai_created_ts,
        "plan_exp": plan_exp,
        "plan_expires_at": plan_expires_at,
        "session_json": session_json,
        "storage_state_json": storage_state_json,
        "liveness_status": liveness_status,
        "iq_status": iq_status,
        "iq_difficulty": iq_difficulty,
        "iq_json": _json_dumps(iq_obj),
        "quota_json": _json_dumps(quota_obj),
        "promo_json": _json_dumps(promo_obj),
        "trial_json": _json_dumps(trial_obj),
        "paylink_url": paylink_url,
        "paylink_mode": paylink_mode,
        "promo_eligible": promo_eligible,
        "has_session": has_session,
        "team_role": team_role,
        "extra_json": _json_dumps(extra),
    }


def session_cols_to_row(email: str, cols: dict[str, Any], ts: str) -> tuple[Any, ...]:
    """Pack structured session columns into the parameter tuple for account_sessions upsert."""
    return (
        email,
        cols["access_token"],
        cols["token_exp"],
        cols["openai_created_ts"],
        cols["plan_exp"],
        cols["plan_expires_at"],
        cols["session_json"],
        cols["storage_state_json"],
        cols["liveness_status"],
        cols["iq_status"],
        cols["iq_difficulty"],
        cols["iq_json"],
        cols["quota_json"],
        cols["promo_json"],
        cols["trial_json"],
        cols["paylink_url"],
        cols["paylink_mode"],
        cols["promo_eligible"],
        cols["has_session"],
        cols["team_role"],
        cols["extra_json"],
        ts,
    )


def _rehydrate_session_row(row: Any) -> dict[str, Any]:
    """Reconstruct a legacy-compatible session dict from an account_sessions row."""
    extra = _json_loads(row["extra_json"], {})
    out: dict[str, Any] = dict(extra)
    out["access_token"] = str(row["access_token"] or "")
    out["token_exp"] = int(row["token_exp"] or 0)
    keys = row.keys()
    if "openai_created_ts" in keys and row["openai_created_ts"]:
        out["openai_created_ts"] = int(row["openai_created_ts"] or 0)
    if "plan_exp" in keys and row["plan_exp"]:
        out["plan_exp"] = int(row["plan_exp"] or 0)
    if "plan_expires_at" in keys and row["plan_expires_at"]:
        out["plan_expires_at"] = str(row["plan_expires_at"] or "")
    out["session_json"] = str(row["session_json"] or "")
    out["storage_state_json"] = str(row["storage_state_json"] or "")
    if row["liveness_status"]:
        out["liveness_status"] = str(row["liveness_status"])
    if "iq_status" in keys and row["iq_status"]:
        out["iq_status"] = str(row["iq_status"])
    if "iq_difficulty" in keys and row["iq_difficulty"]:
        out["iq_difficulty"] = str(row["iq_difficulty"])
    if "iq_json" in keys:
        iq_obj = _json_loads(row["iq_json"], {})
        if iq_obj:
            out["iq_json"] = iq_obj
    if "quota_json" in keys:
        quota_obj = _json_loads(row["quota_json"], {})
        if quota_obj:
            out["quota_json"] = quota_obj
    if row["paylink_url"]:
        out["paylink_url"] = str(row["paylink_url"])
        out.setdefault("checkout_url", str(row["paylink_url"]))
    if row["paylink_mode"]:
        out["paylink_mode"] = str(row["paylink_mode"])
        out.setdefault("payment_link_type", str(row["paylink_mode"]))
    if "team_role" in keys and row["team_role"]:
        out["team_role"] = str(row["team_role"] or "")
    promo_obj = _json_loads(row["promo_json"], {})
    if promo_obj:
        out["promo_json"] = promo_obj
        for k, v in promo_obj.items():
            out[k] = v
    trial_obj = _json_loads(row["trial_json"], {})
    if trial_obj:
        out["trial_json"] = trial_obj
        for k, v in trial_obj.items():
            out[k] = v
    out["updated_at"] = str(row["updated_at"] or "")
    return out


def normalize_account_upsert_row(
    item: MailAccount | dict[str, Any],
    counts: dict[str, int],
    ts: str,
) -> tuple[Any, ...] | None:
    """Convert a MailAccount or dict into a parameter tuple for accounts bulk upsert."""
    if isinstance(item, MailAccount):
        d: dict[str, Any] = {
            "email": item.email,
            "account_type": item.account_type,
            "group": item.group,
            "status": item.status,
            "last_activity": item.last_activity,
            "raw": item.raw,
            "password": item.password,
            "client_id": item.client_id,
            "refresh_token": item.refresh_token,
            "mail_api_url": item.mail_api_url,
            "openai_password": item.openai_password,
            "openai_mfa_enabled": item.openai_mfa_enabled,
            "openai_mfa_method": item.openai_mfa_method,
            "openai_totp_secret": item.openai_totp_secret,
            "openai_rt": item.openai_rt,
            "auth_phone_number": item.auth_phone_number,
            "auth_phone_sms_url": item.auth_phone_sms_url,
            "notes": getattr(item, "notes", "") or "",
            "created_at": item.created_at,
            "updated_at": item.updated_at,
        }
    else:
        d = dict(item or {})
    email = str(d.get("email") or "").strip()
    if not email:
        return None
    attempts = counts.get(email.lower(), int(d.get("link_attempt_count") or 0))
    return (
        email,
        str(d.get("account_type") or "free"),
        str(d.get("group") or d.get("group_name") or "未分组"),
        str(d.get("status") or ""),
        str(d.get("last_activity") or ""),
        str(d.get("raw") or ""),
        str(d.get("password") or d.get("mail_password") or ""),
        str(d.get("client_id") or ""),
        str(d.get("refresh_token") or ""),
        str(d.get("mail_api_url") or ""),
        str(d.get("openai_password") or ""),
        1 if d.get("openai_mfa_enabled") else 0,
        str(d.get("openai_mfa_method") or ""),
        str(d.get("openai_totp_secret") or ""),
        str(d.get("openai_rt") or ""),
        str(d.get("auth_phone_number") or ""),
        str(d.get("auth_phone_sms_url") or ""),
        str(d.get("notes") or ""),
        attempts,
        str(d.get("created_at") or ts),
        str(d.get("updated_at") or ts),
    )


def row_to_mail_account(row: Any) -> MailAccount:
    return MailAccount(
        email=str(row["email"] or ""),
        password=str(row["mail_password"] or ""),
        client_id=str(row["client_id"] or ""),
        refresh_token=str(row["refresh_token"] or ""),
        raw=str(row["raw"] or ""),
        account_type=str(row["account_type"] or "free"),
        status=str(row["status"] or ""),
        openai_rt=str(row["openai_rt"] or ""),
        auth_phone_number=str(row["auth_phone_number"] or ""),
        auth_phone_sms_url=str(row["auth_phone_sms_url"] or ""),
        group=str(row["group_name"] or "未分组"),
        mail_api_url=str(row["mail_api_url"] or ""),
        openai_password=str(row["openai_password"] or ""),
        openai_mfa_enabled=bool(row["openai_mfa_enabled"]),
        openai_mfa_method=str(row["openai_mfa_method"] or ""),
        openai_totp_secret=str(row["openai_totp_secret"] or ""),
        created_at=str(row["created_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
        last_activity=str(row["last_activity"] or ""),
        notes=str(row["notes"] or "") if "notes" in row.keys() else "",
    )


def _row_to_account_record(row: Any) -> _AccountRecord:
    keys = row.keys()
    return _AccountRecord(
        email=str(row["email"] or ""),
        account_type=str(row["account_type"] or "free"),
        group=str(row["group_name"] or "未分组"),
        group_name=str(row["group_name"] or "未分组"),
        status=str(row["status"] or ""),
        last_activity=str(row["last_activity"] or ""),
        raw=str(row["raw"] or ""),
        password=str(row["mail_password"] or ""),
        mail_password=str(row["mail_password"] or ""),
        client_id=str(row["client_id"] or ""),
        refresh_token=str(row["refresh_token"] or ""),
        mail_api_url=str(row["mail_api_url"] or ""),
        openai_password=str(row["openai_password"] or ""),
        openai_mfa_enabled=bool(row["openai_mfa_enabled"]),
        openai_mfa_method=str(row["openai_mfa_method"] or ""),
        openai_totp_secret=str(row["openai_totp_secret"] or ""),
        openai_rt=str(row["openai_rt"] or ""),
        auth_phone_number=str(row["auth_phone_number"] or ""),
        auth_phone_sms_url=str(row["auth_phone_sms_url"] or ""),
        notes=str(row["notes"] or "") if "notes" in keys else "",
        link_attempt_count=int(row["link_attempt_count"] or 0) if "link_attempt_count" in keys else 0,
        created_at=str(row["created_at"] or ""),
        updated_at=str(row["updated_at"] or ""),
    )


def _account_row_to_api_summary(row: Any) -> dict[str, Any]:
    now_ts = int(time.time())
    keys = row.keys()
    token_exp = int(row["token_exp"] or 0)
    has_at = bool(str(row["access_token"] or "").strip())
    if "has_storage_state" in keys:
        has_storage = bool(row["has_storage_state"])
    else:
        has_storage = bool(str(row["storage_state_json"] or "").strip())
    if "has_session" in keys and row["has_session"] is not None:
        has_sess = bool(row["has_session"]) or has_at or has_storage
    else:
        has_sess = has_at or has_storage
    token_valid = has_at and (token_exp == 0 or token_exp > now_ts + 60)
    promo = _json_loads(row["promo_json"], {})
    trial = _json_loads(row["trial_json"], {})
    iq_obj = _json_loads(row["iq_json"], {}) if "iq_json" in keys else {}
    quota_obj = _json_loads(row["quota_json"], {}) if "quota_json" in keys else {}
    iq_status = str((row["iq_status"] if "iq_status" in keys else "") or iq_obj.get("iq_level") or "").strip()
    iq_difficulty = str((row["iq_difficulty"] if "iq_difficulty" in keys else "") or iq_obj.get("difficulty") or "").strip()
    plan_exp = _parse_int(row["plan_exp"]) if "plan_exp" in keys else 0
    openai_created_ts = _parse_int(row["openai_created_ts"]) if "openai_created_ts" in keys else 0
    if openai_created_ts <= 0 and promo:
        openai_created_ts = _parse_int(promo.get("me_check_created"))
    openai_created_at = (
        datetime.fromtimestamp(openai_created_ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if openai_created_ts > 0
        else ""
    )
    openai_age_days = max(0, int((now_ts - openai_created_ts) // 86400)) if openai_created_ts > 0 else None
    plan_expires_at = str(row["plan_expires_at"] or "") if "plan_expires_at" in keys else ""
    if promo:
        cand_exp, cand_iso = extract_plan_expiry(
            promo,
            account_type=str(row["account_type"] or ""),
            now_ts=now_ts,
        )
        if cand_exp > 0:
            plan_exp, plan_expires_at = cand_exp, cand_iso
    plan_days_left: int | None = None
    if plan_exp > 0:
        diff_sec = plan_exp - now_ts
        plan_days_left = int(diff_sec // 86400)

    plan_will_renew: bool | None = None
    plan_is_delinquent = False
    seat_st_obj = promo.get("team_seat_stats") if isinstance(promo.get("team_seat_stats"), dict) else {}
    if isinstance(seat_st_obj.get("will_renew"), bool):
        plan_will_renew = seat_st_obj["will_renew"]
    if seat_st_obj.get("is_delinquent") is True:
        plan_is_delinquent = True
    for ws_cand in (promo.get("team_workspaces") or []) + (promo.get("v4_workspaces") or []):
        if not isinstance(ws_cand, dict):
            continue
        if plan_will_renew is None and isinstance(ws_cand.get("will_renew"), bool):
            plan_will_renew = ws_cand["will_renew"]
        if ws_cand.get("is_delinquent") is True:
            plan_is_delinquent = True

    promo_status = str(promo.get("promo_status") or promo.get("promo_check_status") or promo.get("token_check_promo_status") or "")
    team_status = str(promo.get("promo_team_status") or "")
    plus_status = str(promo.get("promo_plus_status") or "")
    v4_campaigns = list(promo.get("v4_campaigns") or promo.get("promo_v4_campaigns") or [])
    eligible_coupons = list(promo.get("promo_eligible_coupons") or [])
    if not eligible_coupons:
        if team_status == "eligible":
            eligible_coupons.append("team-1-month-free")
        if plus_status == "eligible":
            eligible_coupons.append("plus-1-month-free")
        for cid in v4_campaigns:
            if cid not in eligible_coupons:
                eligible_coupons.append(cid)

    promos_raw = promo.get("promos") if isinstance(promo.get("promos"), dict) else {}
    if not promos_raw and isinstance(promo.get("promo_checks"), dict):
        promos_raw = promo["promo_checks"]
    promo_details: dict[str, dict[str, Any]] = {}
    inferred_redeemed: list[str] = []
    inferred_offline: list[str] = []
    latest_checked_at = str(promo.get("promo_checked_at") or promo.get("promo_check_checked_at") or "").strip()
    for cid, item in promos_raw.items():
        if not isinstance(item, dict):
            continue
        cid_s = str(cid or item.get("campaign_id") or "").strip()
        if not cid_s:
            continue
        st_s = str(item.get("status") or "").strip()
        state_s = str(item.get("state") or "").strip()
        redeemed_user = bool(item.get("redeemed_by_user"))
        redeemed_ws = bool(item.get("redeemed_by_workspace"))
        redeemed_any = bool(item.get("redeemed")) or redeemed_user or redeemed_ws or state_s.lower() in ("redeemed", "already_redeemed")
        redeemed_at = str(item.get("redeemed_at") or "").strip()
        if not redeemed_at and redeemed_any:
            raw_body = str(item.get("response_body") or "")
            if '"redeemed_at":"' in raw_body:
                try:
                    redeemed_at = raw_body.split('"redeemed_at":"', 1)[1].split('"', 1)[0]
                except Exception:
                    redeemed_at = ""
        item_checked_at = str(item.get("checked_at") or "").strip()
        if item_checked_at and (not latest_checked_at or item_checked_at > latest_checked_at):
            latest_checked_at = item_checked_at
        if redeemed_any and cid_s not in inferred_redeemed:
            inferred_redeemed.append(cid_s)
        if st_s == "offline" and cid_s not in inferred_offline:
            inferred_offline.append(cid_s)
        promo_details[cid_s] = {
            "campaign_id": cid_s,
            "status": st_s,
            "eligible": item.get("eligible"),
            "state": state_s,
            "detail": str(item.get("detail") or "").strip(),
            "reason": str(item.get("reason") or "").strip(),
            "error": str(item.get("error") or "").strip(),
            "redeemed": redeemed_any,
            "redeemed_by_user": redeemed_user,
            "redeemed_by_workspace": redeemed_ws,
            "redeemed_at": redeemed_at,
            "checked_at": item_checked_at,
        }

    redeemed_coupons = list(promo.get("promo_redeemed_coupons") or []) or inferred_redeemed
    offline_coupons = list(promo.get("promo_offline_coupons") or []) or inferred_offline
    promo_country = str(promo.get("promo_country") or promo.get("me_check_country") or "").strip().upper()
    promo_v4_campaign_details = list(promo.get("promo_v4_campaign_details") or [])
    promo_applied_discounts = list(promo.get("promo_applied_discounts") or [])
    promo_entitlement_trial = (
        promo.get("promo_entitlement_trial") if isinstance(promo.get("promo_entitlement_trial"), dict) else None
    )

    promo_eligible = promo.get("promo_eligible")
    if promo_eligible is None:
        if eligible_coupons:
            promo_eligible = True
        elif promo_status in ("not_eligible", "offline") or (
            team_status in ("not_eligible", "offline") and plus_status in ("not_eligible", "offline")
        ):
            promo_eligible = False
        elif promo_status == "eligible":
            promo_eligible = True

    promo_summary_state = str(promo.get("promo_summary_state") or "").strip().lower()
    if eligible_coupons or promo_eligible is True:
        promo_summary_state = "eligible"
    elif not promo_summary_state:
        if redeemed_coupons:
            promo_summary_state = "redeemed"
        elif offline_coupons and team_status in ("offline", "", "skipped") and plus_status in ("offline", "", "skipped"):
            promo_summary_state = "offline"
        elif promo_eligible is False or promo_status in ("not_eligible", "offline"):
            promo_summary_state = "offline" if promo_status == "offline" else "not_eligible"
        elif promo_status:
            promo_summary_state = promo_status

    return {
        "email": str(row["email"] or ""),
        "account_type": str(row["account_type"] or "free"),
        "group": str(row["group_name"] or "未分组"),
        "status": str(row["status"] or ""),
        "last_activity": str(row["last_activity"] or ""),
        "has_openai_password": bool(str(row["openai_password"] or "").strip()),
        "openai_mfa_enabled": bool(row["openai_mfa_enabled"]),
        "openai_mfa_method": str(row["openai_mfa_method"] or ""),
        "has_totp_secret": bool(str(row["openai_totp_secret"] or "").strip()),
        "has_rt": bool(str(row["openai_rt"] or "").strip()),
        "has_mail_api": bool(str(row["mail_api_url"] or "").strip()),
        "has_mail_oauth": bool(str(row["refresh_token"] or "").strip() and str(row["client_id"] or "").strip()),
        "auth_phone_number": str(row["auth_phone_number"] or ""),
        "notes": str(row["notes"] or "") if "notes" in keys else "",
        "link_attempt_count": int(row["link_attempt_count"] or 0),
        "has_session": has_sess,
        "has_access_token": has_at,
        "token_exp": token_exp,
        "token_valid": token_valid,
        "openai_created_ts": openai_created_ts,
        "openai_created_at": openai_created_at,
        "openai_age_days": openai_age_days,
        "plan_exp": plan_exp,
        "plan_expires_at": plan_expires_at,
        "plan_days_left": plan_days_left,
        "plan_will_renew": plan_will_renew,
        "plan_is_delinquent": plan_is_delinquent,
        "liveness_status": str(row["liveness_status"] or ""),
        "iq_status": iq_status,
        "iq_difficulty": iq_difficulty,
        "iq_label": str(iq_obj.get("iq_label") or ""),
        "iq_score": int(iq_obj.get("iq_score") or 0) if iq_status else None,
        "iq_persona": str(iq_obj.get("persona") or ""),
        "iq_reason": str(iq_obj.get("reason") or ""),
        "iq_models_count": int(iq_obj.get("models_count") or 0),
        "iq_checked_at": str(iq_obj.get("checked_at") or ""),
        "iq_mode": str(iq_obj.get("probe_mode") or ("sentinel_pow" if iq_status else "")),
        "iq_model": str(iq_obj.get("echo_model") or iq_obj.get("requested_model") or ""),
        "iq_sweep_text": str(iq_obj.get("sweep_text") or ""),
        "iq_audio_status": str(iq_obj.get("audio_status") or ""),
        "iq_audio_delta": iq_obj.get("audio_delta_tokens"),
        "quota": quota_obj if quota_obj else None,
        "promo_status": promo_status,
        "promo_summary_state": promo_summary_state,
        "promo_eligible": promo_eligible,
        "promo_checked_at": latest_checked_at,
        "promo_country": promo_country,
        "promo_team_status": team_status,
        "promo_plus_status": plus_status,
        "eligible_coupons": eligible_coupons,
        "promo_redeemed_coupons": redeemed_coupons,
        "promo_offline_coupons": offline_coupons,
        "promo_details": promo_details,
        "v4_campaigns": v4_campaigns,
        "v4_campaign_details": promo_v4_campaign_details,
        "promo_applied_discounts": promo_applied_discounts,
        "promo_entitlement_trial": promo_entitlement_trial,
        "v4_plan_types": list(promo.get("v4_plan_types") or []),
        "v4_workspaces": list(promo.get("v4_workspaces") or []),
        "has_team_workspace": bool(promo.get("has_team_workspace")) or str(row["account_type"] or "").lower() == "team",
        "team_workspaces": list(promo.get("team_workspaces") or []),
        "team_role": (
            str(row["team_role"] or "").strip().lower()
            if ("team_role" in keys and str(row["team_role"] or "").strip())
            else extract_team_role(promo, access_token=str(row["access_token"] or ""))
        ),
        "team_seat_stats": (
            promo.get("team_seat_stats") if isinstance(promo.get("team_seat_stats"), dict) else None
        ),
        "trial_status": str(trial.get("trial_check_status") or ""),
        "trial_eligible": bool(trial.get("trial_check_eligible")) if "trial_check_eligible" in trial else None,
        "paylink_url": str(row["paylink_url"] or ""),
        "paylink_mode": str(row["paylink_mode"] or ""),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }

