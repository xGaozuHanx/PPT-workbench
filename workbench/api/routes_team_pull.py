"""Team Pull Center API routes: owner dashboard, clean US IP billing browser, batch invite & auto-join."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from workbench.protocol.team_pull import (
    pick_clean_us_proxy_for_browser,
    remove_team_workspace_member,
    send_team_workspace_invites,
)
from workbench.services.team_pull_billing_service import (
    TeamBillingError,
    bind_owner_card_service,
    expand_owner_seats_service,
    get_full_job_manager,
    get_owner_billing_cards,
    list_saved_payment_cards_masked,
    preview_owner_seats_service,
    remove_owner_card_service,
    resolve_card_payload,
)
from workbench.services.account_sync_service import (
    AccountSyncError,
    AccountSyncService,
    _close_http_sess_safely,
    _fetch_live_v4_with_rt_fallback,
)

from .context import WorkbenchRuntime

router = APIRouter(prefix="/api/team-pull", tags=["team-pull"])


def _rt(request: Request) -> WorkbenchRuntime:
    return request.app.state.runtime


def _resolve_owner_context(rt: WorkbenchRuntime, owner_email: str) -> tuple[Any, dict[str, Any], str, str, str, str, Any]:
    """Fetch live v4 + active workspace_id for an owner account (with automatic RT fallback)."""
    acct = rt.accounts.get_account(owner_email)
    if acct is None:
        raise HTTPException(status_code=404, detail=f"母号不存在: {owner_email}")
    sess_data = rt.accounts.get_session(owner_email) or {}
    if not str(sess_data.get("access_token") or "").strip() and not str(acct.openai_rt or "").strip():
        raise HTTPException(status_code=400, detail="母号缺少 Access Token 且无 RT，请先执行协议登录")
    proxy_url = rt.proxies.local_proxy("")
    access_token, storage_state, v4, http_sess, _rt_patch = _fetch_live_v4_with_rt_fallback(
        rt, acct, sess_data, proxy_url, auto_rt_refresh=True
    )
    if v4.get("status") != "ok":
        _close_http_sess_safely(http_sess)
        raise HTTPException(
            status_code=401 if v4.get("http_status") == 401 else 502,
            detail=f"拉取母号工作区信息失败（{v4.get('error') or 'unknown'}），请先协议登录",
        )
    team_workspaces = list(v4.get("team_workspaces") or [])
    ws0 = next((w for w in team_workspaces if isinstance(w, dict) and w.get("account_id")), None)
    if not ws0:
        _close_http_sess_safely(http_sess)
        raise HTTPException(status_code=400, detail="该母号未检测到有效的 Team 工作区（可能已到期）")
    team_role = str(v4.get("team_role") or "").strip().lower()
    if team_role not in ("primary_owner", "co_owner", "owner", "admin"):
        _close_http_sess_safely(http_sess)
        raise HTTPException(status_code=403, detail="仅 Team 母号或管理员可执行邀请与成员管理")
    ws_id = str(ws0.get("account_id") or "")
    ws_name = str(ws0.get("name") or "MyTeam")
    return acct, sess_data, access_token, storage_state, ws_id, ws_name, http_sess


class OpenBillingBrowserRequest(BaseModel):
    sample_count: int = Field(default=8, ge=2, le=12)
    sticky_minutes: int = Field(default=30, ge=5, le=120)
    fallback_local: bool = False


class InviteAndJoinRequest(BaseModel):
    emails: list[str] = Field(default_factory=list, max_length=200)
    role: str = Field(default="standard-user", max_length=32)
    resend_emails: bool = True
    auto_join: bool = True
    auto_phone_verify: bool = False
    auto_enable_mfa: bool = False
    phone_country: int | None = Field(default=73, ge=0, le=500)
    concurrency: int = Field(default=3, ge=1, le=8)


class JoinPendingRequest(BaseModel):
    emails: list[str] = Field(default_factory=list, max_length=200)
    auto_phone_verify: bool = False
    auto_enable_mfa: bool = False
    phone_country: int | None = Field(default=73, ge=0, le=500)
    concurrency: int = Field(default=3, ge=1, le=8)


class KickMemberRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=128)
    member_email: str = ""


class BillingAddressPayload(BaseModel):
    name: str = ""
    country: str = "US"
    line1: str = ""
    city: str = ""
    state: str = ""
    postal_code: str = ""


class BindOwnerCardRequest(BaseModel):
    card_line: str = ""
    saved_card_id: str = ""
    billing_address: BillingAddressPayload | None = None
    set_default: bool = True
    use_clean_us_ip: bool = True
    sample_count: int = Field(default=6, ge=2, le=12)
    sticky_minutes: int = Field(default=30, ge=5, le=120)
    fallback_local: bool = False


class RemoveOwnerCardRequest(BaseModel):
    pm_id: str = Field(min_length=3, max_length=128)
    restore_default_pm_id: str = ""


class SeatExpansionPreviewRequest(BaseModel):
    mode: str = Field(default="add_premium", max_length=32)
    seat_delta: int = Field(default=1, ge=1, le=200)


class SeatExpansionCommitRequest(BaseModel):
    mode: str = Field(default="add_premium", max_length=32)
    seat_delta: int = Field(default=1, ge=1, le=200)
    expected_card_last4: str = ""
    max_charge_usd: float | None = Field(default=None, ge=0.0, le=50000.0)


class FullPullAutomationRequest(BaseModel):
    card_line: str = ""
    saved_card_id: str = ""
    billing_address: BillingAddressPayload | None = None
    use_clean_us_ip: bool = True
    sample_count: int = Field(default=6, ge=2, le=12)
    sticky_minutes: int = Field(default=30, ge=5, le=120)
    fallback_local: bool = False
    expand_seats: bool = True
    seat_mode: str = Field(default="add_premium", max_length=32)
    seat_delta: int = Field(default=0, ge=0, le=200)
    max_charge_usd: float | None = Field(default=None, ge=0.0, le=50000.0)
    emails: list[str] = Field(default_factory=list, max_length=200)
    role: str = Field(default="standard-user", max_length=32)
    resend_emails: bool = True
    auto_join: bool = True
    auto_phone_verify: bool = False
    auto_enable_mfa: bool = False
    phone_country: int | None = Field(default=73, ge=0, le=500)
    concurrency: int = Field(default=3, ge=1, le=8)
    auto_remove_card: bool = True
    join_timeout_seconds: int = Field(default=900, ge=30, le=3600)


@router.get("/owners")
def list_team_owners(request: Request):
    """List all local Team owner / admin accounts with cached seat stats and expiry."""
    rt = _rt(request)
    res = rt.accounts.query_accounts(
        account_type="team_owner",
        sort_by="plan_exp",
        sort_dir="asc",
        page=1,
        page_size=200,
    )
    return {"items": res.get("items") or [], "total": int(res.get("total") or 0)}


@router.post("/owners/{email:path}/snapshot")
def refresh_owner_snapshot(request: Request, email: str):
    """Refresh live seat usage, active members, pending invites, and authoritative expiry for an owner."""
    rt = _rt(request)
    try:
        return AccountSyncService(rt).refresh_team_seat_stats(email)
    except AccountSyncError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/candidates")
def list_pull_candidates(
    request: Request,
    group: str = Query(""),
    search: str = Query(""),
    only_free: bool = Query(True),
    only_token_valid: bool = Query(True),
    min_age_days: int = Query(0, ge=0, le=3650),
    promo_filter: str = Query(""),
    exclude: str = Query(""),
    limit: int = Query(120, ge=1, le=500),
):
    """Query local candidate accounts suitable for pulling into a Team workspace (oldest accounts first)."""
    rt = _rt(request)
    pf = promo_filter.strip().lower()
    res = rt.accounts.query_accounts(
        search=search.strip(),
        group=group.strip(),
        account_type="free" if only_free else "",
        promo_filter=pf,
        sort_by="openai_created_ts",
        sort_dir="asc",
        page=1,
        page_size=min(500, max(limit * 3, 300)),
    )
    exclude_set = {x.strip().lower() for x in exclude.split(",") if x.strip()}
    filtered: list[dict[str, Any]] = []
    for item in res.get("items") or []:
        em = str(item.get("email") or "").strip().lower()
        if not em or em in exclude_set:
            continue
        if only_token_valid and not item.get("token_valid"):
            continue
        if only_free and (str(item.get("account_type") or "").lower() != "free" or item.get("has_team_workspace")):
            continue
        if pf == "not_eligible" and item.get("promo_eligible") is not False:
            continue
        if pf in ("exclude_eligible", "no_trial") and item.get("promo_eligible") is True:
            continue
        if pf == "eligible" and item.get("promo_eligible") is not True:
            continue
        status_low = str(item.get("status") or "").lower()
        liveness_low = str(item.get("liveness_status") or "").lower()
        if "deactiv" in status_low or "停用" in status_low or liveness_low == "deactivated":
            continue
        if min_age_days > 0:
            age = item.get("openai_age_days")
            if age is None or int(age) < min_age_days:
                continue
        filtered.append(item)
        if len(filtered) >= limit:
            break
    return {"items": filtered, "total": len(filtered)}


@router.post("/owners/{email:path}/open-billing-browser")
def open_owner_billing_browser(request: Request, email: str, body: OpenBillingBrowserRequest):
    """Screen configured US residential proxies for a clean Grade-A exit IP and launch owner Cookie browser."""
    rt = _rt(request)
    acct = rt.accounts.get_account(email)
    if acct is None:
        raise HTTPException(status_code=404, detail=f"母号不存在: {email}")
    sess = rt.accounts.get_session(email) or {}
    if not str(sess.get("storage_state_json") or "").strip():
        raise HTTPException(status_code=400, detail="母号缺少 Cookie Session，请先执行一次协议登录")

    all_settings = rt.settings.get_all()
    pick = pick_clean_us_proxy_for_browser(
        all_settings,
        local_proxy=rt.proxies.local_proxy(""),
        sample_count=body.sample_count,
        sticky_minutes=body.sticky_minutes,
    )
    if not pick.get("ok"):
        if not body.fallback_local:
            raise HTTPException(status_code=502, detail=str(pick.get("error") or "未筛到可用干净美国住宅 IP"))
        launch = rt.engine.launch_interactive("cookie_login", email)
        return {"ok": True, "fallback_local": True, "warning": pick.get("error"), "node": None, "launch": launch}

    launch = rt.engine.launch_interactive(
        "cookie_login",
        email,
        local_proxy=str(pick.get("local_proxy") or ""),
        dynamic_proxy=str(pick.get("dynamic_proxy") or ""),
    )
    return {
        "ok": True,
        "fallback_local": False,
        "node": pick.get("node"),
        "summary": pick.get("summary"),
        "launch": launch,
    }


@router.post("/owners/{email:path}/invite-and-join")
def invite_and_join_members(request: Request, email: str, body: InviteAndJoinRequest):
    """Send batch Team workspace invites as owner and optionally auto-submit team_join for invited local accounts."""
    rt = _rt(request)
    targets = [e.strip() for e in body.emails if e and "@" in e.strip()]
    if not targets:
        raise HTTPException(status_code=400, detail="请至少选择或输入 1 个目标邮箱")

    _acct, _sess, access_token, storage_state, ws_id, ws_name, http_sess = _resolve_owner_context(rt, email)
    try:
        inv_res = send_team_workspace_invites(
            access_token,
            ws_id,
            targets,
            role=body.role,
            resend_emails=body.resend_emails,
            proxy_url=rt.proxies.local_proxy(""),
            storage_state_json=storage_state,
            session=http_sess,
        )
    finally:
        _close_http_sess_safely(http_sess)

    invited = list(inv_res.get("invited") or [])
    failed = list(inv_res.get("failed") or [])
    local_joinable: list[str] = []
    external_only: list[str] = []
    for em in invited:
        if rt.accounts.get_account(em) is not None:
            local_joinable.append(em)
        else:
            external_only.append(em)

    task_info: dict[str, Any] | None = None
    if body.auto_join and local_joinable:
        task_info = rt.engine.submit_task(
            "team_join",
            local_joinable,
            config={
                "workspace_id": ws_id,
                "workspace_name": ws_name,
                "owner_email": email,
                "allow_relogin": True,
                "auto_phone_verify": bool(body.auto_phone_verify),
                "auto_enable_mfa": bool(body.auto_enable_mfa),
                "phone_country": body.phone_country,
                "concurrency": body.concurrency,
            },
        )

    return {
        "ok": bool(inv_res.get("ok")),
        "owner_email": email,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
        "invited": invited,
        "failed": failed,
        "local_joinable": local_joinable,
        "external_only": external_only,
        "task": task_info,
        "error": str(inv_res.get("error") or ""),
    }


@router.post("/owners/{email:path}/join-pending")
def join_pending_invites(request: Request, email: str, body: JoinPendingRequest):
    """Submit team_join task for all (or selected) pending invitations of an owner workspace."""
    rt = _rt(request)
    try:
        snap = AccountSyncService(rt).refresh_team_seat_stats(email)
    except AccountSyncError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    st = snap.get("team_seat_stats") if isinstance(snap.get("team_seat_stats"), dict) else {}
    ws_id = str(st.get("workspace_id") or "").strip()
    ws_name = str(st.get("workspace_name") or "MyTeam").strip()
    pending_all = [str(x).strip() for x in (st.get("pending_emails") or []) if str(x).strip()]
    wanted = {e.strip().lower() for e in body.emails if e and e.strip()}
    selected = [em for em in pending_all if not wanted or em.lower() in wanted]

    if not selected:
        return {
            "ok": True,
            "workspace_id": ws_id,
            "workspace_name": ws_name,
            "local_joinable": [],
            "external_only": [],
            "task": None,
            "message": "当前没有待接受邀请",
        }

    local_joinable: list[str] = []
    external_only: list[str] = []
    for em in selected:
        if rt.accounts.get_account(em) is not None:
            local_joinable.append(em)
        else:
            external_only.append(em)

    task_info: dict[str, Any] | None = None
    if local_joinable:
        task_info = rt.engine.submit_task(
            "team_join",
            local_joinable,
            config={
                "workspace_id": ws_id,
                "workspace_name": ws_name,
                "owner_email": email,
                "allow_relogin": True,
                "auto_phone_verify": bool(body.auto_phone_verify),
                "auto_enable_mfa": bool(body.auto_enable_mfa),
                "phone_country": body.phone_country,
                "concurrency": body.concurrency,
            },
        )

    return {
        "ok": True,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
        "local_joinable": local_joinable,
        "external_only": external_only,
        "task": task_info,
        "message": f"已为 {len(local_joinable)} 个本地受邀账号提交自动入空间任务"
        + (f"（另有 {len(external_only)} 个外部邮箱不在本地库）" if external_only else ""),
    }


@router.post("/owners/{email:path}/kick")
def kick_workspace_member(request: Request, email: str, body: KickMemberRequest):
    """Remove an active member from the owner's Team workspace and refresh seat stats."""
    rt = _rt(request)
    _acct, _sess, access_token, storage_state, ws_id, _ws_name, http_sess = _resolve_owner_context(rt, email)
    try:
        res = remove_team_workspace_member(
            access_token,
            ws_id,
            body.user_id,
            proxy_url=rt.proxies.local_proxy(""),
            storage_state_json=storage_state,
            session=http_sess,
        )
    finally:
        _close_http_sess_safely(http_sess)

    if not res.get("ok"):
        raise HTTPException(status_code=502, detail=f"移除成员失败：{res.get('error') or 'unknown'}")

    member_em = str(body.member_email or "").strip()
    if member_em and rt.accounts.get_account(member_em) is not None:
        rt.accounts.update_account_fields(member_em, last_activity="已从 Team 工作空间移除")

    refreshed = None
    try:
        refreshed = AccountSyncService(rt).refresh_team_seat_stats(email)
    except Exception:
        refreshed = None
    return {
        "ok": True,
        "user_id": body.user_id,
        "member_email": member_em,
        "team_seat_stats": (refreshed or {}).get("team_seat_stats"),
    }


