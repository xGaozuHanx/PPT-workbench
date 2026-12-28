"""Authentication, registration, RT, device-auth, and interactive cookie browser handlers."""
from __future__ import annotations

import sys
import threading
from typing import Any

from core.app_models import MailAccount

from .common import ExecutionContext, TaskHandler, apply_v4_result, persist_rotated_rt


def _resolved_post_register_group(acct: MailAccount, email: str) -> str:
    grp = str(acct.group or "").strip()
    if grp.endswith("待注册"):
        base = grp[:-3].strip()
        if base:
            return base
        return "iCloud" if email.lower().endswith(("@icloud.com", "@me.com", "@mac.com")) else "未分组"
    return grp


def handle_protocol_login(ctx: ExecutionContext) -> dict[str, Any]:
    """Run pure-HTTP protocol login and optional v4 plan/workspace detection."""

    def _do_login() -> dict[str, Any]:
        def _login_and_detect(proxy_url: str) -> dict[str, Any]:
            login_res = ctx.deps.login_account_via_protocol(
                ctx.account,
                proxy_url,
                log=ctx.log,
                stop_event=ctx.stop_event,
                existing_storage_state_json=str(ctx.session.get("storage_state_json") or ""),
                allow_cookie_refresh=bool(ctx.cfg.get("allow_cookie_refresh", True)),
            )
            at = str(login_res.get("access_token") or "").strip()
            if at and bool(ctx.cfg.get("detect_plan", True)):
                try:
                    v4 = ctx.deps.check_v4_campaigns(
                        at,
                        proxy_url,
                        str(login_res.get("storage_state_json") or ""),
                    )
                    if isinstance(v4, dict) and v4.get("status") == "ok":
                        login_res["_v4_detect"] = v4
                except Exception:
                    pass
            return login_res

        res = ctx.with_proxy(_login_and_detect)
        v4 = res.pop("_v4_detect", None) if isinstance(res, dict) else None
        ctx.deps.apply_access_token_account_info(ctx.account, res)
        apply_v4_result(ctx.account, res, v4, require_ok_status=True)
        ctx.accounts.upsert_session(ctx.email, res, merge=True)
        type_suffix = (
            f" ({ctx.account.account_type.upper()})"
            if str(ctx.account.account_type or "").lower() in ("team", "plus", "pro")
            else ""
        )
        ctx.accounts.update_account_fields(
            ctx.email,
            account_type=ctx.account.account_type,
            status="Session已获取",
            last_activity=f"纯 HTTP 协议登录成功{type_suffix}",
        )
        return {
            "account_type": ctx.account.account_type,
            "has_team_workspace": bool(res.get("has_team_workspace")),
            "message": f"协议登录成功，已刷新 Session{type_suffix}",
        }

    return ctx.with_mailbox_guard(_do_login)


