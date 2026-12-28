"""Centralized runtime paths and defaults for Workbench v2."""
from __future__ import annotations

import os
from pathlib import Path

from core.paths import APP_DIR

ROOT_DIR: Path = Path(APP_DIR).resolve()
STATE_FILE: Path = ROOT_DIR / "state.json"
STATE_DATA_DIR: Path = ROOT_DIR / "state_data"
STATE_SESSION_DIR: Path = STATE_DATA_DIR / "sessions"
WORKBENCH_DB_PATH: Path = Path(
    os.environ.get("WORKBENCH_DB_PATH") or (STATE_DATA_DIR / "workbench.db")
)
DB_BACKUP_DIR: Path = Path(
    os.environ.get("WORKBENCH_DB_BACKUP_DIR") or (STATE_DATA_DIR / "db_backups")
)
DB_BACKUP_MAX_KEEP: int = max(1, int(os.environ.get("WORKBENCH_DB_BACKUP_KEEP", "10")))
DB_BACKUP_AUTO_INTERVAL_HOURS: float = max(
    0.0, float(os.environ.get("WORKBENCH_DB_BACKUP_INTERVAL_HOURS", "24"))
)
BACKUP_DIR: Path = ROOT_DIR / ".backups"
WEB_DIR: Path = ROOT_DIR / "web"
WEB_DIST_DIR: Path = WEB_DIR / "dist"

DEFAULT_HOST: str = os.environ.get("WORKBENCH_HOST", "127.0.0.1")
DEFAULT_PORT: int = int(os.environ.get("WORKBENCH_PORT", "18765"))
STATE_SCHEMA_VERSION: int = 2
DB_SCHEMA_VERSION: int = 2
