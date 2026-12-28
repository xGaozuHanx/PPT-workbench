"""Thin FastAPI routes for Team seat stats, invite revocation, plan-expiry sync, and promo probing."""
from __future__ import annotations

from typing import Callable, TypeVar

from fastapi import APIRouter, Body, HTTPException, Request

from workbench.services.account_sync_service import (  # noqa: F401
    AccountSyncError,
    AccountSyncService,
    _apply_subscription_expiry_onto_workspaces,
    _close_http_sess_safely,
    _fetch_live_v4_with_rt_fallback,
    _probe_workspace_subscription_light,
    _ra_hook,
)

from .context import WorkbenchRuntime
from .schemas import (
    PromoProbeRequest,
    RevokeTeamInvitesRequest,
    SyncPlanExpiryRequest,
)

router = APIRouter(tags=["accounts"])

_T = TypeVar("_T")


def _rt(request: Request) -> WorkbenchRuntime:
    return request.app.state.runtime


def _svc(request: Request) -> AccountSyncService:
    return AccountSyncService(_rt(request))


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except AccountSyncError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/accounts/{email:path}/team-seat-stats")
def refresh_team_seat_stats(request: Request, email: str):
    """Fetch live Team workspace seats, historical invite/kick counts & authoritative active_until."""
    return _call(lambda: _svc(request).refresh_team_seat_stats(email))


@router.post("/accounts/{email:path}/team-invites/revoke")
def revoke_team_invites(
    request: Request,
    email: str,
    body: RevokeTeamInvitesRequest = Body(default_factory=RevokeTeamInvitesRequest),
):
    """Revoke pending Team workspace invitations for an owner/admin account and refresh seat stats & expiry."""
    return _call(lambda: _svc(request).revoke_team_invites(email, target_emails=body.emails))


@router.post("/accounts/sync-plan-expiry")
def sync_accounts_plan_expiry(
    request: Request,
    body: SyncPlanExpiryRequest = Body(default_factory=SyncPlanExpiryRequest),
):
    """Live-calibrate subscription expiry (active_until / renews_at / cancels_at) across Team/Plus/Pro accounts."""
    return _call(
        lambda: _svc(request).sync_accounts_plan_expiry(
            emails=body.emails,
            auto_rt_refresh=body.auto_rt_refresh,
            auto_downgrade_expired=body.auto_downgrade_expired,
            concurrency=body.concurrency,
        )
    )


@router.post("/accounts/{email:path}/promo-probe")
def probe_account_promo(
    request: Request,
    email: str,
    body: PromoProbeRequest = Body(default_factory=PromoProbeRequest),
):
    """Run an immediate read-only promo / coupon check for a single account (supports /p/ short links)."""
    return _call(
        lambda: _svc(request).probe_account_promo(
            email,
            coupons=body.coupons,
            custom_coupons=body.custom_coupons,
            include_v4=body.include_v4,
            auto_relogin=body.auto_relogin,
            merge_promos=body.merge_promos,
            save_result=body.save_result,
        )
    )
