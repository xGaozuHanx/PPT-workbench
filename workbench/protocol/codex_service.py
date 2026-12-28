"""Pure-HTTP Codex CLI auth.json generation service (standard OAuth & legacy Agent Identity)."""
from __future__ import annotations

import base64
import json
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from adapters import codex_agent
from core.app_models import MailAccount

from .rt_auth import (
    RtRefreshError,
    authorize_rt_via_protocol,
    refresh_access_token_via_rt,
)


def _decode_jwt_payload(token: str) -> dict[str, Any]:
    raw = str(token or "").strip()
    parts = raw.split(".")
    if len(parts) != 3:
        return {}
    try:
        payload = parts[1]
        pad = 4 - (len(payload) % 4)
        if pad != 4:
            payload += "=" * pad
        obj = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8", errors="replace"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _safe_auth_filename(email: str) -> str:
    safe_prefix = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in str(email or "account"))
    return f"{safe_prefix}_auth.json"


def build_codex_oauth_auth_json(
    *,
    access_token: str,
    refresh_token: str,
    id_token: str = "",
    account_id: str = "",
    last_refresh: str = "",
) -> dict[str, Any]:
    """Build standard Codex CLI ``~/.codex/auth.json`` payload (``auth_mode: "chatgpt"``)."""
    at = str(access_token or "").strip()
    rt = str(refresh_token or "").strip()
    idt = str(id_token or "").strip()
    if not at:
        raise ValueError("缺少有效的 OAuth access_token，无法生成标准 Codex auth.json")
    if not rt:
        raise ValueError("缺少有效的 OAuth refresh_token，无法生成标准 Codex auth.json")

    acct_id = str(account_id or "").strip()
    if not acct_id:
        for tok in (at, idt):
            claims = _decode_jwt_payload(tok)
            auth_block = claims.get("https://api.openai.com/auth")
            if isinstance(auth_block, dict):
                cand = str(auth_block.get("chatgpt_account_id") or "").strip()
                if cand:
                    acct_id = cand
                    break

    refreshed_at = str(last_refresh or "").strip() or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": idt,
            "access_token": at,
            "refresh_token": rt,
            "account_id": acct_id,
        },
        "last_refresh": refreshed_at,
    }


def _extract_plan_and_account_id(
    access_token: str,
    id_token: str = "",
    fallback_account_id: str = "",
) -> tuple[str, str]:
    plan_type = ""
    account_id = ""
    for tok in (access_token, id_token):
        claims = _decode_jwt_payload(tok)
        auth_block = claims.get("https://api.openai.com/auth")
        if isinstance(auth_block, dict):
            if not account_id:
                account_id = str(auth_block.get("chatgpt_account_id") or "").strip()
            if not plan_type:
                plan_type = str(auth_block.get("chatgpt_plan_type") or "").strip()
    if not account_id:
        account_id = str(fallback_account_id or "").strip()
    return plan_type, account_id


