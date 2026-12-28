"""Thin FastAPI routes for account import, split-preview, export, and Codex auth bundle packaging."""
from __future__ import annotations

from typing import Callable, TypeVar
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from workbench.services.account_io_service import (  # noqa: F401
    AccountIOError,
    AccountIOService,
    _persist_codex_oauth_artifacts,
    _ra_hook,
)

from .context import WorkbenchRuntime
from .schemas import (
    BatchCodexZipRequest,
    CodexAuthRequest,
    ExportRequest,
    ImportAccountsRequest,
    ImportSessionsRequest,
    SplitEmailsRequest,
)

router = APIRouter(tags=["accounts"])

_T = TypeVar("_T")


def _rt(request: Request) -> WorkbenchRuntime:
    return request.app.state.runtime


def _svc(request: Request) -> AccountIOService:
    return AccountIOService(_rt(request))


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except AccountIOError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/accounts/import")
def import_accounts(request: Request, body: ImportAccountsRequest):
    return _svc(request).import_accounts(
        body.text,
        default_group=body.default_group,
        protect_existing_secrets=body.protect_existing_secrets,
    )


@router.post("/accounts/import-sessions")
def import_sessions(request: Request, body: ImportSessionsRequest):
    return _svc(request).import_sessions(body.text)


@router.post("/accounts/split-preview")
def split_preview(body: SplitEmailsRequest):
    return AccountIOService.split_preview(
        body.text,
        mode=body.mode,
        limit=body.limit,
        suffix=body.suffix,
    )


@router.get("/export-formats")
def get_export_formats():
    return AccountIOService.get_export_formats()


@router.post("/accounts/export")
def export_accounts(request: Request, body: ExportRequest, download: bool = Query(False)):
    bundle = _call(
        lambda: _svc(request).export_accounts(
            fmt=body.format,
            emails=body.emails,
            name_prefix=body.name_prefix,
            promo_campaign=body.promo_campaign,
        )
    )
    if download:
        fname = quote(bundle["filename"])
        return Response(
            content=bundle["content"].encode("utf-8"),
            media_type=bundle["content_type"],
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
        )
    return bundle


@router.post("/accounts/export-codex-zip")
def export_codex_auth_zip(request: Request, body: BatchCodexZipRequest):
    res = _call(
        lambda: _svc(request).export_codex_auth_zip(
            emails=body.emails,
            mode=body.mode,
            concurrency=body.concurrency,
            local_proxy=body.local_proxy,
            use_proxy_pool=body.use_proxy_pool,
            verify_task=body.verify_task,
            auto_relogin=body.auto_relogin,
        )
    )
    fname = res["filename"]
    return Response(
        content=res["content"],
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}",
            "X-Codex-Succeeded": str(res["succeeded"]),
            "X-Codex-Failed": str(res["failed"]),
            "X-Codex-Filename": fname,
        },
    )


@router.post("/accounts/{email:path}/codex-auth")
def export_codex_auth(request: Request, email: str, body: CodexAuthRequest):
    return _call(
        lambda: _svc(request).export_codex_auth(
            email,
            mode=body.mode,
            local_proxy=body.local_proxy,
            dynamic_proxy=body.dynamic_proxy,
            use_proxy_pool=body.use_proxy_pool,
            verify_task=body.verify_task,
            auto_relogin=body.auto_relogin,
        )
    )
