"""Security task handlers: MFA enable/rotate, device logout, phone verify, password update, rebind."""
from __future__ import annotations

from dataclasses import replace
import queue
import secrets
import time
from typing import Any

from core.task_control import TaskCancelledError, check_task_cancelled
from engines.protocol_login_core import ProtocolLoginCancelled

from .common import ExecutionContext, TaskHandler


def _run_mfa_flow(ctx: ExecutionContext, *, rotate: bool = False) -> dict[str, Any]:
    """Unified protocol TOTP MFA flow supporting both initial enable and forced rotation."""
    if not rotate and not ctx.cfg.get("force") and str(ctx.account.openai_totp_secret or "").strip():
        ctx.accounts.update_account_fields(ctx.email, openai_mfa_enabled=True, status="MFA已有")
        return {"mfa_status": "already_enabled", "message": "已有保存的 2FA 密钥，已跳过"}

    def _do_mfa() -> dict[str, Any]:
        call_kwargs: dict[str, Any] = {
            "account": ctx.account,
            "access_token": str(ctx.session.get("access_token") or ""),
            "storage_state_json": str(ctx.session.get("storage_state_json") or ""),
            "log": ctx.log,
            "stop_event": ctx.stop_event,
            "allow_protocol_relogin": True,
            "refresh_session_after_enable": bool(ctx.cfg.get("refresh_session_after_enable", True)),
        }
        if rotate:
            call_kwargs["force_rotate"] = True

        res = ctx.with_proxy(
            lambda proxy_url: ctx.deps.enable_totp_mfa_via_protocol(
                proxy_url=proxy_url,
                **call_kwargs,
            )
        )
        refreshed_after_mfa = bool(res.get("session_refreshed_after_mfa"))

        if rotate:
            mfa_st: Any = str(res.get("mfa_status") or "rotated")
            mfa_enabled: Any = True
            updates: dict[str, Any] = {
                "openai_mfa_enabled": True,
                "openai_mfa_method": str(res.get("mfa_method") or "authenticator"),
                "status": "已重绑2FA" if mfa_st == "rotated" else "MFA已开通",
                "last_activity": (
                    "已修改/换绑 2FA 并刷新 Session" if refreshed_after_mfa else "已修改/换绑 2FA"
                ),
            }
            message = (
                "2FA 换绑成功（旧密钥已作废，已刷新 Session）"
                if mfa_st == "rotated" and refreshed_after_mfa
                else "2FA 换绑成功（旧密钥已作废）"
                if mfa_st == "rotated"
                else "2FA 开通成功（原未绑定）"
            )
        else:
            mfa_st = res.get("mfa_status")
            mfa_enabled = res.get("mfa_enabled")
            updates = {
                "openai_mfa_enabled": bool(mfa_enabled),
                "status": "MFA已开通" if mfa_st == "enabled" else "MFA已有",
                "last_activity": (
                    "纯 HTTP 协议开通 2FA 并已刷新 MFA Session"
                    if refreshed_after_mfa
                    else "纯 HTTP 协议开通 2FA"
                ),
            }
            if res.get("mfa_method") and res.get("mfa_method") != "existing":
                updates["openai_mfa_method"] = str(res["mfa_method"])
            message = (
                "纯 HTTP 2FA 开通成功（已自动刷新 MFA Session）"
                if mfa_st == "enabled" and refreshed_after_mfa
                else "纯 HTTP 2FA 开通成功"
                if mfa_st == "enabled"
                else "账号已开启 MFA"
            )

        if res.get("totp_secret"):
            updates["openai_totp_secret"] = str(res["totp_secret"])

        sess_patch = {
            k: res[k]
            for k in ("access_token", "session_json", "storage_state_json")
            if res.get(k)
        }
        if sess_patch:
            if sess_patch.get("access_token"):
                ctx.deps.apply_access_token_account_info(ctx.account, sess_patch)
                updates["account_type"] = ctx.account.account_type
            ctx.accounts.upsert_session(ctx.email, sess_patch, merge=True)

        ctx.accounts.update_account_fields(ctx.email, **updates)
        return {
            "mfa_status": mfa_st,
            "mfa_enabled": mfa_enabled,
            "session_refreshed_after_mfa": refreshed_after_mfa,
            "message": message,
        }

    return ctx.with_mailbox_guard(_do_mfa)