def generate_codex_oauth_auth_for_account(
    account: MailAccount,
    session_payload: dict[str, Any] | None,
    *,
    proxy_url: str = "",
    auto_relogin: bool = True,
    stop_event: threading.Event | None = None,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Generate standard Codex CLI OAuth ``auth.json`` purely over HTTP.

    Strategy:
      1. If the account already has a saved OpenAI RT (``rt_...``), exchange it via
         ``refresh_access_token_via_rt`` to obtain fresh ``access_token``, ``id_token``,
         and the rotated ``refresh_token``.
      2. Otherwise (or if the saved RT returns ``invalid_grant``), run the pure-HTTP
         Codex CLI OAuth PKCE flow via ``authorize_rt_via_protocol``.
    """
    say = log or (lambda _m: None)
    email = str(getattr(account, "email", "") or "").strip()
    if not email:
        raise ValueError("账号缺少邮箱地址")

    sess = dict(session_payload or {})
    cur_rt = str(getattr(account, "openai_rt", "") or sess.get("openai_rt") or "").strip()

    access_token = ""
    refresh_token = ""
    id_token = ""
    token_exp = 0
    workspace_id = ""
    workspace_name = ""
    storage_state_json = ""
    refreshed_session: dict[str, Any] = {}
    rt_source = ""

    if cur_rt.startswith(("rt_", "rt.")):
        say("[Codex OAuth] 检测到已有 Refresh Token，正在纯 HTTP 刷新 OAuth Token 套件…")
        try:
            refreshed = refresh_access_token_via_rt(
                cur_rt,
                email=email,
                proxy_url=proxy_url,
                stop_event=stop_event,
                log=say,
            )
            access_token = str(refreshed.get("access_token") or "").strip()
            refresh_token = str(refreshed.get("refresh_token") or cur_rt).strip()
            id_token = str(refreshed.get("id_token") or "").strip()
            token_exp = int(refreshed.get("token_exp") or 0)
            rt_source = "rt_refresh"
        except RtRefreshError as exc:
            if not exc.invalid_grant:
                raise
            say(f"[Codex OAuth] 已有 RT 已失效（{exc}），自动切换纯 HTTP Codex OAuth PKCE 重新授权…")

    if not access_token or not refresh_token:
        say("[Codex OAuth] 正在通过纯 HTTP Codex OAuth PKCE 流程获取完整 Token 套件…")
        pkce_res = authorize_rt_via_protocol(
            account,
            sess,
            proxy_url=proxy_url,
            auto_relogin=auto_relogin,
            stop_event=stop_event,
            log=say,
        )
        refresh_token = str(pkce_res.get("refresh_token") or "").strip()
        access_token = str(pkce_res.get("oauth_access_token") or "").strip()
        id_token = str(pkce_res.get("id_token") or "").strip()
        workspace_id = str(pkce_res.get("workspace_id") or "").strip()
        workspace_name = str(pkce_res.get("workspace_name") or "").strip()
        storage_state_json = str(pkce_res.get("storage_state_json") or "")
        if isinstance(pkce_res.get("refreshed_session"), dict):
            refreshed_session = dict(pkce_res["refreshed_session"])
        rt_source = "pkce"

    fallback_acct_id = workspace_id
    if not fallback_acct_id:
        acct_info = sess.get("account_info")
        if isinstance(acct_info, dict):
            fallback_acct_id = str(acct_info.get("account_id") or "").strip()

    plan_type, account_id = _extract_plan_and_account_id(
        access_token,
        id_token,
        fallback_account_id=fallback_acct_id,
    )
    if not token_exp:
        claims = _decode_jwt_payload(access_token)
        try:
            token_exp = int(claims.get("exp") or 0)
        except (TypeError, ValueError):
            token_exp = 0

    auth_obj = build_codex_oauth_auth_json(
        access_token=access_token,
        refresh_token=refresh_token,
        id_token=id_token,
        account_id=account_id,
    )
    filename = _safe_auth_filename(email)
    content = json.dumps(auth_obj, indent=2, ensure_ascii=False) + "\n"
    return {
        "email": email,
        "filename": filename,
        "content": content,
        "auth": auth_obj,
        "auth_mode": "chatgpt",
        "account_id": account_id,
        "plan_type": plan_type or str(getattr(account, "account_type", "") or ""),
        "workspace_name": workspace_name,
        "agent_runtime_id": "",
        "rt_source": rt_source,
        "_persist": {
            "refresh_token": refresh_token,
            "access_token": access_token,
            "id_token": id_token,
            "token_exp": token_exp,
            "storage_state_json": storage_state_json,
            "refreshed_session": refreshed_session,
        },
    }


def generate_codex_auth_for_account(
    email: str,
    access_token: str,
    *,
    proxy_url: str = "",
    verify_task: bool = True,
    log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Legacy Codex Agent Identity auth.json generation (requires server-side agent_registry)."""
    token = str(access_token or "").strip()
    if not token:
        raise ValueError("缺少有效的 Access Token，请先执行纯 HTTP 协议登录刷新 Session")
    with tempfile.TemporaryDirectory(prefix="codex_auth_") as tmp_dir:
        out_path = str(Path(tmp_dir) / "auth.json")
        auth_obj = codex_agent.create_codex_agent_identity(
            access_token=token,
            output_path=out_path,
            verify_task=verify_task,
            proxy_url=proxy_url,
            log=log,
        )
    filename = _safe_auth_filename(email)
    content = json.dumps(auth_obj, indent=2, ensure_ascii=False) + "\n"
    identity = auth_obj.get("agent_identity") if isinstance(auth_obj, dict) else {}
    return {
        "email": email,
        "filename": filename,
        "content": content,
        "auth": auth_obj,
        "auth_mode": "agent_identity",
        "account_id": str((identity or {}).get("account_id") or ""),
        "agent_runtime_id": str((identity or {}).get("agent_runtime_id") or ""),
        "plan_type": str((identity or {}).get("plan_type") or ""),
    }
