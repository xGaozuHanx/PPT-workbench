"""Lossless idempotent migrator from legacy state.json + state_data/sessions/ to SQLite WAL."""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from core.app_state import StateStore
from workbench.config import BACKUP_DIR, STATE_DATA_DIR, STATE_FILE, STATE_SCHEMA_VERSION, STATE_SESSION_DIR

from .db import WorkbenchDB, now_iso
from .repo_accounts import AccountsRepo
from .repo_settings import SettingsRepo


@dataclass(frozen=True)
class MigrationReport:
    migrated: bool
    backup_path: str
    accounts_count: int
    sessions_count: int
    rebind_count: int
    settings_count: int
    phones_count: int
    cards_count: int
    warnings: tuple[str, ...] = ()


def migrate_legacy_state(
    db: WorkbenchDB,
    *,
    state_file: Path = STATE_FILE,
    data_dir: Path = STATE_DATA_DIR,
    session_dir: Path = STATE_SESSION_DIR,
    backup_dir: Path = BACKUP_DIR,
    create_backup: bool = True,
) -> MigrationReport:
    """Import legacy state.json + split sessions into workbench.db losslessly and idempotently."""
    state_file = Path(state_file)
    if not state_file.exists():
        return MigrationReport(False, "", 0, 0, 0, 0, 0, 0)

    backup_path_str = ""
    if create_backup:
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_path = backup_dir / f"state.json.pre-sqlite-{stamp}.bak"
        if not backup_path.exists():
            shutil.copy2(state_file, backup_path)
        backup_path_str = str(backup_path)

    legacy = StateStore(
        state_file,
        data_dir=Path(data_dir),
        session_dir=Path(session_dir),
        schema_version=STATE_SCHEMA_VERSION,
    )
    data = legacy.load()
    if not isinstance(data, dict) or not data:
        return MigrationReport(False, backup_path_str, 0, 0, 0, 0, 0, 0, tuple(legacy.warnings))

    accounts_repo = AccountsRepo(db)
    settings_repo = SettingsRepo(db)

    raw_accounts = [a for a in (data.get("accounts") or []) if isinstance(a, dict)]
    link_counts = data.get("link_attempt_counts") if isinstance(data.get("link_attempt_counts"), dict) else {}
    raw_sessions = data.get("session_results") if isinstance(data.get("session_results"), dict) else {}
    raw_results = data.get("results") if isinstance(data.get("results"), dict) else {}
    raw_rebinds = data.get("rebind_requests") if isinstance(data.get("rebind_requests"), dict) else {}
    raw_settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    raw_phones = [p for p in (data.get("phones") or []) if isinstance(p, dict)]
    raw_cards = [c for c in (data.get("payment_cards") or []) if isinstance(c, dict)]

    # Ensure results URLs without a session entry still get captured
    merged_sessions = dict(raw_sessions)
    for em, url in raw_results.items():
        if em not in merged_sessions and str(url or "").strip():
            merged_sessions[em] = {"paylink_url": str(url)}

    with db.write_tx():
        ac_cnt = accounts_repo.upsert_accounts_bulk(raw_accounts, link_attempt_counts=link_counts)
        se_cnt = accounts_repo.upsert_sessions_bulk(merged_sessions, results_urls=raw_results)
        rb_cnt = settings_repo.upsert_rebind_requests(raw_rebinds)
        if raw_settings:
            settings_repo.set_many(raw_settings)
        ph_cnt = settings_repo.replace_phones(raw_phones) if raw_phones else 0
        cd_cnt = settings_repo.replace_payment_cards(raw_cards) if raw_cards else 0
        db.set_meta("legacy_migrated_at", now_iso())
        db.set_meta("legacy_source_mtime", str(int(state_file.stat().st_mtime)))

    return MigrationReport(
        migrated=True,
        backup_path=backup_path_str,
        accounts_count=ac_cnt,
        sessions_count=se_cnt,
        rebind_count=rb_cnt,
        settings_count=len(raw_settings),
        phones_count=ph_cnt,
        cards_count=cd_cnt,
        warnings=tuple(legacy.warnings),
    )


def ensure_migrated(
    db: WorkbenchDB,
    *,
    state_file: Path = STATE_FILE,
    data_dir: Path = STATE_DATA_DIR,
    session_dir: Path = STATE_SESSION_DIR,
    backup_dir: Path = BACKUP_DIR,
) -> MigrationReport:
    """Auto-migrate legacy state.json on first run when the SQLite database has not been seeded yet."""
    if db.get_meta("legacy_migrated_at"):
        return MigrationReport(False, "", 0, 0, 0, 0, 0, 0)
    return migrate_legacy_state(
        db,
        state_file=state_file,
        data_dir=data_dir,
        session_dir=session_dir,
        backup_dir=backup_dir,
    )


def export_legacy_snapshot(db: WorkbenchDB) -> dict[str, Any]:
    """Export current SQLite contents back into legacy state.json-compatible dict structure."""
    from adapters.account_io import account_to_dict

    accounts_repo = AccountsRepo(db)
    settings_repo = SettingsRepo(db)
    accounts = accounts_repo.list_all_accounts()
    sessions = accounts_repo.list_all_sessions()

    link_counts: dict[str, int] = {}
    with db.read() as conn:
        rows = conn.execute("SELECT email, link_attempt_count FROM accounts WHERE link_attempt_count > 0").fetchall()
    for r in rows:
        link_counts[str(r["email"])] = int(r["link_attempt_count"])

    results: dict[str, str] = {}
    for em, sess in sessions.items():
        u = str(sess.get("paylink_url") or sess.get("url") or "").strip()
        if u:
            results[em] = u

    # Single-file snapshot embeds full session dicts directly inside ``session_results``,
    # so write schema_version=1 to match legacy inline-session format expected by StateStore.load().
    return {
        "schema_version": 1,
        "updated_at": now_iso(),
        "accounts": [account_to_dict(a) for a in accounts],
        "phones": settings_repo.list_phones(),
        "payment_cards": settings_repo.list_payment_cards(),
        "results": results,
        "session_results": sessions,
        "rebind_requests": settings_repo.list_rebind_requests(),
        "link_attempt_counts": link_counts,
        "settings": settings_repo.get_all(),
    }
