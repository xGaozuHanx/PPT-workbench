"""TaskEngine handler for automated Team workspace invitation acceptance & post-join setup."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from .auth import handle_protocol_login
from .common import ExecutionContext, TaskHandler
from .security import handle_phone_verify, handle_protocol_mfa


def handle_team_join(ctx: ExecutionContext) -> dict[str, Any]:
    """Activate pending Team workspace membership, optionally auto-verifying phone & 2FA."""
    ws_id = str(ctx.cfg.get("workspace_id") or "").strip()
    ws_name = str(ctx.cfg.get("workspace_name") or "").strip()
    if not ws_id:
        raise ValueError("缺少目标 Team workspace_id")

    allow_relogin = bool(ctx.cfg.get("allow_relogin", True))
    auto_phone = bool(ctx.cfg.get("auto_phone_verify", False))
    auto_mfa = bool(ctx.cfg.get("auto_enable_mfa", False))
    phone_country = ctx.cfg.get("phone_country")

    def _probe_once(sess_dict: dict[str, Any]) -> dict[str, Any]:
        at = str(sess_dict.get("access_token") or "").strip()
        ss = str(sess_dict.get("storage_state_json") or "")
        return ctx.with_proxy(
            lambda proxy_url: ctx.deps.activate_team_workspace_for_member(
                at,
                ws_id,
                proxy_url=proxy_url,
                storage_state_json=ss,
            )
        )

    ctx.log(f"[Team入空间] 尝试用现有 Session 激活加入 {ws_name or ws_id[:8]}…")
    sess_now = dict(ctx.session or {})
    res = _probe_once(sess_now)
    method = "session_v4"

    if res.get("refreshed_access_token"):
        sess_now["access_token"] = res["refreshed_access_token"]
        ctx.accounts.upsert_session(ctx.email, {"access_token": res["refreshed_access_token"]}, merge=True)

    if not res.get("joined") and allow_relogin:
        ctx.log(
            f"[Team入空间] 现有 Session 未直接入队（http={res.get('http_status')} {res.get('error') or ''}），"
            "自动执行纯 HTTP 协议重登刷新授权…"
        )
        relogin_ctx = replace(ctx, cfg={**ctx.cfg, "force_relogin": True, "allow_cookie_refresh": False})
        handle_protocol_login(relogin_ctx)
        fresh_sess = ctx.accounts.get_session(ctx.email) or {}
        sess_now = dict(fresh_sess)
        res = _probe_once(sess_now)
        method = "protocol_relogin_v4"

    if not res.get("joined"):
        raise RuntimeError(
            f"未能激活进入工作空间 {ws_name or ws_id[:8]}（http={res.get('http_status')} {res.get('error') or 'unknown'}）"
        )

    eff_ws_name = str(res.get("workspace_name") or ws_name or "MyTeam").strip()
    role = str(res.get("role") or "standard-user").strip()
    sess_patch: dict[str, Any] = {"team_role": "member"}
    if int(res.get("openai_created_ts") or 0) > 0:
        sess_patch["openai_created_ts"] = int(res["openai_created_ts"])
    ctx.accounts.upsert_session(ctx.email, sess_patch, merge=True)
    ctx.accounts.update_account_fields(
        ctx.email,
        account_type="team",
        last_activity=f"已加入 Team 工作空间 {eff_ws_name}",
    )
    ctx.log(f"[Team入空间] 已成功加入 {eff_ws_name}（角色={role}，方式={method}）")

    # Optional post-join steps (each runs independently and records status in summary)
    notes: list[str] = [f"已加入 {eff_ws_name}"]
    phone_outcome = ""
    mfa_outcome = ""

    if auto_phone:
        fresh_acc = ctx.accounts.get_account(ctx.email) or ctx.account
        if str(getattr(fresh_acc, "auth_phone_number", "") or "").strip():
            phone_outcome = "already_bound"
            notes.append("手机已绑")
        else:
            ctx.log("[Team入空间] 开始入队后自动手机接码…")
            try:
                p_cfg: dict[str, Any] = {"max_attempts": 5, "sms_timeout": 90}
                if phone_country not in (None, "", 0, "0"):
                    p_cfg["country"] = int(phone_country)
                p_res = handle_phone_verify(
                    replace(
                        ctx,
                        cfg={**ctx.cfg, **p_cfg},
                        account=fresh_acc,
                        session=ctx.accounts.get_session(ctx.email) or {},
                    )
                )
                phone_outcome = str(p_res.get("phone_number") or p_res.get("phone_status") or "ok")
                notes.append(f"接码:{phone_outcome}")
            except Exception as exc:
                phone_outcome = f"fail:{str(exc)[:80]}"
                ctx.log(f"[Team入空间] 入队后自动接码失败（不影响已入空间）：{exc}")
                notes.append("接码失败")

    if auto_mfa:
        fresh_acc = ctx.accounts.get_account(ctx.email) or ctx.account
        if str(getattr(fresh_acc, "openai_totp_secret", "") or "").strip() or getattr(fresh_acc, "openai_mfa_enabled", False):
            mfa_outcome = "already_enabled"
            notes.append("2FA已开")
        else:
            ctx.log("[Team入空间] 开始入队后纯 HTTP 自动开通 2FA…")
            try:
                handle_protocol_mfa(
                    replace(
                        ctx,
                        cfg={**ctx.cfg, "force": False, "refresh_session_after_enable": True},
                        account=fresh_acc,
                        session=ctx.accounts.get_session(ctx.email) or {},
                    )
                )
                mfa_outcome = "enabled"
                notes.append("2FA已开通")
            except Exception as exc:
                mfa_outcome = f"fail:{str(exc)[:80]}"
                ctx.log(f"[Team入空间] 入队后自动开 2FA 失败（不影响已入空间）：{exc}")
                notes.append("2FA失败")

    return {
        "joined": True,
        "workspace_id": ws_id,
        "workspace_name": eff_ws_name,
        "role": role,
        "method": method,
        "phone_outcome": phone_outcome,
        "mfa_outcome": mfa_outcome,
        "message": " / ".join(notes),
    }


TEAM_PULL_HANDLERS: dict[str, TaskHandler] = {
    "team_join": handle_team_join,
}

__all__ = ["TEAM_PULL_HANDLERS", "handle_team_join"]