def handle_register(ctx: ExecutionContext) -> dict[str, Any]:
    """Run browser/low-traffic new-account registration with skip-registered guard."""
    skip_registered = bool(ctx.cfg.get("skip_registered", True))
    has_existing_session = bool(
        str(ctx.session.get("access_token") or "").strip()
        or str(ctx.session.get("session_json") or "").strip()
    )
    has_existing_mfa = bool(
        ctx.account.openai_mfa_enabled or str(ctx.account.openai_totp_secret or "").strip()
    )
    if skip_registered and (has_existing_session or has_existing_mfa):
        new_group = _resolved_post_register_group(ctx.account, ctx.email)
        moved_note = ""
        if new_group and new_group != ctx.account.group:
            ctx.account.group = new_group
            ctx.accounts.update_account_fields(ctx.email, group=new_group)
            ctx.bus.publish("accounts_changed", {"email": ctx.email, "group": new_group})
            moved_note = f"（已自动移至 {new_group} 分组）"
        ctx.log(f"[浏览器新号注册] 跳过：该账号已有 Session/2FA，避免重复注册{moved_note}")
        return {
            "skipped": True,
            "mfa_enabled": has_existing_mfa,
            "message": f"已有 Session/2FA，已跳过重复注册{moved_note}",
        }

    lp, dp = ctx.resolve_browser_proxies()
    phone_provider = ctx.deps.build_hero_sms_provider_from_settings(ctx.all_settings, log=ctx.log)
    res = ctx.deps.run_browser_registration(
        ctx.account,
        local_proxy=lp,
        dynamic_proxy=dp,
        payment_mode=str(ctx.cfg.get("payment_mode") or ctx.all_settings.get("payment_mode") or "无卡长链接 DE/EUR"),
        headless=ctx.cfg_bool("headless", True, setting_key="headless"),
        bandwidth_saver=ctx.cfg_bool("bandwidth_saver", False, setting_key="bandwidth_saver"),
        block_chatgpt_frontend=ctx.cfg_bool("block_chatgpt_frontend", True, setting_key="block_chatgpt_frontend"),
        low_traffic_api=ctx.cfg_bool("low_traffic_api", False, setting_key="low_traffic_api"),
        signup_promo_campaign=ctx.cfg_str("signup_promo_campaign", "", setting_key="signup_promo_campaign"),
        auto_register_mfa=ctx.cfg_bool("auto_register_mfa", True, setting_key="auto_register_mfa"),
        skip_post_register_trial_check=bool(ctx.cfg.get("skip_post_register_trial_check", True)),
        phone_provider=phone_provider,
        stop_event=ctx.stop_event,
        log=ctx.log,
    )
    ctx.deps.apply_access_token_account_info(ctx.account, res)
    new_group = _resolved_post_register_group(ctx.account, ctx.email)
    group_changed = bool(new_group and new_group != ctx.account.group)
    if group_changed:
        ctx.account.group = new_group
    ctx.accounts.upsert_account(ctx.account)
    ctx.accounts.upsert_session(ctx.email, res, merge=True)
    mfa_ok = bool(res.get("mfa_enabled") or ctx.account.openai_totp_secret)
    ctx.accounts.update_account_fields(
        ctx.email,
        group=new_group or ctx.account.group,
        status="MFA已开通" if mfa_ok else "Session已获取",
        last_activity="无头注册并已开通 2FA" if mfa_ok else "注册并获取 Session",
    )
    if group_changed:
        ctx.bus.publish("accounts_changed", {"email": ctx.email, "group": new_group})
        ctx.log(f"[浏览器新号注册] 已自动移出待注册分组 -> {new_group}")
    return {
        "mfa_enabled": mfa_ok,
        "message": "注册完成并已自动开通 2FA" if mfa_ok else "注册完成并已保存 Session",
    }


def handle_rt_auth(ctx: ExecutionContext) -> dict[str, Any]:
    """Acquire OpenAI Refresh Token via pure-HTTP PKCE with automatic browser fallback."""
    auto_relogin = bool(ctx.cfg.get("auto_relogin", True))
    use_browser = bool(ctx.cfg.get("use_browser", False))
    allow_browser_fallback = bool(ctx.cfg.get("allow_browser_fallback", True))
    headless = ctx.cfg_bool("headless", True, setting_key="headless")

    current_session = dict(ctx.session or {})
    current_ss = str(current_session.get("storage_state_json") or "")

    if not use_browser:
        try:
            res = ctx.with_proxy(
                lambda p_url: ctx.deps.authorize_rt_via_protocol(
                    ctx.account,
                    current_session,
                    proxy_url=p_url,
                    auto_relogin=auto_relogin,
                    stop_event=ctx.stop_event,
                    log=ctx.log,
                )
            )
            if isinstance(res.get("refreshed_session"), dict) and res["refreshed_session"]:
                ctx.persist_session(res["refreshed_session"])
            if res.get("storage_state_json"):
                ctx.accounts.upsert_session(
                    ctx.email, {"storage_state_json": res["storage_state_json"]}, merge=True
                )
            rt = str(res.get("refresh_token") or "").strip()
            if rt:
                ctx.accounts.update_account_fields(
                    ctx.email,
                    openai_rt=rt,
                    account_type=ctx.account.account_type,
                    status="RT已获取",
                )
            ws_name = str(res.get("workspace_name") or "").strip()
            suffix = f" · 工作区 {ws_name}" if ws_name else ""
            return {
                "has_rt": bool(rt),
                "mode": "protocol",
                "workspace_id": res.get("workspace_id") or "",
                "workspace_name": ws_name,
                "message": f"RT 获取成功（纯 HTTP{suffix}）" if rt else "未取得 refresh_token",
            }
        except ctx.deps.RtAuthNeedsBrowserError as exc:
            if exc.refreshed_session:
                ctx.persist_session(exc.refreshed_session)
                current_session.update(exc.refreshed_session)
                current_ss = str(current_session.get("storage_state_json") or current_ss)
            if not allow_browser_fallback:
                raise
            ctx.log(f"[协议RT] {exc}，自动回退浏览器 RT 授权…")

    if not current_ss:
        raise ValueError("缺少可复用的 Session，无法回退浏览器获取 RT")
    lp, dp = ctx.resolve_browser_proxies()
    bres = ctx.run_in_browser_pool(
        lambda: ctx.deps.run_browser_rt_authorization(
            ctx.account,
            current_ss,
            local_proxy=lp,
            dynamic_proxy=dp,
            headless=headless,
            stop_event=ctx.stop_event,
            log=ctx.log,
        )
    )
    rt = str(bres.get("refresh_token") or "").strip()
    if rt:
        ctx.accounts.update_account_fields(ctx.email, openai_rt=rt, status="RT已获取")
    return {
        "has_rt": bool(rt),
        "mode": "browser",
        "message": "RT 获取成功（浏览器兜底）" if rt else "未取得 refresh_token",
    }