def handle_protocol_mfa(ctx: ExecutionContext) -> dict[str, Any]:
    """Enable TOTP 2FA via pure HTTP protocol."""
    return _run_mfa_flow(ctx, rotate=False)


def handle_rotate_mfa(ctx: ExecutionContext) -> dict[str, Any]:
    """Force-rotate TOTP 2FA secret via pure HTTP protocol."""
    return _run_mfa_flow(ctx, rotate=True)


def handle_logout_devices(ctx: ExecutionContext) -> dict[str, Any]:
    """Log out other/all devices via pure HTTP and sync local session state."""
    mode = str(ctx.cfg.get("mode") or "others").strip().lower()
    relogin_after = bool(ctx.cfg.get("relogin_after", True))

    def _do_logout_devices() -> dict[str, Any]:
        res = ctx.with_proxy(
            lambda proxy_url: ctx.deps.logout_devices_via_protocol(
                account=ctx.account,
                access_token=str(ctx.session.get("access_token") or ""),
                storage_state_json=str(ctx.session.get("storage_state_json") or ""),
                proxy_url=proxy_url,
                mode=mode,
                relogin_after=relogin_after,
                allow_protocol_relogin=True,
                stop_event=ctx.stop_event,
                log=ctx.log,
            )
        )
        sess_patch = {
            k: res[k]
            for k in ("access_token", "session_json", "storage_state_json")
            if res.get(k)
        }
        if sess_patch:
            if sess_patch.get("access_token"):
                ctx.deps.apply_access_token_account_info(ctx.account, sess_patch)
            ctx.accounts.upsert_session(ctx.email, sess_patch, merge=True)
        elif mode == "all" and not res.get("relogged_in"):
            ctx.engine._clear_session_fields(
                ctx.email,
                ("access_token", "token_exp", "session_json", "storage_state_json"),
            )
        ctx.accounts.update_account_fields(
            ctx.email,
            account_type=ctx.account.account_type,
            last_activity=str(res.get("message") or "已踢出设备"),
        )
        return res

    return ctx.with_mailbox_guard(_do_logout_devices)


def handle_phone_verify(ctx: ExecutionContext) -> dict[str, Any]:
    """Run HeroSMS-backed protocol phone verification when required by OpenAI."""
    raw_country = ctx.cfg.get("country")
    try:
        parsed_country = int(raw_country) if raw_country not in (None, "") else 0
    except (TypeError, ValueError):
        parsed_country = 0
    eff_country = parsed_country if parsed_country > 0 else None
    max_attempts = int(ctx.cfg.get("max_attempts") or 5)
    sms_timeout = int(ctx.cfg.get("sms_timeout") or 90)
    allow_relogin = bool(ctx.cfg.get("allow_protocol_relogin", True))

    def _do_phone_verify() -> dict[str, Any]:
        phone_provider = ctx.deps.build_hero_sms_provider_from_settings(ctx.all_settings, log=ctx.log)
        res = ctx.with_proxy(
            lambda proxy_url: ctx.deps.verify_phone_via_protocol(
                account=ctx.account,
                storage_state_json=str(ctx.session.get("storage_state_json") or ""),
                proxy_url=proxy_url,
                phone_provider=phone_provider,
                country=eff_country,
                max_attempts=max_attempts,
                sms_timeout=sms_timeout,
                allow_protocol_relogin=allow_relogin,
                stop_event=ctx.stop_event,
                log=ctx.log,
            )
        )
        sess_patch: dict[str, Any] = {}
        if isinstance(res.get("refreshed_session"), dict) and res["refreshed_session"]:
            sess_patch.update(res["refreshed_session"])
        if res.get("storage_state_json"):
            sess_patch["storage_state_json"] = res["storage_state_json"]
        if sess_patch:
            if sess_patch.get("access_token"):
                ctx.deps.apply_access_token_account_info(ctx.account, sess_patch)
            ctx.accounts.upsert_session(ctx.email, sess_patch, merge=True)
        upd: dict[str, Any] = {
            "account_type": ctx.account.account_type,
            "last_activity": str(res.get("message") or "手机号接码完成"),
        }
        if res.get("phone_number"):
            upd["auth_phone_number"] = str(res["phone_number"])
        ctx.accounts.update_account_fields(ctx.email, **upd)
        return res

    return ctx.with_mailbox_guard(_do_phone_verify)


