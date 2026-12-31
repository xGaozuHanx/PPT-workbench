"""Application runtime container wiring SQLite repos, ProxyService, EventBus, and TaskEngine."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from workbench.config import (
    BACKUP_DIR,
    DB_BACKUP_DIR,
    STATE_DATA_DIR,
    STATE_FILE,
    STATE_SESSION_DIR,
    WORKBENCH_DB_PATH,
)
from workbench.infra import ProxyService
from workbench.jobs import BusinessMonitorKeeper, EventBus, RtAutoRefreshKeeper, TaskEngine
from workbench.storage import (
    AccountsRepo,
    LogsRepo,
    SQLiteBackupManager,
    SettingsRepo,
    TasksRepo,
    WorkbenchDB,
    ensure_migrated,
)
from workbench.storage.backup import MaintenanceContext, MaintenanceHook


def _cleanup_orphan_fingerprints_hook(ctx: MaintenanceContext) -> dict[str, Any]:
    """联动清理孤儿指纹与 Stripe 设备标识（accounts 表非空，且测试临时 DB 不误碰生产指纹库）。"""
    if not (ctx.clean_orphans and ctx.valid_emails):
        return {}
    from engines.protocol_login_core import fingerprint_store

    fp_default_path = str(getattr(fingerprint_store, "_DEFAULT_DB_STORE_PATH", "") or "")
    fp_is_prod = bool(fp_default_path) and str(fingerprint_store.DB_STORE_PATH.resolve()) == fp_default_path
    if ctx.is_prod_db or not fp_is_prod:
        deleted = int(
            fingerprint_store.prune_orphan_fingerprints(
                set(ctx.valid_emails),
                valid_account_ids=set(ctx.valid_account_ids),
            )
            or 0
        )
        return {"orphan_fingerprints_deleted": deleted}
    return {}


def _cleanup_auth_cdn_cache_hook(ctx: MaintenanceContext) -> dict[str, Any]:
    """联动清理过期/超限 auth-cdn 静态资源缓存。"""
    from engines.register_worker_pkg import infra as _rw_infra

    cdn_cache = _rw_infra.AUTH_CDN_STATIC_CACHE
    default_cdn_dir = (ctx.root_dir / "state_data" / "auth_cdn_cache").resolve()
    if ctx.is_prod_db or cdn_cache.cache_dir.resolve() != default_cdn_dir:
        cdn_stats = cdn_cache.prune_expired_and_oversized()
        return {
            "auth_cdn_cache_pruned": int(cdn_stats.get("total_removed") or 0),
            "auth_cdn_cache_bytes_freed": int(cdn_stats.get("bytes_freed") or 0),
        }
    return {}


def _cleanup_icloud_captures_hook(ctx: MaintenanceContext) -> dict[str, Any]:
    """联动清理空壳/过量 iCloud 认证抓包文件。"""
    from adapters import icloud_auth_capture as _icloud_cap

    default_cap_dir = (ctx.root_dir / "artifacts" / "icloud_auth_capture").resolve()
    current_cap_dir = Path(_icloud_cap.DEFAULT_CAPTURE_DIR).resolve()
    if ctx.is_prod_db or current_cap_dir != default_cap_dir:
        cap_stats = _icloud_cap.prune_capture_files(keep=50)
        return {
            "icloud_captures_pruned": int(cap_stats.get("total_removed") or 0),
            "icloud_captures_bytes_freed": int(cap_stats.get("bytes_freed") or 0),
        }
    return {}


def build_default_maintenance_hooks() -> list[MaintenanceHook]:
    """Return the standard production maintenance hooks wired into WorkbenchRuntime."""
    return [
        _cleanup_orphan_fingerprints_hook,
        _cleanup_auth_cdn_cache_hook,
        _cleanup_icloud_captures_hook,
    ]


class WorkbenchRuntime:
    def __init__(
        self,
        *,
        db_path: Path | str = WORKBENCH_DB_PATH,
        auto_migrate_legacy: bool = True,
        auto_backup: bool = True,
        state_file: Path = STATE_FILE,
        data_dir: Path = STATE_DATA_DIR,
        session_dir: Path = STATE_SESSION_DIR,
        backup_dir: Path = BACKUP_DIR,
        db_backup_dir: Path | str | None = None,
    ) -> None:
        self.db = WorkbenchDB(db_path)
        resolved_backup_dir = (
            Path(db_backup_dir)
            if db_backup_dir is not None
            else (
                DB_BACKUP_DIR
                if Path(db_path).resolve() == Path(WORKBENCH_DB_PATH).resolve()
                else Path(db_path).resolve().parent / "db_backups"
            )
        )
        self.backups = SQLiteBackupManager(
            self.db,
            resolved_backup_dir,
            maintenance_hooks=build_default_maintenance_hooks(),
        )
        self.accounts = AccountsRepo(self.db)
        self.tasks = TasksRepo(self.db)
        self.logs = LogsRepo(self.db)
        self.settings = SettingsRepo(self.db)
        self.bus = EventBus(log_sink=self.logs.append_log)
        self.proxies = ProxyService(self.settings.get_all)
        self.engine = TaskEngine(self.db, self.bus, self.proxies)
        self.rt_keeper = RtAutoRefreshKeeper(
            self.db,
            self.accounts,
            self.settings,
            self.engine,
            self.bus,
        )
        self.business_monitor = BusinessMonitorKeeper(
            self.db,
            self.accounts,
            self.settings,
            self.engine,
            self.bus,
        )

        self.migration_report = None
        if auto_migrate_legacy:
            self.migration_report = ensure_migrated(
                self.db,
                state_file=state_file,
                data_dir=data_dir,
                session_dir=session_dir,
                backup_dir=backup_dir,
            )
            if self.migration_report.migrated:
                self.bus.emit_log(
                    f"已从旧版 state.json 自动迁移 {self.migration_report.accounts_count} 个账号、"
                    f"{self.migration_report.sessions_count} 条 Session 至 SQLite WAL"
                )
        try:
            self.accounts.reconcile_token_exps()
        except Exception:
            pass
        try:
            self.accounts.reconcile_plan_exps()
        except Exception:
            pass
        interrupted = self.tasks.mark_interrupted_on_startup()
        if Path(db_path).resolve() == Path(WORKBENCH_DB_PATH).resolve():
            try:
                from adapters.hero_sms import restore_pending_hero_sms_cancels

                restore_pending_hero_sms_cancels(log_func=self.bus.emit_log)
            except Exception:
                pass
        if interrupted:
            self.bus.emit_log(f"已清理 {interrupted} 条上次中断的任务记录", level="warn")
        if auto_backup and self.accounts.get_stats().get("total", 0) > 0:
            def _on_auto_backup(info, exc):
                if exc is not None:
                    self.bus.emit_log(f"自动 SQLite 热备失败: {exc}", level="warn")
                elif info is not None:
                    size_mb = info.size_bytes / (1024 * 1024)
                    self.bus.emit_log(f"自动 SQLite 热备完成：{info.filename} ({size_mb:.2f} MB)")

            self.backups.trigger_startup_backup_async(on_complete=_on_auto_backup)
        self.rt_keeper.start()
        self.business_monitor.start()

    def close(self) -> None:
        try:
            from workbench.services.team_pull_billing_service import get_full_job_manager

            get_full_job_manager().stop_all()
        except Exception:
            pass
        self.business_monitor.stop(timeout=2.0)
        self.rt_keeper.stop(timeout=2.0)
        shutdown_engine = getattr(self.engine, "shutdown", None)
        if callable(shutdown_engine):
            try:
                shutdown_engine(timeout=5.0)
            except Exception:
                pass
        self.backups.wait_background(timeout=5.0)
        close_logs = getattr(self.logs, "close", None)
        if callable(close_logs):
            try:
                close_logs()
            except Exception:
                pass
        else:
            flush_logs = getattr(self.logs, "flush", None)
            if callable(flush_logs):
                try:
                    flush_logs()
                except Exception:
                    pass
        self.db.close_all()