def handle_rt_refresh(ctx: ExecutionContext) -> dict[str, Any]:
    """Refresh Access Token purely via saved Refresh Token and persist RT rotations."""
    cur_rt = str(ctx.account.openai_rt or "").strip()
    if not cur_rt.startswith(("rt_", "rt.")):
        raise ValueError("账号尚未保存有效的 Refresh Token (RT)，请先执行「纯 HTTP 获取 RT」")
    only_if_expired = bool(ctx.cfg.get("only_if_expired", False))
    cur_at = str((ctx.session or {}).get("access_token") or "").strip()
    if only_if_expired and cur_at and not ctx.deps.token_is_expired(cur_at):
        ctx.log("[RT刷新] 当前 Access Token 仍有效，按配置跳过刷新")
        return {
            "skipped": True,
            "refreshed": False,
            "rt_rotated": False,
            "message": "Access Token 仍有效，已跳过 RT 刷新",
        }
    try:
        res = ctx.with_proxy(
            lambda p_url: ctx.deps.refresh_access_token_via_rt(
                cur_rt,
                email=ctx.email,
                proxy_url=p_url,
                stop_event=ctx.stop_event,
                log=ctx.log,
            )
        )
    except Exception as exc:
        err_low = str(exc or "").lower()
        if getattr(exc, "invalid_grant", False) or any(
            tok in err_low for tok in ("invalid_grant", "token_revoked", "refresh_token_reused", "已被撤销")
        ):
            ctx.engine._notify_rt_invalid(ctx.email, cur_rt, str(exc)[:200])
        raise

    new_at = str(res.get("access_token") or "").strip()
    new_rt = str(res.get("refresh_token") or cur_rt).strip() or cur_rt
    rotated = bool(res.get("rt_rotated"))
    if new_rt and new_rt != cur_rt:
        persist_rotated_rt(ctx.accounts, ctx.email, new_rt, account=ctx.account)
    sess_patch: dict[str, Any] = {
        "access_token": new_at,
        "token_exp": 0,
        "openai_rt": new_rt,
    }
    ctx.deps.apply_access_token_account_info(ctx.account, sess_patch)
    ctx.accounts.upsert_session(ctx.email, sess_patch, merge=True)
    note = "RT 刷新 AT 成功（RT 已自动轮转）" if rotated else "RT 刷新 AT 成功"
    ctx.accounts.update_account_fields(
        ctx.email,
        account_type=ctx.account.account_type,
        openai_rt=new_rt,
        status="Token已刷新(RT)",
        last_activity=note,
    )
    return {
        "refreshed": True,
        "rt_rotated": rotated,
        "expires_in": int(res.get("expires_in") or 0),
        "account_type": ctx.account.account_type,
        "message": note,
    }


