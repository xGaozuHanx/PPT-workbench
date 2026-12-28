"""SQLite WAL persistence layer for Workbench v2."""
from .backup import BackupInfo, SQLiteBackupManager
from .db import WorkbenchDB
from .legacy_migrator import MigrationReport, ensure_migrated, migrate_legacy_state
from .repo_accounts import AccountsRepo
from .repo_logs import LogsRepo
from .repo_settings import SettingsRepo
from .repo_tasks import TasksRepo

__all__ = [
    "AccountsRepo",
    "BackupInfo",
    "LogsRepo",
    "MigrationReport",
    "SQLiteBackupManager",
    "SettingsRepo",
    "TasksRepo",
    "WorkbenchDB",
    "ensure_migrated",
    "migrate_legacy_state",
]
