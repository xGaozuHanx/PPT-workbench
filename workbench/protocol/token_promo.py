"""Pure-HTTP account liveness, /me, promo coupon, and v4 campaign checks."""
from __future__ import annotations

import threading
from typing import Any, Callable

from adapters.account_liveness import check_account_liveness
from core.app_models import MailAccount
from engines.protocol_login_core import login_account_via_protocol
from adapters.token_checker import (
    DEFAULT_PROMO_COUPONS,
    PRESET_PROMO_COUPONS,
    build_token_check_session,
    check_me_token,
    check_promo_token,
    check_v4_campaigns,
    checked_at,
    fetch_team_workspace_seat_stats,
    parse_coupon_list,
    token_is_expired,
)

from .rt_auth import RtRefreshError, refresh_access_token_via_rt


def check_liveness_for_account(
    account: MailAccount,
    session_payload: dict[str, Any],
    proxy_url: str = "",
    *,
    auto_relogin: bool = False,
    detect_plan: bool = True,
    use_rt_refresh: bool = False,
    on_rt_rotated: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Check whether an account's session is alive, expired, or deactivated over pure HTTP."""
    say = log or (lambda _m: None)
    access_token = str((session_payload or {}).get("access_token") or "").strip()
    storage_state = str((session_payload or {}).get("storage_state_json") or "")
    refreshed_session: dict[str, Any] = {}
    rotated_rt = ""
    rt_refresh_attempted = False

    def _try_rt_refresh(reason: str) -> bool:
        nonlocal access_token, rotated_rt, rt_refresh_attempted
        if rt_refresh_attempted or not use_rt_refresh:
            return False
        cur_rt = str(getattr(account, "openai_rt", "") or "").strip()
        if not cur_rt.startswith(("rt_", "rt.")):
            return False
        rt_refresh_attempted = True
        say(f"[测活] {reason}，优先使用已保存的 RT 刷新 Access Token…")
        try:
            rt_res = refresh_access_token_via_rt(
                cur_rt,
                email=str(getattr(account, "email", "") or ""),
                proxy_url=proxy_url,
                stop_event=stop_event,
                log=say,
            )
        except RtRefreshError as exc:
            say(f"[测活] RT 刷新未通过（{exc}），继续走原有会话链路…")
            return False
        except Exception as exc:
            say(f"[测活] RT 刷新异常（{exc}），继续走原有会话链路…")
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
                    say(f"[测活] 警告：新 RT 实时落库回调失败（{save_exc}），将在返回结果中继续保留新 RT")
        if new_at:
            access_token = new_at
            refreshed_session["access_token"] = new_at
            refreshed_session["token_exp"] = int(rt_res.get("token_exp") or 0)
            if new_rt:
                refreshed_session["openai_rt"] = new_rt
            return True
        return False

    def _close_sess(s: Any) -> None:
        close = getattr(s, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    pre_refreshed_by_rt = False
    if use_rt_refresh and (not access_token or token_is_expired(access_token)):
        pre_refreshed_by_rt = _try_rt_refresh("Access Token 缺失或已过期")

    shared_sess = None

    def _ensure_session() -> Any:
        nonlocal shared_sess
        if shared_sess is None and access_token:
            shared_sess = build_token_check_session(access_token, proxy_url, storage_state)
        return shared_sess

    def _reset_session() -> None:
        nonlocal shared_sess
        if shared_sess is not None:
            _close_sess(shared_sess)
            shared_sess = None

    v4: dict[str, Any] = {}
    team_seat_stats: dict[str, Any] | None = None
    phone_number = ""
    openai_created_ts = 0
    try:
        res = check_account_liveness(
            access_token,
            "" if pre_refreshed_by_rt else storage_state,
            proxy_url=proxy_url,
            session=_ensure_session(),
            stop_event=stop_event,
            raise_on_transport_error=True,
        )
        if res.get("session_refreshed") and res.get("access_token"):
            access_token = str(res["access_token"]).strip()
            refreshed_session["access_token"] = access_token
            if res.get("session_json"):
                refreshed_session["session_json"] = str(res["session_json"])
            _reset_session()

        needs_reauth = (
            res.get("status") in ("expired", "session_expired", "missing_session", "expired_or_invalid")
            or res.get("reason") == "missing_credentials"
        )
        if needs_reauth and _try_rt_refresh(f"Session 失效（{res.get('status')}）"):
            _reset_session()
            res = check_account_liveness(
                access_token,
                "",
                proxy_url=proxy_url,
                session=_ensure_session(),
                stop_event=stop_event,
                raise_on_transport_error=True,
            )
            needs_reauth = (
                res.get("status") in ("expired", "session_expired", "missing_session", "expired_or_invalid")
                or res.get("reason") == "missing_credentials"
            )

        if auto_relogin and needs_reauth:
            say(f"[测活] Session 失效（{res.get('status')}），触发纯 HTTP 协议重登…")
            relogin_sess = login_account_via_protocol(
                account,
                proxy_url,
                log=say,
                stop_event=stop_event,
                existing_storage_state_json=storage_state,
                allow_cookie_refresh=True,
            )
            refreshed_session.update(relogin_sess)
            new_at = str(relogin_sess.get("access_token") or "").strip()
            new_ss = str(relogin_sess.get("storage_state_json") or storage_state)
            if new_at:
                access_token = new_at
                storage_state = new_ss
                _reset_session()
                res = check_account_liveness(
                    new_at,
                    new_ss,
                    proxy_url=proxy_url,
                    session=_ensure_session(),
                    stop_event=stop_event,
                    raise_on_transport_error=True,
                )

        status_str = str(res.get("status") or "unknown")
        if detect_plan and access_token and status_str in ("alive", "available"):
            sess = _ensure_session()
            v4 = check_v4_campaigns(
                access_token,
                proxy_url,
                storage_state,
                session=sess,
                raise_on_transport_error=True,
            )
            me_info = check_me_token(
                access_token,
                proxy_url,
                storage_state,
                session=sess,
                raise_on_transport_error=True,
            )
            if me_info.get("status") == "available":
                phone_number = str(me_info.get("phone_number") or "").strip()
                try:
                    openai_created_ts = max(0, int(me_info.get("created") or 0))
                except (TypeError, ValueError):
                    openai_created_ts = 0
            if (
                str(v4.get("team_role") or "") in ("primary_owner", "co_owner", "owner", "admin")
                and isinstance(v4.get("team_workspaces"), list)
                and v4["team_workspaces"]
            ):
                ws0 = next(
                    (w for w in v4["team_workspaces"] if isinstance(w, dict) and w.get("account_id")),
                    None,
                )
                if ws0:
                    try:
                        seat_res = fetch_team_workspace_seat_stats(
                            access_token,
                            str(ws0.get("account_id") or ""),
                            proxy_url,
                            storage_state,
                            workspace_name=str(ws0.get("name") or ""),
                            session=sess,
                            raise_on_transport_error=False,
                        )
                        if seat_res.get("status") == "ok":
                            team_seat_stats = seat_res
                            auth_exp = str(seat_res.get("active_until") or seat_res.get("expires_at") or "").strip()
                            if auth_exp:
                                target_ws_id = str(ws0.get("account_id") or "")
                                for ws_collection in (v4.get("team_workspaces") or [], v4.get("workspaces") or []):
                                    for w_obj in ws_collection:
                                        if isinstance(w_obj, dict) and str(w_obj.get("account_id") or "") == target_ws_id:
                                            w_obj["active_until"] = auth_exp
                                            w_obj["expires_at"] = auth_exp
                                            if isinstance(seat_res.get("will_renew"), bool):
                                                w_obj["will_renew"] = seat_res["will_renew"]
                                            if seat_res.get("is_delinquent") is True:
                                                w_obj["is_delinquent"] = True
                    except Exception:
                        pass
    finally:
        _reset_session()

    return {
        "liveness": res,
        "status": status_str,
        "refreshed_session": refreshed_session,
        "rotated_rt": rotated_rt,
        "v4": v4,
        "v4_plan_types": list(v4.get("plan_types") or []),
        "v4_workspaces": list(v4.get("workspaces") or []),
        "team_workspaces": list(v4.get("team_workspaces") or []),
        "has_team_workspace": bool(v4.get("has_team_workspace")),
        "team_role": str(v4.get("team_role") or ""),
        "team_seat_stats": team_seat_stats,
        "detected_account_type": str(v4.get("detected_account_type") or ""),
        "phone_number": phone_number,
        "openai_created_ts": openai_created_ts,
    }


DEFAULT_CHECK_COUPONS: tuple[str, ...] = DEFAULT_PROMO_COUPONS
PRESET_CHECK_COUPONS: tuple[str, ...] = PRESET_PROMO_COUPONS


def _summarize_promo_state(
    me_status: str,
    promos: dict[str, dict[str, Any]],
    eligible_coupons: list[str],
    redeemed_coupons: list[str],
    offline_coupons: list[str],
) -> tuple[str, bool | None, str]:
    """Return (overall_status, overall_eligible, summary_state)."""
    if me_status != "available":
        return "skipped", None, "skipped"
    if eligible_coupons:
        return "eligible", True, "eligible"
    statuses = [str(item.get("status") or "") for item in promos.values() if isinstance(item, dict)]
    if redeemed_coupons:
        return "not_eligible", False, "redeemed"
    if offline_coupons and all(s in ("offline", "skipped", "") for s in statuses):
        return "offline", False, "offline"
    if any(s in ("not_eligible", "offline") for s in statuses):
        return "not_eligible", False, ("offline" if offline_coupons and "not_eligible" not in statuses else "not_eligible")
    if statuses and all(s == "skipped" for s in statuses):
        return "skipped", None, "skipped"
    if any(s in ("http_error", "unknown") for s in statuses):
        return statuses[0], None, "error"
    return (statuses[0] if statuses else "unknown"), None, "unknown"


def check_promo_for_account(
    account: MailAccount,
    session_payload: dict[str, Any],
    *,
    coupons: tuple[str, ...] | list[str] | str = DEFAULT_CHECK_COUPONS,
    include_v4: bool = True,
    proxy_url: str = "",
    auto_relogin: bool = True,
    use_rt_refresh: bool = False,
    on_rt_rotated: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Check /backend-api/me, v4 campaigns/workspaces, and promo coupons purely over HTTP."""
    say = log or (lambda _m: None)
    access_token = str((session_payload or {}).get("access_token") or "").strip()
    storage_state = str((session_payload or {}).get("storage_state_json") or "")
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
        say(f"[优惠检测] {reason}，优先使用已保存的 RT 刷新 Access Token…")
        try:
            rt_res = refresh_access_token_via_rt(
                cur_rt,
                email=str(getattr(account, "email", "") or ""),
                proxy_url=proxy_url,
                stop_event=stop_event,
                log=say,
            )
        except RtRefreshError as exc:
            say(f"[优惠检测] RT 刷新未通过（{exc}），回退 Cookie/协议重登…")
            return False
        except Exception as exc:
            say(f"[优惠检测] RT 刷新异常（{exc}），回退 Cookie/协议重登…")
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
                    say(f"[优惠检测] 警告：新 RT 实时落库回调失败（{save_exc}），将在返回结果中继续保留新 RT")
        if new_at:
            access_token = new_at
            refreshed_session["access_token"] = new_at
            refreshed_session["token_exp"] = int(rt_res.get("token_exp") or 0)
            if new_rt:
                refreshed_session["openai_rt"] = new_rt
            return True
        return False

    if not access_token or token_is_expired(access_token):
        if not _try_rt_refresh("Access Token 缺失或已过期") and auto_relogin:
            say("[优惠检测] Access Token 缺失或已过期，正在纯 HTTP 协议重登…")
            relogin_sess = login_account_via_protocol(
                account,
                proxy_url,
                log=say,
                stop_event=stop_event,
                existing_storage_state_json=storage_state,
                allow_cookie_refresh=True,
            )
            refreshed_session.update(relogin_sess)
            access_token = str(relogin_sess.get("access_token") or access_token).strip()
            storage_state = str(relogin_sess.get("storage_state_json") or storage_state)
            full_relogin_done = True

    coupon_list = tuple(parse_coupon_list(coupons, fallback=DEFAULT_CHECK_COUPONS))
    now_ts_str = checked_at()

    if not access_token:
        return {
            "me": check_me_token(""),
            "promos": {},
            "v4": {"status": "not_run", "campaigns": [], "campaign_details": [], "plan_types": []},
            "promo_status": "skipped",
            "promo_summary_state": "skipped",
            "promo_eligible": None,
            "promo_checked_at": now_ts_str,
            "promo_country": "",
            "checked_coupons": list(coupon_list),
            "eligible_coupons": [],
            "redeemed_coupons": [],
            "offline_coupons": [],
            "team_status": "",
            "plus_status": "",
            "v4_campaigns": [],
            "v4_campaign_details": [],
            "entitlement_trial": None,
            "applied_discounts": [],
            "v4_plan_types": [],
            "v4_workspaces": [],
            "team_workspaces": [],
            "has_team_workspace": False,
            "team_role": "",
            "team_seat_stats": None,
            "detected_account_type": "",
            "phone_number": "",
            "rotated_rt": rotated_rt,
            "refreshed_session": refreshed_session,
        }

    sess = build_token_check_session(access_token, proxy_url, storage_state)
    team_seat_stats: dict[str, Any] | None = None
    try:
        me = check_me_token(
            access_token,
            proxy_url,
            storage_state,
            session=sess,
            raise_on_transport_error=True,
        )
        if me.get("status") == "expired_or_invalid" and _try_rt_refresh("/me 返回 401"):
            close = getattr(sess, "close", None)
            if callable(close):
                close()
            sess = build_token_check_session(access_token, proxy_url, storage_state)
            me = check_me_token(
                access_token,
                proxy_url,
                storage_state,
                session=sess,
                raise_on_transport_error=True,
            )

        if me.get("status") == "expired_or_invalid" and auto_relogin and not full_relogin_done:
            say("[优惠检测] /me 返回 401，自动执行纯 HTTP 协议重登…")
            relogin_sess = login_account_via_protocol(
                account,
                proxy_url,
                log=say,
                stop_event=stop_event,
                existing_storage_state_json="",
                allow_cookie_refresh=False,
            )
            refreshed_session.update(relogin_sess)
            new_at = str(relogin_sess.get("access_token") or "").strip()
            if new_at:
                access_token = new_at
                storage_state = str(relogin_sess.get("storage_state_json") or storage_state)
                close = getattr(sess, "close", None)
                if callable(close):
                    close()
                sess = build_token_check_session(access_token, proxy_url, storage_state)
                me = check_me_token(
                    access_token,
                    proxy_url,
                    storage_state,
                    session=sess,
                    raise_on_transport_error=True,
                )

        promos: dict[str, dict[str, Any]] = {}
        if me.get("status") == "available":
            # Query v4 FIRST so real personal plan_type, active Team workspaces, and server-granted
            # campaigns inform coupon skip logic and capture full campaign metadata.
            v4 = (
                check_v4_campaigns(
                    access_token,
                    proxy_url,
                    storage_state,
                    session=sess,
                    raise_on_transport_error=True,
                )
                if include_v4
                else {"status": "not_run", "campaigns": [], "campaign_details": [], "plan_types": []}
            )
            v4_ok = v4.get("status") == "ok"
            known_plan = str(v4.get("personal_plan_type") or "").strip().lower() if v4_ok else ""
            if not known_plan and v4_ok:
                detected_v4 = str(v4.get("detected_account_type") or "").strip().lower()
                if detected_v4 in ("free", "plus", "pro"):
                    known_plan = detected_v4
            has_team_ws_arg: bool | None = bool(v4.get("has_team_workspace")) if v4_ok else None

            for cid in coupon_list:
                promos[cid] = check_promo_token(
                    access_token,
                    cid,
                    proxy_url,
                    storage_state,
                    session=sess,
                    raise_on_transport_error=True,
                    known_plan_type=known_plan,
                    has_team_workspace=has_team_ws_arg,
                )

            if (
                include_v4
                and str(v4.get("team_role") or "") in ("primary_owner", "co_owner", "owner", "admin")
                and isinstance(v4.get("team_workspaces"), list)
                and v4["team_workspaces"]
            ):
                ws0 = next(
                    (w for w in v4["team_workspaces"] if isinstance(w, dict) and w.get("account_id")),
                    None,
                )
                if ws0:
                    try:
                        seat_res = fetch_team_workspace_seat_stats(
                            access_token,
                            str(ws0.get("account_id") or ""),
                            proxy_url,
                            storage_state,
                            workspace_name=str(ws0.get("name") or ""),
                            session=sess,
                            raise_on_transport_error=False,
                        )
                        if seat_res.get("status") == "ok":
                            team_seat_stats = seat_res
                            auth_exp = str(seat_res.get("active_until") or seat_res.get("expires_at") or "").strip()
                            if auth_exp:
                                target_ws_id = str(ws0.get("account_id") or "")
                                for ws_collection in (v4.get("team_workspaces") or [], v4.get("workspaces") or []):
                                    for w_obj in ws_collection:
                                        if isinstance(w_obj, dict) and str(w_obj.get("account_id") or "") == target_ws_id:
                                            w_obj["active_until"] = auth_exp
                                            w_obj["expires_at"] = auth_exp
                                            if isinstance(seat_res.get("will_renew"), bool):
                                                w_obj["will_renew"] = seat_res["will_renew"]
                                            if seat_res.get("is_delinquent") is True:
                                                w_obj["is_delinquent"] = True
                    except Exception:
                        pass
        else:
            v4 = {"status": "skipped", "campaigns": [], "campaign_details": [], "plan_types": []}
    finally:
        close = getattr(sess, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    eligible_coupons: list[str] = [
        cid for cid, item in promos.items() if str(item.get("status") or "") == "eligible" or item.get("eligible") is True
    ]
    redeemed_coupons: list[str] = [
        cid
        for cid, item in promos.items()
        if isinstance(item, dict)
        and (
            bool(item.get("redeemed"))
            or bool(item.get("redeemed_by_user"))
            or bool(item.get("redeemed_by_workspace"))
            or str(item.get("state") or "").strip().lower() in ("redeemed", "already_redeemed")
        )
    ]
    offline_coupons: list[str] = [
        cid for cid, item in promos.items() if isinstance(item, dict) and str(item.get("status") or "") == "offline"
    ]
    v4_campaigns = list(v4.get("campaigns") or [])
    for cid in v4_campaigns:
        if cid not in eligible_coupons:
            eligible_coupons.append(cid)
    entitlement_trial = v4.get("entitlement_trial") if isinstance(v4.get("entitlement_trial"), dict) else None
    applied_discounts = list(v4.get("applied_discounts") or [])
    v4_campaign_details = list(v4.get("campaign_details") or [])

    team_status = str((promos.get("team-1-month-free") or {}).get("status") or "")
    plus_status = str((promos.get("plus-1-month-free") or {}).get("status") or "")
    overall_status, overall_eligible, summary_state = _summarize_promo_state(
        str(me.get("status") or ""),
        promos,
        eligible_coupons,
        redeemed_coupons,
        offline_coupons,
    )
    promo_country = str(me.get("country") or "").strip().upper()

    return {
        "me": me,
        "promos": promos,
        "v4": v4,
        "promo_status": overall_status,
        "promo_summary_state": summary_state,
        "promo_eligible": overall_eligible,
        "promo_checked_at": checked_at(),
        "promo_country": promo_country,
        "checked_coupons": list(coupon_list),
        "eligible_coupons": eligible_coupons,
        "redeemed_coupons": redeemed_coupons,
        "offline_coupons": offline_coupons,
        "team_status": team_status,
        "plus_status": plus_status,
        "v4_campaigns": v4_campaigns,
        "v4_campaign_details": v4_campaign_details,
        "entitlement_trial": entitlement_trial,
        "applied_discounts": applied_discounts,
        "v4_plan_types": list(v4.get("plan_types") or []),
        "v4_workspaces": list(v4.get("workspaces") or []),
        "team_workspaces": list(v4.get("team_workspaces") or []),
        "has_team_workspace": bool(v4.get("has_team_workspace")),
        "team_role": str(v4.get("team_role") or ""),
        "team_seat_stats": team_seat_stats,
        "detected_account_type": str(v4.get("detected_account_type") or ""),
        "phone_number": str(me.get("phone_number") or "").strip(),
        "openai_created_ts": max(0, int(me.get("created") or 0)) if str(me.get("created") or "").strip().isdigit() else 0,
        "rotated_rt": rotated_rt,
        "refreshed_session": refreshed_session,
    }