def handle_device_auth(ctx: ExecutionContext) -> dict[str, Any]:
    """Authorize device user code via protocol first, switching pool cleanly on browser fallback."""
    raw_user_code = str(ctx.cfg.get("user_code") or "").strip()
    dashed_code, _compact_code = ctx.deps.normalize_device_user_code(raw_user_code)
    client_name = str(ctx.cfg.get("client") or "").strip()
    auto_relogin = bool(ctx.cfg.get("auto_relogin", True))
    auto_enable_setting = bool(ctx.cfg.get("auto_enable_setting", True))
    use_browser = bool(ctx.cfg.get("use_browser", False))
    allow_browser_fallback = bool(ctx.cfg.get("allow_browser_fallback", True))
    headless = ctx.cfg_bool("headless", True, setting_key="headless")

    def _do_protocol_stage() -> tuple[dict[str, Any] | None, dict[str, Any], str]:
        current_session = dict(ctx.session or {})
        current_storage_state = str(current_session.get("storage_state_json") or "")

        if not use_browser:
            try:
                res = ctx.with_proxy(
                    lambda proxy_url: ctx.deps.authorize_device_code_via_protocol(
                        ctx.account,
                        current_session,
                        user_code=raw_user_code,
                        client=client_name,
                        proxy_url=proxy_url,
                        auto_relogin=auto_relogin,
                        auto_enable_setting=auto_enable_setting,
                        stop_event=ctx.stop_event,
                        log=ctx.log,
                    )
                )
                sess_upd: dict[str, Any] = {}
                if res.get("refreshed_session"):
                    sess_upd.update(res["refreshed_session"])
                if res.get("storage_state_json"):
                    sess_upd["storage_state_json"] = res["storage_state_json"]
                ctx.persist_session(sess_upd)
                final_code = str(res.get("user_code") or dashed_code)
                ctx.accounts.update_account_fields(
                    ctx.email,
                    account_type=ctx.account.account_type,
                    last_activity=f"设备码授权成功 ({final_code})",
                )
                return (
                    {
                        "status": "authorized",
                        "mode": "protocol",
                        "user_code": final_code,
                        "client": res.get("client") or client_name or "codex",
                        "message": f"设备码 {final_code} 授权成功（纯 HTTP）",
                    },
                    current_session,
                    current_storage_state,
                )
            except ctx.deps.DeviceAuthNeedsBrowserError as exc:
                if exc.refreshed_session:
                    ctx.persist_session(exc.refreshed_session)
                    current_session.update(exc.refreshed_session)
                    current_storage_state = str(
                        exc.refreshed_session.get("storage_state_json") or current_storage_state
                    )
                if not allow_browser_fallback:
                    raise
                ctx.log(f"[设备码授权] {exc}，自动切换到浏览器模式继续…")

        if not current_storage_state:
            if not auto_relogin:
                raise ValueError("缺少可复用的 Session Cookie，请先执行纯 HTTP 协议登录")
            ctx.log("[设备码授权] 浏览器模式缺少 Session Cookie，先执行纯 HTTP 协议登录…")
            refreshed = ctx.with_proxy(
                lambda proxy_url: ctx.deps.login_account_via_protocol(
                    ctx.account,
                    proxy_url,
                    log=ctx.log,
                    stop_event=ctx.stop_event,
                    existing_storage_state_json="",
                    allow_cookie_refresh=False,
                )
            )
            ctx.persist_session(refreshed)
            if isinstance(refreshed, dict):
                current_session.update(refreshed)
            current_storage_state = str(current_session.get("storage_state_json") or "")

        if auto_enable_setting and str(client_name or "").strip().lower() not in ("basispoints", "office"):
            cur_at = str(current_session.get("access_token") or "").strip()
            if cur_at.count(".") >= 2:
                try:
                    ctx.with_proxy(
                        lambda proxy_url: ctx.deps.enable_codex_device_code_setting(
                            cur_at,
                            current_storage_state,
                            proxy_url=proxy_url,
                            stop_event=ctx.stop_event,
                            log=ctx.log,
                        )
                    )
                except Exception:
                    pass

        return None, current_session, current_storage_state

    def _do_browser_stage(current_storage_state: str) -> dict[str, Any]:
        lp, dp = ctx.resolve_browser_proxies()
        bres = ctx.deps.run_browser_device_code_authorization(
            ctx.account,
            current_storage_state,
            user_code=raw_user_code,
            client=client_name,
            local_proxy=lp,
            dynamic_proxy=dp,
            headless=headless,
            stop_event=ctx.stop_event,
            log=ctx.log,
        )
        if bres.get("storage_state_json"):
            ctx.accounts.upsert_session(ctx.email, {"storage_state_json": bres["storage_state_json"]}, merge=True)
        final_code = str(bres.get("user_code") or dashed_code)
        ctx.accounts.update_account_fields(
            ctx.email,
            account_type=ctx.account.account_type,
            last_activity=f"设备码授权成功 ({final_code})",
        )
        return {
            "status": "authorized",
            "mode": "browser",
            "user_code": final_code,
            "client": bres.get("client") or client_name or "codex",
            "message": f"设备码 {final_code} 授权成功（浏览器）",
        }

    proto_result, _cur_sess, cur_ss = (
        ctx.with_mailbox_guard(_do_protocol_stage) if auto_relogin else _do_protocol_stage()
    )
    if proto_result is not None:
        return proto_result

    # Release protocol slot BEFORE acquiring browser slot to respect WORKBENCH_BROWSER_LIMIT.
    return ctx.run_in_browser_pool(
        lambda: ctx.with_mailbox_guard(lambda: _do_browser_stage(cur_ss))
        if auto_relogin
        else _do_browser_stage(cur_ss)
    )


