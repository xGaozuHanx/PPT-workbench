"""Thin FastAPI routes for settings, health, SQLite hot backup, legacy migration, and TOTP tools."""
from __future__ import annotations

from typing import Any, Callable, TypeVar

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from adapters import hero_sms  # noqa: F401
from adapters.hero_sms import HeroSmsClient  # noqa: F401
from workbench.services.settings_service import (  # noqa: F401
    _HERO_SMS_CACHE_LOCK,
    _HERO_SMS_COUNTRIES_TTL,
    _HERO_SMS_QUOTES_TTL,
    _MASK_PREFIX,
    _SECRET_SETTING_KEYS,
    _SYNTHETIC_SET_KEYS,
    SettingsService,
    SettingsServiceError,
    _is_trusted_hero_sms_host,
    _mask_secret_value,
    _mask_settings_values,
    _prepare_settings_update,
    _resolve_hero_sms_client,
    _validate_hero_sms_base_url as _svc_validate_hero_sms_base_url,
    compute_totp_batch,
)
from workbench.storage import migrate_legacy_state  # noqa: F401

from .context import WorkbenchRuntime
from .schemas import (
    BatchProxyPrecheckRequest,
    CreateBackupRequest,
    DatabaseMaintenanceRequest,
    HeroSmsStatusRequest,
    SettingsUpdateRequest,
    TotpBatchRequest,
)

router = APIRouter(prefix="/api", tags=["settings"])

_T = TypeVar("_T")


def _rt(request: Request) -> WorkbenchRuntime:
    return request.app.state.runtime


def _svc(request: Request) -> SettingsService:
    return SettingsService(_rt(request))


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except SettingsServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _validate_hero_sms_base_url(base_url: str, *, using_saved_key: bool) -> str:
    return _call(lambda: _svc_validate_hero_sms_base_url(base_url, using_saved_key=using_saved_key))


def _get_hero_sms_cache(request: Request) -> dict[tuple[Any, ...], tuple[float, Any]]:
    cache = getattr(request.app.state, "_hero_sms_status_cache", None)
    if cache is None:
        cache = {}
        request.app.state._hero_sms_status_cache = cache
    return cache


@router.get("/health")
def health(request: Request):
    return _svc(request).get_health()


@router.get("/settings")
def get_settings(request: Request):
    return _svc(request).get_settings()


@router.put("/settings")
def update_settings(request: Request, body: SettingsUpdateRequest):
    return _svc(request).update_settings(body.values)


@router.post("/settings/proxies/precheck")
def precheck_proxies(request: Request, body: BatchProxyPrecheckRequest):
    return _call(
        lambda: _svc(request).precheck_proxies(
            proxies=body.proxies,
            local_proxy=body.local_proxy,
            check_stripe=body.check_stripe,
            concurrency=body.concurrency,
        )
    )


@router.post("/settings/hero-sms/status")
def hero_sms_status(request: Request, body: HeroSmsStatusRequest | None = None):
    req = body or HeroSmsStatusRequest()
    return _call(
        lambda: _svc(request).get_hero_sms_status(
            api_key=req.api_key,
            base_url=req.base_url,
            max_price=req.max_price,
            cache=_get_hero_sms_cache(request),
        )
    )


@router.get("/settings/rt-keeper/status")
def get_rt_keeper_status(request: Request):
    return _svc(request).get_rt_keeper_status()


@router.post("/settings/rt-keeper/run-now")
def trigger_rt_keeper_now(request: Request):
    return _svc(request).trigger_rt_keeper_now()


@router.post("/settings/migrate-legacy")
def force_migrate_legacy(request: Request):
    return _svc(request).force_migrate_legacy()


@router.get("/backups")
def list_backups(request: Request):
    return _svc(request).list_backups()


@router.post("/backups")
def create_backup(request: Request, body: CreateBackupRequest | None = None):
    req = body or CreateBackupRequest()
    return _call(
        lambda: _svc(request).create_backup(
            label=req.label,
            compress=req.compress,
            max_keep=req.max_keep,
        )
    )


@router.get("/backups/{filename}/download")
def download_backup(request: Request, filename: str):
    target, media_type = _call(lambda: _svc(request).resolve_backup_download(filename))
    return FileResponse(str(target), filename=target.name, media_type=media_type)


@router.post("/backups/{filename}/verify")
def verify_backup(request: Request, filename: str):
    return _call(lambda: _svc(request).verify_backup(filename))


@router.post("/backups/{filename}/restore")
def restore_backup(request: Request, filename: str):
    return _call(lambda: _svc(request).restore_backup(filename))


@router.delete("/backups/{filename}")
def delete_backup(request: Request, filename: str):
    return _call(lambda: _svc(request).delete_backup(filename))


@router.post("/backups/maintenance")
def run_database_maintenance(request: Request, body: DatabaseMaintenanceRequest | None = None):
    req = body or DatabaseMaintenanceRequest()
    return _call(
        lambda: _svc(request).run_database_maintenance(
            clean_orphans=req.clean_orphans,
            sanitize_task_results=req.sanitize_task_results,
            max_event_logs=req.max_event_logs,
            vacuum=req.vacuum,
            create_safety_backup=req.create_safety_backup,
        )
    )


@router.post("/tools/totp-batch")
def totp_batch_codes(body: TotpBatchRequest):
    return SettingsService.compute_totp_batch(body.text)