@router.get("/saved-cards")
def list_saved_cards(request: Request):
    """List locally saved payment cards (masked, never returning raw PAN or CVC)."""
    rt = _rt(request)
    items = list_saved_payment_cards_masked(rt)
    return {"items": items, "total": len(items)}


@router.get("/owners/{email:path}/cards")
def list_owner_cards(request: Request, email: str, include_portal: bool = Query(True)):
    """Read-only fetch of owner's bound payment cards & subscription seat capacity."""
    rt = _rt(request)
    try:
        return get_owner_billing_cards(rt, email, include_portal=include_portal)
    except TeamBillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/owners/{email:path}/cards/bind")
def bind_owner_card(request: Request, email: str, body: BindOwnerCardRequest):
    """Bind a payment card to the owner via Stripe Billing Portal (pure HTTP)."""
    rt = _rt(request)
    try:
        return bind_owner_card_service(
            rt,
            email,
            card_line=body.card_line,
            saved_card_id=body.saved_card_id,
            billing_address=body.billing_address.model_dump() if body.billing_address else None,
            set_default=body.set_default,
            use_clean_us_ip=body.use_clean_us_ip,
            sample_count=body.sample_count,
            sticky_minutes=body.sticky_minutes,
            fallback_local=body.fallback_local,
        )
    except TeamBillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/owners/{email:path}/cards/remove")