def generate_strong_password(length: int = 16) -> str:
    """Generate a cryptographically strong password meeting OpenAI complexity rules."""
    target_len = max(12, int(length or 16))
    lowercase = "abcdefghijkmnopqrstuvwxyz"
    uppercase = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    digits = "23456789"
    specials = "!@#$%^&*"
    chars = [
        secrets.choice(lowercase),
        secrets.choice(uppercase),
        secrets.choice(digits),
        secrets.choice(specials),
    ]
    alphabet = lowercase + uppercase + digits + specials
    chars.extend(secrets.choice(alphabet) for _ in range(target_len - len(chars)))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _can_receive_email_otp(account: Any) -> bool:
    """Return True if the account has any configured mailbox OTP channel."""
    if str(getattr(account, "mail_api_url", "") or "").strip():
        return True
    if str(getattr(account, "refresh_token", "") or "").strip() and str(getattr(account, "client_id", "") or "").strip():
        return True
    if str(getattr(account, "password", "") or "").strip():
        return True
    return False


def handle_password_update(ctx: ExecutionContext) -> dict[str, Any]:
    """Set or update OpenAI account password (pure-HTTP email OTP first, browser fallback)."""
    new_pw = str(ctx.cfg.get("new_password") or "").strip()
    auto_generated = False
    if not new_pw and ctx.cfg_bool("auto_generate", True):
        new_pw = generate_strong_password(16)
        auto_generated = True
        ctx.log("[改密] 未提供新密码，已自动生成 16 位随机强密码")
    if len(new_pw) < 12:
        raise ValueError("新密码至少 12 位")

    prefer_protocol = ctx.cfg_bool("prefer_protocol", True) and not ctx.cfg_bool("force_browser", False)
    allow_browser_fallback = ctx.cfg_bool("allow_browser_fallback", True)
    enable_mfa = ctx.cfg_bool("enable_mfa", False)
    has_otp_source = _can_receive_email_otp(ctx.account)

    res: dict[str, Any] | None = None
    protocol_err: Exception | None = None

    if prefer_protocol and has_otp_source:
        def _do_protocol_pw() -> dict[str, Any]:
            return ctx.with_proxy(
                lambda proxy_url: ctx.deps.set_password_via_protocol(
                    ctx.account,
                    new_password=new_pw,
                    proxy_url=proxy_url,
                    stop_event=ctx.stop_event,
                    log=ctx.log,
                )
            )

        try:
            res = ctx.with_mailbox_guard(_do_protocol_pw)
        except (TaskCancelledError, ProtocolLoginCancelled):
            raise
        except Exception as exc:
            protocol_err = exc
            if not allow_browser_fallback:
                raise
            ctx.log(f"[改密] 纯 HTTP 改密未通过（{str(exc)[:140]}），自动回退浏览器改密流程…")

    if res is None:
        if protocol_err is None and not has_otp_source and prefer_protocol:
            ctx.log("[改密] 账号未配置可用邮箱收码渠道，使用浏览器改密流程…")
        if ctx.pool_lease is not None:
            ctx.pool_lease.switch_to("browser")
        lp, dp = ctx.resolve_browser_proxies()
        res = ctx.deps.run_browser_password_update(
            ctx.account,
            str(ctx.session.get("storage_state_json") or ""),
            new_password=new_pw,
            current_password=str(ctx.cfg.get("current_password") or ctx.account.openai_password or ""),
            enable_mfa=enable_mfa,
            local_proxy=lp,
            dynamic_proxy=dp,
            headless=bool(ctx.cfg.get("headless", True)),
            stop_event=ctx.stop_event,
            log=ctx.log,
        )

    method = str(res.get("method") or "browser")
    if res.get("password_status") == "updated":
        ctx.account.openai_password = new_pw
        via_proto = method == "protocol_otp_reset"
        activity = (
            "已纯 HTTP 自动生成强密码并设置"
            if (via_proto and auto_generated)
            else "已纯 HTTP 更新 GPT 密码"
            if via_proto
            else "已自动生成强密码并更新"
            if auto_generated
            else "已更新 GPT 密码"
        )
        ctx.accounts.update_account_fields(
            ctx.email,
            openai_password=new_pw,
            status="GPT密码已设置",
            last_activity=activity,
        )
    if res.get("storage_state_json"):
        ctx.accounts.upsert_session(ctx.email, {"storage_state_json": res["storage_state_json"]}, merge=True)

    mfa_note = ""
    if (
        method == "protocol_otp_reset"
        and res.get("password_status") == "updated"
        and enable_mfa
        and not str(getattr(ctx.account, "openai_totp_secret", "") or "").strip()
    ):
        ctx.log("[改密] 已纯 HTTP 设完密码，按配置继续纯 HTTP 开通 2FA…")
        fresh_acc = ctx.accounts.get_account(ctx.email) or ctx.account
        mfa_res = handle_protocol_mfa(
            replace(
                ctx,
                cfg={**ctx.cfg, "force": False, "refresh_session_after_enable": True},
                account=fresh_acc,
                session=ctx.accounts.get_session(ctx.email) or {},
            )
        )
        if mfa_res.get("mfa_enabled") or mfa_res.get("mfa_status") in ("enabled", "already_enabled"):
            mfa_note = " + 2FA已开通"

    suffix = "（已自动生成 16 位强密码）" if (auto_generated and res.get("password_status") == "updated") else ""
    via_label = "（纯 HTTP）" if (method == "protocol_otp_reset" and res.get("password_status") == "updated") else ""
    return {
        **res,
        "auto_generated": auto_generated,
        "message": f"密码更新状态: {res.get('password_status')}{via_label}{suffix}{mfa_note}",
    }


