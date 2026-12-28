"""Application service for Team seat stats, invite revocation, plan-expiry sync, and promo probing."""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from core.app_models import MailAccount
from adapters.token_checker import (
    DEFAULT_PROMO_COUPONS,
    ME_HEADERS,
    build_token_check_session,
    check_v4_campaigns,
    fetch_team_workspace_seat_stats,
    parse_coupon_list,
    revoke_team_workspace_invites,
    token_is_expired,
)
from workbench.protocol import check_promo_for_account
from workbench.protocol.rt_auth import RtRefreshError, refresh_access_token_via_rt

if TYPE_CHECKING:
    from workbench.api.context import WorkbenchRuntime


class AccountSyncError(Exception):
    """Domain/application error raised by AccountSyncService and translated to HTTP by the route layer."""

    def __init__(self, detail: str, *, status_code: int = 400) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def _close_http_sess_safely(sess: object) -> None:
    close_fn = getattr(sess, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _close_thread_db(rt: WorkbenchRuntime) -> None:
    closer = getattr(rt.db, "close_current_thread", None)
    if callable(closer):
        try:
            closer()
        except Exception:
            pass


def _probe_workspace_subscription_light(http_sess: object, access_token: str, ws_id: str) -> dict:
    """Lightweight GET /backend-api/subscriptions?account_id=<ws_id> for authoritative active_until."""
    try:
        resp = http_sess.get(
            f"https://chatgpt.com/backend-api/subscriptions?account_id={ws_id}",
            headers={
                **ME_HEADERS,
                "Authorization": f"Bearer {access_token}",
                "ChatGPT-Account-Id": ws_id,
                "x-openai-target-path": "/backend-api/subscriptions",
                "x-openai-target-route": "/backend-api/subscriptions",
            },
            timeout=15,
        )
        if int(getattr(resp, "status_code", 0) or 0) == 200:
            body = resp.json()
            return body if isinstance(body, dict) else {}
    except Exception:
        pass
    return {}


_ORIG_HOOKS: dict[str, Any] = {
    "build_token_check_session": build_token_check_session,
    "check_v4_campaigns": check_v4_campaigns,
    "fetch_team_workspace_seat_stats": fetch_team_workspace_seat_stats,
    "revoke_team_workspace_invites": revoke_team_workspace_invites,
    "refresh_access_token_via_rt": refresh_access_token_via_rt,
    "check_promo_for_account": check_promo_for_account,
    "_probe_workspace_subscription_light": _probe_workspace_subscription_light,
}


def _ra_hook(name: str, default: Any) -> Any:
    """Resolve test monkeypatches injected on ``routes_accounts`` or ``routes_accounts_sync``."""
    orig = _ORIG_HOOKS.get(name)
    for mod_name in ("workbench.api.routes_accounts", "workbench.api.routes_accounts_sync"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            attr = getattr(mod, name, None)
            if attr is not None and attr is not orig:
                return attr
    return default


def _apply_subscription_expiry_onto_workspaces(
    workspaces_lists: tuple[list[dict], ...],
    ws_id: str,
    *,
    active_until: str = "",
    will_renew: bool | None = None,
    is_delinquent: bool | None = None,
) -> None:
    clean_until = str(active_until or "").strip()
    for ws_col in workspaces_lists:
        for w in ws_col:
            if not isinstance(w, dict) or str(w.get("account_id") or "") != ws_id:
                continue
            if clean_until:
                w["active_until"] = clean_until
                w["expires_at"] = clean_until
            if isinstance(will_renew, bool):
                w["will_renew"] = will_renew
            if is_delinquent is True:
                w["is_delinquent"] = True


def _fetch_live_v4_with_rt_fallback(
    rt: WorkbenchRuntime,
    acct: MailAccount,
    sess_data: dict,
    proxy_url: str,
    *,
    auto_rt_refresh: bool = True,
) -> tuple[str, str, dict, object, dict]:
    """Return ``(access_token, storage_state, v4_result, open_http_sess, rt_patch)``. Caller closes ``open_http_sess``."""
    access_token = str(sess_data.get("access_token") or "").strip()
    storage_state = str(sess_data.get("storage_state_json") or "")
    rt_patch: dict[str, object] = {}
    rt_attempted = False

    def _try_rt() -> bool:
        nonlocal access_token, storage_state, rt_attempted
        if rt_attempted or not auto_rt_refresh:
            return False
        cur_rt = str(getattr(acct, "openai_rt", "") or "").strip()
        if not cur_rt.startswith(("rt_", "rt.")):
            return False
        rt_attempted = True
        try:
            rt_res = _ra_hook("refresh_access_token_via_rt", refresh_access_token_via_rt)(
                cur_rt, email=acct.email, proxy_url=proxy_url
            )
            new_at = str(rt_res.get("access_token") or "").strip()
            new_rt = str(rt_res.get("refresh_token") or cur_rt).strip() or cur_rt
            if new_rt and new_rt != cur_rt:
                acct.openai_rt = new_rt
                rt.accounts.update_account_fields(acct.email, openai_rt=new_rt)
            if new_at:
                access_token = new_at
                storage_state = ""
                rt_patch["access_token"] = new_at
                rt_patch["token_exp"] = 0
                if new_rt:
                    rt_patch["openai_rt"] = new_rt
                rt.accounts.upsert_session(acct.email, dict(rt_patch), merge=True)
                return True
        except (RtRefreshError, Exception):
            return False
        return False

    if not access_token or token_is_expired(access_token):
        _try_rt()
    if not access_token:
        return (
            "",
            storage_state,
            {"status": "missing_access_token", "http_status": 401, "error": "missing_access_token"},
            None,
            rt_patch,
        )

    http_sess = _ra_hook("build_token_check_session", build_token_check_session)(access_token, proxy_url, storage_state)
    v4 = _ra_hook("check_v4_campaigns", check_v4_campaigns)(access_token, proxy_url, storage_state, session=http_sess)
    if v4.get("status") != "ok" and int(v4.get("http_status") or 0) == 401 and _try_rt():
        _close_http_sess_safely(http_sess)
        http_sess = _ra_hook("build_token_check_session", build_token_check_session)(access_token, proxy_url, "")
        v4 = _ra_hook("check_v4_campaigns", check_v4_campaigns)(access_token, proxy_url, "", session=http_sess)
    return access_token, storage_state, v4, http_sess, rt_patch


class AccountSyncService:
    """Application service orchestrating Team seat/invite ops, live plan-expiry sync, and promo probing."""

    def __init__(self, rt: WorkbenchRuntime) -> None:
        self.rt = rt

    def refresh_team_seat_stats(self, email: str) -> dict[str, Any]:
        """Fetch live Team workspace seats, historical invite/kick counts & authoritative active_until."""
        rt = self.rt
        acct = rt.accounts.get_account(email)
        if acct is None:
            raise AccountSyncError("账号不存在", status_code=404)
        sess_data = rt.accounts.get_session(email) or {}
        if not str(sess_data.get("access_token") or "").strip() and not str(acct.openai_rt or "").strip():
            raise AccountSyncError("账号缺少 Access Token 且无 RT，请先执行协议登录", status_code=400)

        proxy_url = rt.proxies.local_proxy("")
        access_token, storage_state, v4, http_sess, rt_patch = _fetch_live_v4_with_rt_fallback(
            rt, acct, sess_data, proxy_url, auto_rt_refresh=True
        )
        try:
            if v4.get("status") != "ok":
                raise AccountSyncError(
                    f"拉取 Team 工作区信息失败（{v4.get('error') or 'unknown'}），若 Token 与 RT 均失效请先协议登录",
                    status_code=502 if v4.get("http_status") != 401 else 401,
                )
            team_workspaces = list(v4.get("team_workspaces") or [])
            all_workspaces = list(v4.get("workspaces") or [])
            team_role = str(v4.get("team_role") or "").strip().lower()
            ws0 = next((w for w in team_workspaces if isinstance(w, dict) and w.get("account_id")), None)
            if not ws0:
                raise AccountSyncError("该账号未检测到有效的 Team 工作区（可能订阅已到期降为 Free）", status_code=400)
            if team_role not in ("primary_owner", "co_owner", "owner", "admin"):
                raise AccountSyncError("仅 Team 母号或管理员可查询工作区席位与踢拉历史", status_code=403)

            ws_id = str(ws0.get("account_id") or "")
            seat_res = _ra_hook("fetch_team_workspace_seat_stats", fetch_team_workspace_seat_stats)(
                access_token,
                ws_id,
                proxy_url,
                storage_state,
                workspace_name=str(ws0.get("name") or ""),
                session=http_sess,
            )
        finally:
            _close_http_sess_safely(http_sess)

        if seat_res.get("status") != "ok":
            raise AccountSyncError(
                f"查询席位与踢拉次数失败（{seat_res.get('error') or seat_res.get('status')}）",
                status_code=502 if seat_res.get("http_status") not in (401, 403) else int(seat_res["http_status"]),
            )

        _apply_subscription_expiry_onto_workspaces(
            (team_workspaces, all_workspaces),
            ws_id,
            active_until=str(seat_res.get("active_until") or seat_res.get("expires_at") or ""),
            will_renew=seat_res.get("will_renew") if isinstance(seat_res.get("will_renew"), bool) else None,
            is_delinquent=bool(seat_res.get("is_delinquent")),
        )
        patch: dict[str, object] = {
            **rt_patch,
            "has_team_workspace": True,
            "team_workspaces": team_workspaces,
            "v4_workspaces": all_workspaces,
            "v4_plan_types": list(v4.get("plan_types") or []),
            "team_role": team_role,
            "team_seat_stats": seat_res,
        }
        if str(acct.account_type or "").lower() != "team":
            rt.accounts.update_account_fields(email, account_type="team")
        saved = rt.accounts.upsert_session(email, patch, merge=True)
        rt.bus.publish("account_updated", {"email": email})
        return {
            "ok": True,
            "email": acct.email,
            "team_role": team_role,
            "plan_exp": int(saved.get("plan_exp") or 0),
            "plan_expires_at": str(saved.get("plan_expires_at") or ""),
            "team_seat_stats": seat_res,
        }

    def revoke_team_invites(
        self,
        email: str,
        *,
        target_emails: list[str] | None = None,
    ) -> dict[str, Any]:
        """Revoke pending Team workspace invitations for an owner/admin account and refresh seat stats & expiry."""
        rt = self.rt
        acct = rt.accounts.get_account(email)
        if acct is None:
            raise AccountSyncError("账号不存在", status_code=404)
        sess_data = rt.accounts.get_session(email) or {}
        if not str(sess_data.get("access_token") or "").strip() and not str(acct.openai_rt or "").strip():
            raise AccountSyncError("账号缺少 Access Token 且无 RT，请先执行协议登录", status_code=400)

        cached_stats = sess_data.get("team_seat_stats") if isinstance(sess_data.get("team_seat_stats"), dict) else {}
        cached_pending = cached_stats.get("pending_invites_detail")
        pending_detail = cached_pending if isinstance(cached_pending, list) and cached_pending else None

        proxy_url = rt.proxies.local_proxy("")
        access_token, storage_state, v4, http_sess, rt_patch = _fetch_live_v4_with_rt_fallback(
            rt, acct, sess_data, proxy_url, auto_rt_refresh=True
        )
        try:
            if v4.get("status") != "ok":
                raise AccountSyncError(
                    f"拉取 Team 工作区信息失败（{v4.get('error') or 'unknown'}），若 Token 已过期请先协议登录",
                    status_code=502 if v4.get("http_status") != 401 else 401,
                )
            team_workspaces = list(v4.get("team_workspaces") or [])
            all_workspaces = list(v4.get("workspaces") or [])
            team_role = str(v4.get("team_role") or "").strip().lower()
            ws0 = next((w for w in team_workspaces if isinstance(w, dict) and w.get("account_id")), None)
            if not ws0:
                raise AccountSyncError("该账号未检测到有效的 Team 工作区", status_code=400)
            if team_role not in ("primary_owner", "co_owner", "owner", "admin"):
                raise AccountSyncError("仅 Team 母号或管理员可撤回工作区待接受邀请", status_code=403)

            ws_id = str(ws0.get("account_id") or "")
            ws_name = str(ws0.get("name") or "")
            revoke_res = _ra_hook("revoke_team_workspace_invites", revoke_team_workspace_invites)(
                access_token,
                ws_id,
                target_emails=target_emails or None,
                pending_invites_detail=pending_detail,
                proxy_url=proxy_url,
                storage_state_json=storage_state,
                session=http_sess,
            )
            if revoke_res.get("status") != "ok":
                raise AccountSyncError(
                    f"撤回待接受邀请失败（{revoke_res.get('error') or revoke_res.get('status')}）",
                    status_code=502
                    if revoke_res.get("http_status") not in (401, 403)
                    else int(revoke_res["http_status"]),
                )

            seat_res = _ra_hook("fetch_team_workspace_seat_stats", fetch_team_workspace_seat_stats)(
                access_token,
                ws_id,
                proxy_url,
                storage_state,
                workspace_name=ws_name,
                session=http_sess,
            )
        finally:
            _close_http_sess_safely(http_sess)

        final_seat_stats = seat_res if seat_res.get("status") == "ok" else (cached_stats or seat_res)
        if seat_res.get("status") == "ok":
            _apply_subscription_expiry_onto_workspaces(
                (team_workspaces, all_workspaces),
                ws_id,
                active_until=str(seat_res.get("active_until") or seat_res.get("expires_at") or ""),
                will_renew=seat_res.get("will_renew") if isinstance(seat_res.get("will_renew"), bool) else None,
                is_delinquent=bool(seat_res.get("is_delinquent")),
            )
        patch: dict[str, object] = {
            **rt_patch,
            "has_team_workspace": True,
            "team_workspaces": team_workspaces,
            "v4_workspaces": all_workspaces,
            "v4_plan_types": list(v4.get("plan_types") or []),
            "team_role": team_role,
        }
        if seat_res.get("status") == "ok":
            patch["team_seat_stats"] = seat_res
        if str(acct.account_type or "").lower() != "team":
            rt.accounts.update_account_fields(email, account_type="team")
        rt.accounts.upsert_session(email, patch, merge=True)
        rt.bus.emit_log(
            f"Team 待接受邀请撤回完成：成功 {revoke_res['revoked_count']}，失败 {revoke_res['failed_count']}",
            email=acct.email,
        )
        rt.bus.publish("account_updated", {"email": email})
        return {
            "ok": True,
            "email": acct.email,
            "revoked": list(revoke_res.get("revoked") or []),
            "failed": list(revoke_res.get("failed") or []),
            "revoked_count": int(revoke_res.get("revoked_count") or 0),
            "failed_count": int(revoke_res.get("failed_count") or 0),
            "team_seat_stats": final_seat_stats,
        }

    def sync_accounts_plan_expiry(
        self,
        *,
        emails: list[str] | None = None,
        auto_rt_refresh: bool = True,
        auto_downgrade_expired: bool = True,
        concurrency: int = 6,
    ) -> dict[str, Any]:
        """Live-calibrate subscription expiry (active_until / renews_at / cancels_at) across Team/Plus/Pro accounts."""
        rt = self.rt
        if emails:
            targets = list(dict.fromkeys(str(e or "").strip() for e in emails if str(e or "").strip()))
        else:
            targets = []
            for p_kind in ("team", "plus", "pro"):
                matched = rt.accounts.list_matching_emails(account_type=p_kind)
                em_list = matched.get("emails", []) if isinstance(matched, dict) else (matched or [])
                for em in em_list:
                    if em and em not in targets:
                        targets.append(em)

        if not targets:
            return {
                "ok": True,
                "total": 0,
                "synced": 0,
                "downgraded": 0,
                "rt_refreshed": 0,
                "auth_failed": 0,
                "failed": 0,
                "items": [],
            }

        proxy_url = rt.proxies.local_proxy("")

        def _sync_one(em: str) -> dict[str, object]:
            http_sess = None
            try:
                acct = rt.accounts.get_account(em)
                if acct is None:
                    return {"email": em, "outcome": "failed", "detail": "账号不存在"}
                sess_data = rt.accounts.get_session(em) or {}
                access_token, _ss, v4, http_sess, rt_patch = _fetch_live_v4_with_rt_fallback(
                    rt, acct, sess_data, proxy_url, auto_rt_refresh=auto_rt_refresh
                )
                did_rt = bool(rt_patch.get("access_token"))
                if v4.get("status") != "ok":
                    code = int(v4.get("http_status") or 0)
                    if code == 401 or v4.get("status") == "missing_access_token":
                        return {
                            "email": em,
                            "outcome": "auth_failed",
                            "rt_refreshed": did_rt,
                            "detail": "Token 已失效且无可用 RT，请执行纯 HTTP 协议登录",
                        }
                    return {
                        "email": em,
                        "outcome": "failed",
                        "rt_refreshed": did_rt,
                        "detail": str(v4.get("error") or f"HTTP {code}"),
                    }

                detected = str(v4.get("detected_account_type") or "free").strip().lower()
                team_workspaces = list(v4.get("team_workspaces") or [])
                all_workspaces = list(v4.get("workspaces") or [])
                team_role = str(v4.get("team_role") or "").strip().lower()

                sub_info: dict = {}
                if team_workspaces and http_sess is not None:
                    ws0 = next((w for w in team_workspaces if isinstance(w, dict) and w.get("account_id")), None)
                    if ws0:
                        ws_id = str(ws0["account_id"])
                        sub_info = _ra_hook("_probe_workspace_subscription_light", _probe_workspace_subscription_light)(
                            http_sess, access_token, ws_id
                        )
                        if sub_info:
                            _apply_subscription_expiry_onto_workspaces(
                                (team_workspaces, all_workspaces),
                                ws_id,
                                active_until=str(sub_info.get("active_until") or ""),
                                will_renew=sub_info.get("will_renew") if isinstance(sub_info.get("will_renew"), bool) else None,
                                is_delinquent=bool(sub_info.get("is_delinquent")),
                            )

                patch: dict[str, object] = {
                    **rt_patch,
                    "v4_plan_types": list(v4.get("plan_types") or []),
                    "v4_workspaces": all_workspaces,
                    "team_workspaces": team_workspaces,
                    "has_team_workspace": bool(team_workspaces),
                    "team_role": team_role,
                }
                if sub_info and isinstance(sess_data.get("team_seat_stats"), dict):
                    merged_st = dict(sess_data["team_seat_stats"])
                    if sub_info.get("active_until"):
                        merged_st["active_until"] = str(sub_info["active_until"])
                        merged_st["expires_at"] = str(sub_info["active_until"])
                    if isinstance(sub_info.get("will_renew"), bool):
                        merged_st["will_renew"] = sub_info["will_renew"]
                    if "seats_in_use" in sub_info and sub_info.get("seats_in_use") is not None:
                        merged_st["seats_in_use"] = int(sub_info.get("seats_in_use") or 0)
                    if "seats_entitled" in sub_info and sub_info.get("seats_entitled") is not None:
                        merged_st["seats_entitled"] = int(sub_info.get("seats_entitled") or 0)
                    patch["team_seat_stats"] = merged_st

                clear_fields: list[str] = []
                if detected == "free" and str(acct.account_type or "").lower() != "free":
                    if auto_downgrade_expired:
                        rt.accounts.update_account_fields(
                            em,
                            account_type="free",
                            status="订阅已到期(降为Free)",
                            last_activity="到期同步: 已降为 Free",
                        )
                    clear_fields.extend(["plan_exp", "plan_expires_at"])
                    saved = rt.accounts.upsert_session(em, patch, merge=True, clear_fields=clear_fields)
                    return {
                        "email": em,
                        "outcome": "downgraded",
                        "rt_refreshed": did_rt,
                        "account_type": "free",
                        "plan_exp": int(saved.get("plan_exp") or 0),
                        "plan_expires_at": str(saved.get("plan_expires_at") or ""),
                        "detail": "订阅已到期失效，已降为 Free",
                    }

                if detected and detected != str(acct.account_type or "").lower():
                    rt.accounts.update_account_fields(em, account_type=detected)
                saved = rt.accounts.upsert_session(em, patch, merge=True)
                return {
                    "email": em,
                    "outcome": "synced",
                    "rt_refreshed": did_rt,
                    "account_type": detected or acct.account_type,
                    "team_role": team_role,
                    "plan_exp": int(saved.get("plan_exp") or 0),
                    "plan_expires_at": str(saved.get("plan_expires_at") or ""),
                    "will_renew": sub_info.get("will_renew") if sub_info else None,
                }
            except Exception as exc:
                return {"email": em, "outcome": "failed", "detail": str(exc)[:180]}
            finally:
                _close_http_sess_safely(http_sess)
                _close_thread_db(rt)

        workers = max(1, min(int(concurrency or 6), len(targets), 12))
        if workers == 1:
            items = [_sync_one(e) for e in targets]
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sync-expiry") as pool:
                items = list(pool.map(_sync_one, targets))

        synced = sum(1 for x in items if x.get("outcome") == "synced")
        downgraded = sum(1 for x in items if x.get("outcome") == "downgraded")
        rt_refreshed = sum(1 for x in items if x.get("rt_refreshed"))
        auth_failed = sum(1 for x in items if x.get("outcome") == "auth_failed")
        failed = sum(1 for x in items if x.get("outcome") == "failed")
        rt.bus.emit_log(
            f"订阅到期时间实时校准完成：共 {len(items)} 个（已校准 {synced} · 到期降为Free {downgraded} · RT静默换新 {rt_refreshed} · 需重登 {auth_failed} · 失败 {failed}）"
        )
        rt.bus.publish("accounts_changed", {"source": "sync_plan_expiry"})
        return {
            "ok": True,
            "total": len(items),
            "synced": synced,
            "downgraded": downgraded,
            "rt_refreshed": rt_refreshed,
            "auth_failed": auth_failed,
            "failed": failed,
            "items": items,
        }

    def probe_account_promo(
        self,
        email: str,
        *,
        coupons: list[str] | str | None = None,
        custom_coupons: str = "",
        include_v4: bool = True,
        auto_relogin: bool = False,
        merge_promos: bool = True,
        save_result: bool = True,
    ) -> dict[str, Any]:
        """Run an immediate read-only promo / coupon check for a single account (supports /p/ short links)."""
        rt = self.rt
        acct = rt.accounts.get_account(email)
        if acct is None:
            raise AccountSyncError("账号不存在", status_code=404)
        sess_data = rt.accounts.get_session(email) or {}
        if not str(sess_data.get("access_token") or "").strip() and not auto_relogin:
            raise AccountSyncError("账号缺少 Access Token，请先协议登录或勾选过期自动重登", status_code=400)

        parsed_coupons = parse_coupon_list(coupons)
        if custom_coupons:
            for cid in parse_coupon_list(custom_coupons):
                if cid.lower() not in {x.lower() for x in parsed_coupons}:
                    parsed_coupons.append(cid)
        if not parsed_coupons:
            parsed_coupons = list(DEFAULT_PROMO_COUPONS)

        proxy_url = rt.proxies.local_proxy("")
        try:
            res = _ra_hook("check_promo_for_account", check_promo_for_account)(
                acct,
                sess_data,
                coupons=tuple(parsed_coupons),
                include_v4=bool(include_v4),
                proxy_url=proxy_url,
                auto_relogin=bool(auto_relogin),
                use_rt_refresh=bool(rt.settings.get("auto_refresh_at_with_rt", True)),
            )
        except Exception as exc:
            raise AccountSyncError(f"优惠校验请求失败: {exc}", status_code=502) from exc

        me_status = str((res.get("me") or {}).get("status") or "")
        if me_status != "available":
            raise AccountSyncError(
                f"账号会话不可用（{me_status or 'unknown'}），请先执行纯 HTTP 协议登录刷新 Session",
                status_code=401 if me_status == "expired_or_invalid" else 502,
            )

        existing_promo = sess_data.get("promo_json") if isinstance(sess_data.get("promo_json"), dict) else sess_data
        merged_promos: dict[str, dict[str, object]] = {}
        if merge_promos and isinstance(existing_promo.get("promos"), dict):
            for k, v in existing_promo["promos"].items():
                if isinstance(v, dict):
                    merged_promos[str(k)] = dict(v)
        for k, v in (res.get("promos") or {}).items():
            if isinstance(v, dict):
                merged_promos[str(k)] = dict(v)

        v4_list = list(res.get("v4_campaigns") or [])
        eligible_coupons = [
            cid
            for cid, item in merged_promos.items()
            if str(item.get("status") or "") == "eligible" or item.get("eligible") is True
        ]
        for cid in v4_list:
            if cid not in eligible_coupons:
                eligible_coupons.append(cid)
        redeemed_coupons = [
            cid
            for cid, item in merged_promos.items()
            if bool(item.get("redeemed"))
            or bool(item.get("redeemed_by_user"))
            or bool(item.get("redeemed_by_workspace"))
            or str(item.get("state") or "").strip().lower() in ("redeemed", "already_redeemed")
        ]
        offline_coupons = [
            cid for cid, item in merged_promos.items() if str(item.get("status") or "") == "offline"
        ]
        summary_state = (
            "eligible"
            if eligible_coupons
            else (
                "redeemed"
                if redeemed_coupons
                else (
                    "offline"
                    if offline_coupons
                    and all(str(v.get("status") or "") in ("offline", "skipped", "") for v in merged_promos.values())
                    else str(res.get("promo_summary_state") or "not_eligible")
                )
            )
        )
        promo_eligible_val = (
            True
            if eligible_coupons
            else (False if summary_state in ("not_eligible", "redeemed", "offline") else None)
        )

        if save_result:
            patch: dict[str, object] = {}
            if res.get("refreshed_session"):
                patch.update(res["refreshed_session"])
            patch.update(
                {
                    "promo_status": "eligible" if eligible_coupons else str(res.get("promo_status") or ""),
                    "promo_summary_state": summary_state,
                    "promo_eligible_coupons": eligible_coupons,
                    "promo_redeemed_coupons": redeemed_coupons,
                    "promo_offline_coupons": offline_coupons,
                    "promo_checked_coupons": list(parsed_coupons),
                    "promo_checked_at": str(res.get("promo_checked_at") or ""),
                    "promo_v4_campaigns": v4_list,
                    "v4_campaigns": v4_list,
                    "promo_v4_campaign_details": list(res.get("v4_campaign_details") or []),
                    "promo_applied_discounts": list(res.get("applied_discounts") or []),
                    "promos": merged_promos,
                    "me_status": me_status,
                }
            )
            if res.get("promo_country"):
                patch["promo_country"] = str(res.get("promo_country") or "")
            if res.get("entitlement_trial"):
                patch["promo_entitlement_trial"] = res["entitlement_trial"]
            team_st = str((merged_promos.get("team-1-month-free") or {}).get("status") or "")
            plus_st = str((merged_promos.get("plus-1-month-free") or {}).get("status") or "")
            if team_st:
                patch["promo_team_status"] = team_st
            if plus_st:
                patch["promo_plus_status"] = plus_st
            clear_fields: list[str] = []
            if promo_eligible_val is None:
                clear_fields.append("promo_eligible")
            else:
                patch["promo_eligible"] = promo_eligible_val
            rt.accounts.upsert_session(email, patch, merge=True, clear_fields=clear_fields)
            rt.bus.publish("account_updated", {"email": email})

        return {
            "ok": True,
            "email": acct.email,
            "checked_coupons": list(parsed_coupons),
            "promo_status": "eligible" if eligible_coupons else str(res.get("promo_status") or ""),
            "promo_summary_state": summary_state,
            "promo_eligible": promo_eligible_val,
            "promo_checked_at": str(res.get("promo_checked_at") or ""),
            "promo_country": str(res.get("promo_country") or ""),
            "eligible_coupons": eligible_coupons,
            "redeemed_coupons": redeemed_coupons,
            "offline_coupons": offline_coupons,
            "v4_campaigns": v4_list,
            "v4_campaign_details": list(res.get("v4_campaign_details") or []),
            "applied_discounts": list(res.get("applied_discounts") or []),
            "entitlement_trial": res.get("entitlement_trial"),
            "promos": res.get("promos") or {},
            "merged_promos": merged_promos,
        }


__all__ = [
    "AccountSyncError",
    "AccountSyncService",
    "_apply_subscription_expiry_onto_workspaces",
    "_close_http_sess_safely",
    "_close_thread_db",
    "_fetch_live_v4_with_rt_fallback",
    "_probe_workspace_subscription_light",
    "_ra_hook",
]