def remove_owner_card(request: Request, email: str, body: RemoveOwnerCardRequest):
    """Detach (remove) a bound card from the owner's Stripe Billing Portal."""
    rt = _rt(request)
    try:
        return remove_owner_card_service(
            rt,
            email,
            pm_id=body.pm_id,
            restore_default_pm_id=body.restore_default_pm_id,
        )
    except TeamBillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/owners/{email:path}/seats/preview")
def preview_owner_seats(request: Request, email: str, body: SeatExpansionPreviewRequest):
    """Read-only proration quote for expanding or upgrading Team seats."""
    rt = _rt(request)
    try:
        return preview_owner_seats_service(rt, email, mode=body.mode, seat_delta=body.seat_delta)
    except TeamBillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/owners/{email:path}/seats/expand")
def expand_owner_seats(request: Request, email: str, body: SeatExpansionCommitRequest):
    """Commit Team seat expansion / premium upgrade using the owner's current default payment card."""
    rt = _rt(request)
    try:
        return expand_owner_seats_service(
            rt,
            email,
            mode=body.mode,
            seat_delta=body.seat_delta,
            expected_card_last4=body.expected_card_last4,
            max_charge_usd=body.max_charge_usd,
        )
    except TeamBillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/owners/{email:path}/full-pull")
