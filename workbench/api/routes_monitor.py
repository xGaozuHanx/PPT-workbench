"""FastAPI routes for lightweight business health & quota monitoring dashboard and scheduled scans."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from .context import WorkbenchRuntime

router = APIRouter(prefix="/api/monitor", tags=["monitor"])


def _rt(request: Request) -> WorkbenchRuntime:
    return request.app.state.runtime


@router.get("/dashboard")
def get_monitor_dashboard(
    request: Request,
    group: str = Query(""),
    account_type: str = Query(""),
    filter_mode: str = Query("all"),
    search: str = Query(""),
    limit: int = Query(200, ge=1, le=1000),
):
    return _rt(request).business_monitor.get_dashboard(
        group=group,
        account_type=account_type,
        filter_mode=filter_mode,
        search=search,
        limit=limit,
    )


@router.get("/config")
def get_monitor_config(request: Request):
    mon = _rt(request).business_monitor
    return {
        "config": mon.read_config(),
        "status": mon.get_status(),
    }


@router.put("/config")
def update_monitor_config(request: Request, body: dict[str, Any]):
    mon = _rt(request).business_monitor
    try:
        cfg = mon.update_config(body or {})
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "config": cfg,
        "status": mon.get_status(),
    }


@router.post("/run/{kind}")
def trigger_monitor_scan(request: Request, kind: str, body: dict[str, Any] | None = None):
    mon = _rt(request).business_monitor
    payload = body if isinstance(body, dict) else {}
    groups = payload.get("groups") if isinstance(payload.get("groups"), list) else None
    account_types = payload.get("account_types") if isinstance(payload.get("account_types"), list) else None
    smart_reset_only_due = bool(payload.get("smart_reset_only_due", False))
    try:
        return mon.run_once(
            kind,
            force=True,
            groups=groups,
            account_types=account_types,
            smart_reset_only_due=smart_reset_only_due,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
