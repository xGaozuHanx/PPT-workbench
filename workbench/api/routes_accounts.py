"""Core accounts listing, batch actions, interactive launch, TOTP, and detail routes.

Sub-routers mounted before wildcard ``/accounts/{email}`` endpoints:
  - ``routes_accounts_io``: import, split preview, export, Codex auth ZIP
  - ``routes_accounts_sync``: team seat stats, invite revoke, plan expiry sync, promo probe
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from adapters.token_checker import (  # noqa: F401
    build_token_check_session,
    check_v4_campaigns,
    fetch_team_workspace_seat_stats,
    revoke_team_workspace_invites,
)
from core.totp_2fa import generate_totp, normalize_totp_secret
from workbench.protocol import (  # noqa: F401
    check_promo_for_account,
    generate_codex_auth_for_account,
    generate_codex_oauth_auth_for_account,
    normalize_device_user_code,
)
from workbench.protocol.rt_auth import RtRefreshError, refresh_access_token_via_rt  # noqa: F401

from .context import WorkbenchRuntime
from .routes_accounts_io import (
    export_accounts,
    export_codex_auth,
    export_codex_auth_zip,
    get_export_formats,
    import_accounts,
    import_sessions,
    router as _io_router,
    split_preview,
)
from .routes_accounts_sync import (
    _apply_subscription_expiry_onto_workspaces,
    _close_http_sess_safely,
    _fetch_live_v4_with_rt_fallback,
    _probe_workspace_subscription_light,
    probe_account_promo,
    refresh_team_seat_stats,
    revoke_team_invites,
    router as _sync_router,
    sync_accounts_plan_expiry,
)
from .schemas import (
    AccountPatchRequest,
    BatchEmailsRequest,
    BatchGroupRequest,
    BatchNotesRequest,
    DeviceCodeAuthRequest,
    InteractiveLaunchRequest,
    RebindAccountRequest,
)

router = APIRouter(prefix="/api", tags=["accounts"])


def _rt(request: Request) -> WorkbenchRuntime:
    return request.app.state.runtime


@router.get("/accounts")
def list_accounts(
    request: Request,
    group: str = Query(""),
    account_type: str = Query(""),
    stage: str = Query(""),
    rt: str = Query(""),
    mfa: str = Query(""),
    phone: str = Query(""),
    iq: str = Query(""),
    promo: str = Query(""),
    time_range: str = Query(""),
    search: str = Query(""),
    sort_by: str = Query("updated_at"),
    sort_dir: str = Query("desc"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=1000),
):
    return _rt(request).accounts.query_accounts(
        group=group,
        account_type=account_type,
        stage=stage,
        rt_filter=rt,
        mfa_filter=mfa,
        phone_filter=phone,
        iq_filter=iq,
        promo_filter=promo,
        time_filter=time_range,
        search=search,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )


@router.get("/accounts/emails")
def list_matching_emails(
    request: Request,
    group: str = Query(""),
    account_type: str = Query(""),
    stage: str = Query(""),
    rt: str = Query(""),
    mfa: str = Query(""),
    phone: str = Query(""),
    iq: str = Query(""),
    promo: str = Query(""),
    time_range: str = Query(""),
    search: str = Query(""),
    sort_by: str = Query("updated_at"),
    sort_dir: str = Query("desc"),
    limit: int = Query(10000, ge=1, le=20000),
):
    return _rt(request).accounts.list_matching_emails(
        group=group,
        account_type=account_type,
        stage=stage,
        rt_filter=rt,
        mfa_filter=mfa,
        phone_filter=phone,
        iq_filter=iq,
        promo_filter=promo,
        time_filter=time_range,
        search=search,
        sort_by=sort_by,
        sort_dir=sort_dir,
        limit=limit,
    )


@router.post("/accounts/batch-delete")
def batch_delete(request: Request, body: BatchEmailsRequest):
    rt = _rt(request)
    deleted = rt.accounts.delete_accounts(body.emails)
    rt.bus.emit_log(f"已删除 {deleted} 个账号")
    rt.bus.publish("accounts_changed", {"deleted": deleted})
    return {"deleted": deleted}


@router.post("/accounts/batch-group")
def batch_group(request: Request, body: BatchGroupRequest):
    rt = _rt(request)
    updated = rt.accounts.set_group_bulk(body.emails, body.group)
    rt.bus.publish("accounts_changed", {"updated": updated, "group": body.group})
    return {"updated": updated, "group": body.group}


@router.post("/accounts/batch-notes")
def batch_notes(request: Request, body: BatchNotesRequest):
    rt = _rt(request)
    updated = rt.accounts.set_notes_bulk(body.emails, body.notes, append=body.append)
    rt.bus.publish("accounts_changed", {"updated": updated})
    return {"updated": updated, "notes": body.notes}


@router.post("/accounts/{email:path}/web-login")
def start_web_login(request: Request, email: str, body: InteractiveLaunchRequest):
    try:
        return _rt(request).engine.launch_interactive(
            "web_login",
            email,
            local_proxy=body.local_proxy,
            dynamic_proxy=body.dynamic_proxy,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/accounts/{email:path}/cookie-login")
def start_cookie_login(request: Request, email: str, body: InteractiveLaunchRequest):
    try:
        return _rt(request).engine.launch_interactive(
            "cookie_login",
            email,
            local_proxy=body.local_proxy,
            dynamic_proxy=body.dynamic_proxy,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/accounts/{email:path}/rebind")
def start_account_rebind(request: Request, email: str, body: RebindAccountRequest):
    rt = _rt(request)
    if rt.accounts.get_account(email) is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    try:
        return rt.engine.submit_task(
            "rebind",
            [email],
            config={
                "new_email": body.new_email.strip(),
                "local_proxy": body.local_proxy,
                "dynamic_proxy": body.dynamic_proxy,
                "use_proxy_pool": body.use_proxy_pool,
                "rename_account": body.rename_account,
                "concurrency": 1,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/accounts/{email:path}/device-auth")
def start_device_code_auth(request: Request, email: str, body: DeviceCodeAuthRequest):
    rt = _rt(request)
    if rt.accounts.get_account(email) is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    try:
        dashed_code, _ = normalize_device_user_code(body.user_code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        return rt.engine.submit_task(
            "device_auth",
            [email],
            config={
                "user_code": dashed_code,
                "client": body.client,
                "local_proxy": body.local_proxy,
                "dynamic_proxy": body.dynamic_proxy,
                "use_proxy_pool": body.use_proxy_pool,
                "auto_relogin": body.auto_relogin,
                "auto_enable_setting": body.auto_enable_setting,
                "use_browser": body.use_browser,
                "allow_browser_fallback": body.allow_browser_fallback,
                "headless": body.headless,
                "concurrency": 1,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/accounts/{email:path}/totp")
def get_account_live_totp(request: Request, email: str):
    acct = _rt(request).accounts.get_account(email)
    if acct is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    raw_secret = str(acct.openai_totp_secret or "").strip()
    if not raw_secret:
        raise HTTPException(status_code=400, detail="该账号尚未保存 TOTP 2FA 密钥")
    try:
        secret = normalize_totp_secret(raw_secret)
        code, remaining = generate_totp(secret)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"TOTP 密钥无效: {exc}") from exc
    return {"email": acct.email, "code": code, "remaining": remaining}


# Mount specific/static sub-routes BEFORE wildcard `/accounts/{email}` endpoints.
router.include_router(_io_router)
router.include_router(_sync_router)


@router.get("/accounts/{email:path}")
def get_account_detail(request: Request, email: str, reveal: bool = Query(False)):
    detail = _rt(request).accounts.get_account_detail(email, include_secrets=reveal)
    if detail is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    return detail


@router.patch("/accounts/{email:path}")
def patch_account(request: Request, email: str, body: AccountPatchRequest):
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="没有要更新的字段")
    ok = _rt(request).accounts.update_account_fields(email, **updates)
    if not ok:
        raise HTTPException(status_code=404, detail="账号不存在")
    _rt(request).bus.publish("account_updated", {"email": email})
    return _rt(request).accounts.get_account_detail(email)