def start_full_pull_automation(request: Request, email: str, body: FullPullAutomationRequest):
    """Start one-click full pipeline: bind card -> expand seats -> invite & auto-join -> guaranteed remove card."""
    rt = _rt(request)
    try:
        card = resolve_card_payload(rt, card_line=body.card_line, saved_card_id=body.saved_card_id)
    except TeamBillingError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    job = get_full_job_manager().start_job(
        rt,
        email,
        card=card,
        billing_address=body.billing_address.model_dump() if body.billing_address else None,
        use_clean_us_ip=body.use_clean_us_ip,
        sample_count=body.sample_count,
        sticky_minutes=body.sticky_minutes,
        fallback_local=body.fallback_local,
        expand_seats=body.expand_seats,
        seat_mode=body.seat_mode,
        seat_delta=body.seat_delta,
        max_charge_usd=body.max_charge_usd,
        emails=body.emails,
        role=body.role,
        resend_emails=body.resend_emails,
        auto_join=body.auto_join,
        auto_phone_verify=body.auto_phone_verify,
        auto_enable_mfa=body.auto_enable_mfa,
        phone_country=body.phone_country,
        concurrency=body.concurrency,
        auto_remove_card=body.auto_remove_card,
        join_timeout_seconds=body.join_timeout_seconds,
    )
    return {"ok": True, "job": job}


@router.get("/jobs")
def list_full_pull_jobs(limit: int = Query(20, ge=1, le=60)):
    items = get_full_job_manager().list_jobs(limit=limit)
    return {"items": items, "total": len(items)}


@router.get("/jobs/{job_id}")
def get_full_pull_job(job_id: str):
    job = get_full_job_manager().get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")
    return {"ok": True, "job": job}


@router.post("/jobs/{job_id}/cancel")
def cancel_full_pull_job(job_id: str):
    job = get_full_job_manager().cancel_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")
    return {"ok": True, "job": job}