def launch_cookie_browser_session(
    engine: Any,
    mode: str,
    email: str,
    *,
    local_proxy: str = "",
    dynamic_proxy: str = "",
    deps: Any | None = None,
) -> dict[str, Any]:
    """Launch an interactive cookie_login or web_login browser window in a daemon thread."""
    resolved_deps = deps if deps is not None else sys.modules.get("workbench.jobs.engine")
    account = engine.accounts.get_account(email)
    if account is None:
        raise ValueError(f"账号不存在: {email}")
    session = engine.accounts.get_session(email) or {}
    lp = engine.proxies.local_proxy(local_proxy)
    dp = dynamic_proxy or engine.proxies.next_dynamic("dynamic_proxies")

    def _say(msg: str) -> None:
        engine.bus.emit_log(msg, email=email)

    def _bg() -> None:
        try:
            if mode == "cookie_login":
                ss = str(session.get("storage_state_json") or "")
                if not ss:
                    _say("缺少可复用的 Cookie Session，无法 Cookie 登录")
                    return
                _say("正在打开 Cookie 登录浏览器窗口…")
                res = resolved_deps.launch_cookie_login(
                    account,
                    ss,
                    local_proxy=lp,
                    dynamic_proxy=dp,
                    log=_say,
                )
                if res.get("storage_state_json"):
                    engine.accounts.upsert_session(
                        email, {"storage_state_json": res["storage_state_json"]}, merge=True
                    )
                _say("Cookie 登录窗口已关闭，最新 Session 已保存")
            else:
                _say("正在打开可见浏览器执行一键网页登录…")
                resolved_deps.launch_interactive_web_login(
                    account,
                    local_proxy=lp,
                    dynamic_proxy=dp,
                    log=_say,
                )
                _say("网页登录窗口已关闭")
        except Exception as exc:
            _say(f"浏览器窗口异常: {exc}")
        finally:
            engine._close_thread_db()

    threading.Thread(target=_bg, name=f"interactive-{mode}-{email[:12]}", daemon=True).start()
    return {"ok": True, "mode": mode, "email": email}


AUTH_HANDLERS: dict[str, TaskHandler] = {
    "protocol_login": handle_protocol_login,
    "register": handle_register,
    "rt_auth": handle_rt_auth,
    "rt_refresh": handle_rt_refresh,
    "device_auth": handle_device_auth,
}

__all__ = [
    "AUTH_HANDLERS",
    "handle_device_auth",
    "handle_protocol_login",
    "handle_register",
    "handle_rt_auth",
    "handle_rt_refresh",
    "launch_cookie_browser_session",
]