def handle_rebind(ctx: ExecutionContext) -> dict[str, Any]:
    """Run official email rebind flow with interactive manual OTP submission."""
    email_map = ctx.cfg.get("email_map") if isinstance(ctx.cfg.get("email_map"), dict) else {}
    new_email = str(ctx.cfg.get("new_email") or email_map.get(ctx.email) or "").strip()
    if not new_email or "@" not in new_email:
        raise ValueError("请提供有效的新邮箱地址")
    if new_email.lower() == ctx.email.lower():
        raise ValueError("新邮箱不能与原邮箱相同")

    code_timeout = max(30, min(600, int(ctx.cfg.get("code_timeout") or 180)))

    def _manual_code_provider(target_email: str) -> str:
        q: queue.Queue[str] = queue.Queue()
        payload = {
            "task_id": ctx.task_id,
            "email": ctx.email,
            "target_email": target_email,
            "prompt": f"请输入发往 {target_email} 的 6 位官方换绑验证码",
        }
        with ctx.engine._guard:
            ctx.engine._code_queues[ctx.task_id] = q
            ctx.engine._pending_codes[ctx.task_id] = payload
        ctx.tasks.update_task_item(ctx.task_id, ctx.email, stage="等待输入验证码")
        ctx.bus.emit_log(
            f"已向 {target_email} 发送换绑验证码，请在页面弹出的输入框提交 6 位验证码（超时 {code_timeout}s）",
            email=ctx.email,
            task_id=ctx.task_id,
        )
        ctx.bus.publish("code_required", payload)
        deadline = time.monotonic() + code_timeout
        try:
            while time.monotonic() < deadline:
                check_task_cancelled(ctx.stop_event)
                try:
                    return q.get(timeout=0.4)
                except queue.Empty:
                    continue
            raise TimeoutError(f"等待 {target_email} 换绑验证码超时（{code_timeout}s）")
        finally:
            with ctx.engine._guard:
                ctx.engine._code_queues.pop(ctx.task_id, None)
                ctx.engine._pending_codes.pop(ctx.task_id, None)

    def _stage_cb(code_name: str, stage_msg: str) -> None:
        stage_label = str(stage_msg or code_name)[:40]
        ctx.tasks.update_task_item(ctx.task_id, ctx.email, stage=stage_label)
        ctx.bus.publish(
            "task_item",
            {"task_id": ctx.task_id, "email": ctx.email, "status": "running", "stage": stage_label},
        )
        ctx.log(f"[换绑阶段] {stage_msg or code_name}")

    def _do_rebind() -> dict[str, Any]:
        res = ctx.with_proxy(
            lambda proxy_url: ctx.deps.run_protocol_rebind(
                ctx.account,
                ctx.session,
                new_email=new_email,
                proxy_url=proxy_url,
                stop_event=ctx.stop_event,
                log=ctx.log,
                manual_code_provider=_manual_code_provider,
                stage_callback=_stage_cb,
            )
        )
        ctx.settings.upsert_rebind_requests(
            {
                ctx.email: {
                    "old_email": ctx.email,
                    "new_email": new_email,
                    "official_verified": bool(res.get("official_verified")),
                    "confirmation": str(res.get("confirmation") or ""),
                    "session_email": str(res.get("session_email") or ""),
                    "eligibility_type": str(res.get("eligibility_type") or ""),
                }
            }
        )
        sess_upd = res.get("session_update")
        if isinstance(sess_upd, dict) and sess_upd:
            ctx.accounts.upsert_session(ctx.email, sess_upd, merge=True)
        verified = bool(res.get("official_verified"))
        if verified and bool(ctx.cfg.get("rename_account", True)):
            ctx.accounts.rename_account_email(
                ctx.email,
                new_email,
                status="邮箱已换绑",
                last_activity=f"官方换绑: {ctx.email} -> {new_email}",
            )
            ctx.bus.publish(
                "accounts_changed",
                {"rebound": True, "old_email": ctx.email, "new_email": new_email},
            )
            return {**res, "message": f"官方换绑完成，账号已更新为 {new_email}"}
        ctx.accounts.update_account_fields(
            ctx.email,
            status="邮箱已换绑" if verified else "换绑已提交",
            last_activity=f"官方换绑 -> {new_email}",
        )
        return {**res, "message": f"官方换绑已提交 ({ctx.email} -> {new_email})"}

    return ctx.with_mailbox_guard(_do_rebind)


SECURITY_HANDLERS: dict[str, TaskHandler] = {
    "protocol_mfa": handle_protocol_mfa,
    "rotate_mfa": handle_rotate_mfa,
    "logout_devices": handle_logout_devices,
    "phone_verify": handle_phone_verify,
    "password_update": handle_password_update,
    "rebind": handle_rebind,
}

__all__ = [
    "SECURITY_HANDLERS",
    "_run_mfa_flow",
    "generate_strong_password",
    "handle_logout_devices",
    "handle_password_update",
    "handle_phone_verify",
    "handle_protocol_mfa",
    "handle_rebind",
    "handle_rotate_mfa",
]
