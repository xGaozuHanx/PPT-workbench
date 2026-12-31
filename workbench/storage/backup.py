"""WAL-safe online SQLite hot backup, verification, retention pruning, and restore."""
from __future__ import annotations

import dataclasses
import gzip
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from workbench.config import (
    DB_BACKUP_AUTO_INTERVAL_HOURS,
    DB_BACKUP_MAX_KEEP,
    ROOT_DIR,
    WORKBENCH_DB_PATH,
)

from .db import WorkbenchDB, now_iso

DEFAULT_MAX_BACKUP_TOTAL_BYTES = 100 * 1024 * 1024  # 100 MB
DEFAULT_PRE_CLEANUP_DEBOUNCE_SECONDS = 60.0

_SAFE_LABEL_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_BACKUP_FILENAME_RE = re.compile(
    r"^workbench_(?P<ts>\d{8}_\d{6})(?:_(?P<label>[a-zA-Z0-9_-]{1,32}))?(?P<ext>\.db(?:\.gz)?)$"
)


@dataclasses.dataclass(frozen=True)
class MaintenanceContext:
    """Context passed to registered maintenance hooks after core SQLite maintenance."""

    db_path: Path
    is_prod_db: bool
    clean_orphans: bool
    valid_emails: frozenset[str]
    valid_account_ids: frozenset[str]
    root_dir: Path = ROOT_DIR


MaintenanceHook = Callable[[MaintenanceContext], Optional[dict[str, Any]]]

_DEFAULT_HOOK_STATS: dict[str, int] = {
    "orphan_fingerprints_deleted": 0,
    "auth_cdn_cache_pruned": 0,
    "auth_cdn_cache_bytes_freed": 0,
    "icloud_captures_pruned": 0,
    "icloud_captures_bytes_freed": 0,
}


@dataclasses.dataclass
class BackupInfo:
    filename: str
    path: str
    size_bytes: int
    created_at: str
    compressed: bool
    label: str
    verified: bool = False
    account_count: int | None = None
    session_count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def _sanitize_label(label: str) -> str:
    cleaned = _SAFE_LABEL_RE.sub("-", str(label or "").strip()).strip("-_")
    return cleaned[:32]


def _parse_backup_file(path: Path) -> BackupInfo | None:
    match = _BACKUP_FILENAME_RE.match(path.name)
    if not match:
        return None
    try:
        stat = path.stat()
    except OSError:
        return None
    ts_raw = match.group("ts")
    try:
        created_at = datetime.strptime(ts_raw, "%Y%m%d_%H%M%S").astimezone().isoformat(timespec="seconds")
    except Exception:
        created_at = datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
    return BackupInfo(
        filename=path.name,
        path=str(path),
        size_bytes=int(stat.st_size),
        created_at=created_at,
        compressed=path.name.endswith(".db.gz"),
        label=match.group("label") or "manual",
    )


def _inspect_sqlite_file(db_file: Path) -> dict[str, Any]:
    """Run PRAGMA quick_check and gather basic row counts on a standalone SQLite file."""
    conn = sqlite3.connect(str(db_file), timeout=15.0)
    try:
        conn.row_factory = sqlite3.Row
        check_rows = [str(r[0]) for r in conn.execute("PRAGMA quick_check;").fetchall()]
        ok = len(check_rows) == 1 and check_rows[0].lower() == "ok"
        counts: dict[str, int] = {}
        existing_tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        }
        for table in ("accounts", "account_sessions", "tasks", "event_logs"):
            if table in existing_tables:
                row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {table};").fetchone()
                counts[table] = int(row["cnt"]) if row else 0
            else:
                counts[table] = 0
        return {
            "ok": ok,
            "quick_check": check_rows,
            "counts": counts,
        }
    finally:
        conn.close()


class SQLiteBackupManager:
    """Thread-safe online hot backup manager built on sqlite3.Connection.backup()."""

    def __init__(
        self,
        db: WorkbenchDB,
        backup_dir: Path | str,
        *,
        max_keep: int = DB_BACKUP_MAX_KEEP,
        auto_interval_hours: float = DB_BACKUP_AUTO_INTERVAL_HOURS,
        max_total_bytes: int = DEFAULT_MAX_BACKUP_TOTAL_BYTES,
        pre_cleanup_debounce_seconds: float = DEFAULT_PRE_CLEANUP_DEBOUNCE_SECONDS,
        maintenance_hooks: Sequence[MaintenanceHook] | None = None,
    ) -> None:
        self.db = db
        self.backup_dir = Path(backup_dir)
        self.max_keep = max(1, int(max_keep))
        self.auto_interval_hours = max(0.0, float(auto_interval_hours))
        self.max_total_bytes = max(0, int(max_total_bytes))
        self.pre_cleanup_debounce_seconds = max(0.0, float(pre_cleanup_debounce_seconds))
        self._op_lock = threading.Lock()
        self._bg_thread: threading.Thread | None = None
        self._maintenance_hooks: list[MaintenanceHook] = []
        for hook in maintenance_hooks or ():
            self.register_maintenance_hook(hook)

    def register_maintenance_hook(self, hook: MaintenanceHook) -> None:
        """Register an external cleanup hook invoked at the end of run_maintenance()."""
        if not callable(hook):
            raise TypeError("maintenance hook must be callable")
        if hook not in self._maintenance_hooks:
            self._maintenance_hooks.append(hook)

    def ensure_dir(self) -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        return self.backup_dir

    def resolve_backup_path(self, filename: str) -> Path:
        name = str(filename or "").strip()
        if not name or "/" in name or "\\" in name or ".." in name:
            raise ValueError("非法的备份文件名")
        if not _BACKUP_FILENAME_RE.match(name):
            raise ValueError("不支持的备份文件名格式")
        target = (self.backup_dir / name).resolve()
        base = self.backup_dir.resolve()
        try:
            target.relative_to(base)
        except ValueError as exc:
            raise ValueError("备份路径越界") from exc
        if not target.is_file():
            raise FileNotFoundError(f"备份文件不存在: {name}")
        return target

    def list_backups(self) -> list[BackupInfo]:
        if not self.backup_dir.is_dir():
            return []
        entries: list[tuple[int, BackupInfo]] = []
        for entry in self.backup_dir.iterdir():
            if not entry.is_file():
                continue
            info = _parse_backup_file(entry)
            if info is not None:
                try:
                    mtime_ns = int(entry.stat().st_mtime_ns)
                except OSError:
                    mtime_ns = 0
                entries.append((mtime_ns, info))
        entries.sort(key=lambda pair: (pair[1].created_at, pair[0], pair[1].filename), reverse=True)
        return [info for _mtime_ns, info in entries]

    def _find_recent_pre_cleanup_backup(self) -> BackupInfo | None:
        if self.pre_cleanup_debounce_seconds <= 0:
            return None
        now = time.time()
        for info in self.list_backups():
            if info.label != "pre-cleanup" and not info.label.startswith("pre-cleanup-"):
                continue
            try:
                age = now - Path(info.path).stat().st_mtime
            except OSError:
                continue
            if 0.0 <= age < self.pre_cleanup_debounce_seconds:
                return info
        return None

    def get_status(self) -> dict[str, Any]:
        backups = self.list_backups()
        db_size = 0
        wal_size = 0
        try:
            if self.db.db_path.is_file():
                db_size = int(self.db.db_path.stat().st_size)
            wal_path = Path(f"{self.db.db_path}-wal")
            if wal_path.is_file():
                wal_size = int(wal_path.stat().st_size)
        except OSError:
            pass
        orphan_sessions = 0
        event_logs_count = 0
        try:
            with self.db.read() as conn:
                orphan_sessions = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM account_sessions s "
                        "WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.email = s.email)"
                    ).fetchone()[0]
                    or 0
                )
                event_logs_count = int(conn.execute("SELECT COUNT(*) FROM event_logs").fetchone()[0] or 0)
        except Exception:
            pass
        return {
            "backup_dir": str(self.backup_dir),
            "db_path": str(self.db.db_path),
            "db_size_bytes": db_size,
            "wal_size_bytes": wal_size,
            "orphan_sessions_count": orphan_sessions,
            "event_logs_count": event_logs_count,
            "max_keep": self.max_keep,
            "max_total_bytes": self.max_total_bytes,
            "auto_interval_hours": self.auto_interval_hours,
            "last_backup_at": self.db.get_meta("last_backup_at", ""),
            "last_backup_file": self.db.get_meta("last_backup_file", ""),
            "total_backups": len(backups),
            "total_backup_bytes": sum(b.size_bytes for b in backups),
            "backups": [b.to_dict() for b in backups],
        }

    def create_backup(
        self,
        *,
        label: str = "manual",
        compress: bool = True,
        verify: bool = True,
        max_keep: int | None = None,
    ) -> BackupInfo:
        """Create a WAL-safe online snapshot using sqlite3.Connection.backup()."""
        with self._op_lock:
            self.ensure_dir()
            safe_label = _sanitize_label(label) or "manual"
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            ext = ".db.gz" if compress else ".db"
            final_name = f"workbench_{ts}_{safe_label}{ext}"
            final_path = self.backup_dir / final_name
            # Ensure uniqueness if two backups are triggered within the same second
            if final_path.exists():
                suffix = 1
                while True:
                    candidate = self.backup_dir / f"workbench_{ts}_{safe_label}-{suffix}{ext}"
                    if not candidate.exists():
                        final_path = candidate
                        break
                    suffix += 1

            tmp_db = self.backup_dir / f".tmp_{final_path.name}_{os.getpid()}_{time.time_ns()}.db"
            tmp_out = self.backup_dir / f".tmp_{final_path.name}_{os.getpid()}_{time.time_ns()}.out"
            src_conn: sqlite3.Connection | None = None
            dst_conn: sqlite3.Connection | None = None
            verified = False
            counts: dict[str, int] = {}
            try:
                src_conn = sqlite3.connect(str(self.db.db_path), timeout=30.0)
                src_conn.execute("PRAGMA busy_timeout=15000;")
                dst_conn = sqlite3.connect(str(tmp_db), timeout=30.0)
                # Copy in chunks so concurrent WAL writers are never starved.
                src_conn.backup(dst_conn, pages=256, sleep=0.005)
                dst_conn.commit()
                dst_conn.close()
                dst_conn = None
                src_conn.close()
                src_conn = None

                if verify:
                    check = _inspect_sqlite_file(tmp_db)
                    if not check["ok"]:
                        raise RuntimeError(f"热备快照完整性校验失败: {check['quick_check']}")
                    verified = True
                    counts = check["counts"]

                if compress:
                    with open(tmp_db, "rb") as f_in, gzip.open(tmp_out, "wb", compresslevel=6) as f_out:
                        shutil.copyfileobj(f_in, f_out, length=1024 * 256)
                    os.replace(tmp_out, final_path)
                    try:
                        tmp_db.unlink(missing_ok=True)
                    except OSError:
                        pass
                else:
                    os.replace(tmp_db, final_path)
            except BaseException:
                for conn in (dst_conn, src_conn):
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
                for leftover in (tmp_db, tmp_out):
                    try:
                        leftover.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise

            self.db.set_meta("last_backup_at", now_iso())
            self.db.set_meta("last_backup_file", final_path.name)

            keep = self.max_keep if max_keep is None else max(1, int(max_keep))
            self._prune_unlocked(keep, protect_filename=final_path.name)

            info = _parse_backup_file(final_path)
            if info is None:
                stat = final_path.stat()
                info = BackupInfo(
                    filename=final_path.name,
                    path=str(final_path),
                    size_bytes=int(stat.st_size),
                    created_at=now_iso(),
                    compressed=compress,
                    label=safe_label,
                )
            info.verified = verified
            if counts:
                info.account_count = counts.get("accounts")
                info.session_count = counts.get("account_sessions")
            return info

    def _prune_unlocked(self, max_keep: int, *, protect_filename: str = "") -> list[str]:
        backups = self.list_backups()
        if protect_filename:
            protected = [b for b in backups if b.filename == protect_filename]
            others = [b for b in backups if b.filename != protect_filename]
            backups = protected + others
        removed: list[str] = []
        kept = backups[:max_keep]
        for stale in backups[max_keep:]:
            if protect_filename and stale.filename == protect_filename:
                continue
            try:
                Path(stale.path).unlink(missing_ok=True)
                removed.append(stale.filename)
            except OSError:
                pass

        # Enforce total backup directory size cap (always retaining at least the newest 1 backup).
        if self.max_total_bytes > 0 and len(kept) > 1:
            total_bytes = sum(b.size_bytes for b in kept)
            while len(kept) > 1 and total_bytes > self.max_total_bytes:
                oldest = kept[-1]
                if protect_filename and oldest.filename == protect_filename:
                    break
                kept.pop()
                try:
                    Path(oldest.path).unlink(missing_ok=True)
                    removed.append(oldest.filename)
                    total_bytes -= oldest.size_bytes
                except OSError:
                    break
        return removed

    def delete_backup(self, filename: str) -> bool:
        with self._op_lock:
            target = self.resolve_backup_path(filename)
            target.unlink()
            return True

    def verify_backup(self, filename: str) -> dict[str, Any]:
        target = self.resolve_backup_path(filename)
        if target.name.endswith(".db.gz"):
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                with gzip.open(target, "rb") as f_in, open(tmp_path, "wb") as f_out:
                    shutil.copyfileobj(f_in, f_out, length=1024 * 256)
                result = _inspect_sqlite_file(tmp_path)
            finally:
                tmp_path.unlink(missing_ok=True)
        else:
            result = _inspect_sqlite_file(target)
        return {
            "filename": target.name,
            "size_bytes": int(target.stat().st_size),
            **result,
        }

    def restore_backup(self, filename: str, *, create_safety_backup: bool = True) -> dict[str, Any]:
        """Safely restore a verified snapshot into the live SQLite database under maintenance_lock()."""
        target = self.resolve_backup_path(filename)
        self.db.flush_hooks()
        safety_info: BackupInfo | None = None
        if create_safety_backup:
            safety_info = self.create_backup(label="pre-restore", compress=True, verify=True)

        with self._op_lock:
            tmp_path: Path | None = None
            src_file = target
            if target.name.endswith(".db.gz"):
                with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                with gzip.open(target, "rb") as f_in, open(tmp_path, "wb") as f_out:
                    shutil.copyfileobj(f_in, f_out, length=1024 * 256)
                src_file = tmp_path

            try:
                check = _inspect_sqlite_file(src_file)
                if not check["ok"]:
                    raise RuntimeError(f"目标备份文件损坏，已取消恢复: {check['quick_check']}")

                # Flush any pending async writes before acquiring the exclusive maintenance barrier.
                self.db.flush_hooks()
                # Block new queries, drain in-flight reads to zero, hold write lock, drop pooled conns.
                with self.db.maintenance_lock():
                    self.db.close_all()
                    src_conn = sqlite3.connect(str(src_file), timeout=30.0)
                    dst_conn = sqlite3.connect(str(self.db.db_path), timeout=30.0)
                    try:
                        dst_conn.execute("PRAGMA busy_timeout=15000;")
                        src_conn.backup(dst_conn, pages=256, sleep=0.005)
                        dst_conn.commit()
                    finally:
                        dst_conn.close()
                        src_conn.close()
                    # Re-apply WAL pragmas & schema metadata on fresh connection
                    self.db._init_schema()
                return {
                    "ok": True,
                    "restored_from": target.name,
                    "safety_backup": safety_info.filename if safety_info else "",
                    "counts": check["counts"],
                }
            finally:
                if tmp_path is not None:
                    tmp_path.unlink(missing_ok=True)

    def is_auto_backup_due(self) -> bool:
        if self.auto_interval_hours <= 0:
            return False
        if not self.db.db_path.is_file():
            return False
        backups = self.list_backups()
        if not backups:
            return True
        latest_path = Path(backups[0].path)
        try:
            age_seconds = max(0.0, time.time() - latest_path.stat().st_mtime)
        except OSError:
            return True
        return age_seconds >= self.auto_interval_hours * 3600.0

    def trigger_startup_backup_async(self, on_complete=None) -> bool:
        """Run a non-blocking hot backup in a background thread if due."""
        if not self.is_auto_backup_due():
            return False

        def _worker() -> None:
            try:
                info = self.create_backup(label="auto", compress=True, verify=True)
                if callable(on_complete):
                    on_complete(info, None)
            except Exception as exc:
                if callable(on_complete):
                    on_complete(None, exc)
            finally:
                self.db.close_current_thread()

        t = threading.Thread(target=_worker, name="sqlite-hot-backup", daemon=True)
        self._bg_thread = t
        t.start()
        return True

    def run_maintenance(
        self,
        *,
        clean_orphans: bool = True,
        sanitize_task_results: bool = True,
        max_event_logs: int = 3000,
        max_tasks: int = 300,
        compact_sessions: bool = True,
        vacuum: bool = True,
        create_safety_backup: bool = True,
    ) -> dict[str, Any]:
        """Clean orphan sessions, compact bloated sessions, prune old tasks/logs, and VACUUM."""
        import json
        from .repo_accounts import AccountsRepo
        from .repo_tasks import sanitize_task_result

        def _total_db_bytes() -> int:
            total = 0
            for p in (self.db.db_path, Path(f"{self.db.db_path}-wal")):
                try:
                    if p.is_file():
                        total += int(p.stat().st_size)
                except OSError:
                    pass
            return total

        self.db.flush_hooks()
        size_before = _total_db_bytes()
        safety_info: BackupInfo | None = None
        if create_safety_backup and self.db.db_path.is_file():
            recent_pre = self._find_recent_pre_cleanup_backup()
            if recent_pre is not None:
                safety_info = recent_pre
            else:
                safety_info = self.create_backup(label="pre-cleanup", compress=True, verify=True)

        orphans_deleted = 0
        task_items_sanitized = 0
        events_pruned = 0
        tasks_pruned = 0
        sessions_compacted = 0
        session_bytes_saved = 0
        valid_emails: set[str] = set()
        valid_account_ids: set[str] = set()

        with self._op_lock:
            with self.db.write_tx() as conn:
                if clean_orphans:
                    cur = conn.execute(
                        "DELETE FROM account_sessions "
                        "WHERE NOT EXISTS (SELECT 1 FROM accounts a WHERE a.email = account_sessions.email)"
                    )
                    orphans_deleted = int(cur.rowcount or 0)
                    valid_emails = {
                        str(r["email"] or "").strip().lower()
                        for r in conn.execute(
                            "SELECT email FROM accounts WHERE TRIM(COALESCE(email, '')) != ''"
                        ).fetchall()
                        if str(r["email"] or "").strip()
                    }
                    if valid_emails:
                        for srow in conn.execute(
                            "SELECT session_json, extra_json FROM account_sessions "
                            "WHERE EXISTS (SELECT 1 FROM accounts a WHERE a.email = account_sessions.email)"
                        ).fetchall():
                            for raw_col in (srow["session_json"], srow["extra_json"]):
                                raw_txt = str(raw_col or "").strip()
                                if not raw_txt or raw_txt == "{}":
                                    continue
                                try:
                                    obj = json.loads(raw_txt)
                                except Exception:
                                    continue
                                if not isinstance(obj, dict):
                                    continue
                                aid = str(obj.get("account_id") or "").strip()
                                if aid:
                                    valid_account_ids.add(aid)
                                acct_obj = obj.get("account")
                                if isinstance(acct_obj, dict):
                                    aid2 = str(acct_obj.get("id") or acct_obj.get("account_id") or "").strip()
                                    if aid2:
                                        valid_account_ids.add(aid2)

                if sanitize_task_results:
                    rows = conn.execute(
                        "SELECT id, result_json FROM task_items WHERE LENGTH(COALESCE(result_json, '')) > 40"
                    ).fetchall()
                    updates: list[tuple[str, int]] = []
                    for row in rows:
                        raw = str(row["result_json"] or "")
                        try:
                            parsed = json.loads(raw)
                        except Exception:
                            continue
                        if not isinstance(parsed, dict):
                            continue
                        cleaned = sanitize_task_result(parsed)
                        new_raw = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
                        if new_raw != raw:
                            updates.append((new_raw, int(row["id"])))
                    if updates:
                        conn.executemany("UPDATE task_items SET result_json = ? WHERE id = ?", updates)
                        task_items_sanitized = len(updates)

                keep_tasks = int(max_tasks or 0)
                if keep_tasks > 0:
                    stale_rows = conn.execute(
                        """
                        SELECT task_id FROM tasks
                        WHERE status NOT IN ('queued', 'running')
                          AND task_id NOT IN (
                              SELECT task_id FROM tasks
                              ORDER BY created_at DESC, rowid DESC
                              LIMIT ?
                          )
                        """,
                        (keep_tasks,),
                    ).fetchall()
                    stale_ids = [str(r["task_id"]) for r in stale_rows]
                    if stale_ids:
                        for i in range(0, len(stale_ids), 500):
                            chunk = stale_ids[i : i + 500]
                            ph = ",".join("?" for _ in chunk)
                            conn.execute(f"DELETE FROM task_items WHERE task_id IN ({ph})", chunk)
                            cur = conn.execute(f"DELETE FROM tasks WHERE task_id IN ({ph})", chunk)
                            tasks_pruned += int(cur.rowcount or 0)

                keep_n = int(max_event_logs or 0)
                if keep_n > 0:
                    cur = conn.execute(
                        "DELETE FROM event_logs WHERE id NOT IN ("
                        "SELECT id FROM event_logs ORDER BY id DESC LIMIT ?"
                        ")",
                        (keep_n,),
                    )
                    events_pruned = int(cur.rowcount or 0)

            if compact_sessions:
                compact_stats = AccountsRepo(self.db).compact_existing_sessions()
                sessions_compacted = int(compact_stats.get("compacted") or 0)
                session_bytes_saved = int(compact_stats.get("bytes_saved") or 0)

            if vacuum:
                self.db.flush_hooks()
                with self.db.maintenance_lock():
                    conn = self.db.connect()
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    conn.execute("VACUUM;")
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

        is_prod_db = self.db.db_path.resolve() == WORKBENCH_DB_PATH.resolve()
        hook_ctx = MaintenanceContext(
            db_path=self.db.db_path,
            is_prod_db=is_prod_db,
            clean_orphans=bool(clean_orphans),
            valid_emails=frozenset(valid_emails),
            valid_account_ids=frozenset(valid_account_ids),
            root_dir=ROOT_DIR,
        )
        hook_stats: dict[str, Any] = dict(_DEFAULT_HOOK_STATS)
        for hook in list(self._maintenance_hooks):
            try:
                delta = hook(hook_ctx)
            except Exception:
                continue
            if not isinstance(delta, dict):
                continue
            for key, value in delta.items():
                if key in _DEFAULT_HOOK_STATS:
                    hook_stats[key] = int(value or 0)
                else:
                    hook_stats[key] = value

        size_after = _total_db_bytes()
        result: dict[str, Any] = {
            **hook_stats,
            "ok": True,
            "safety_backup": safety_info.filename if safety_info else "",
            "orphan_sessions_deleted": orphans_deleted,
            "orphan_fingerprints_deleted": int(hook_stats.get("orphan_fingerprints_deleted") or 0),
            "auth_cdn_cache_pruned": int(hook_stats.get("auth_cdn_cache_pruned") or 0),
            "auth_cdn_cache_bytes_freed": int(hook_stats.get("auth_cdn_cache_bytes_freed") or 0),
            "icloud_captures_pruned": int(hook_stats.get("icloud_captures_pruned") or 0),
            "icloud_captures_bytes_freed": int(hook_stats.get("icloud_captures_bytes_freed") or 0),
            "task_items_sanitized": task_items_sanitized,
            "tasks_pruned": tasks_pruned,
            "event_logs_pruned": events_pruned,
            "sessions_compacted": sessions_compacted,
            "session_bytes_saved": session_bytes_saved,
            "vacuumed": bool(vacuum),
            "size_before_bytes": size_before,
            "size_after_bytes": size_after,
            "saved_bytes": max(0, size_before - size_after),
        }
        return result

    def wait_background(self, timeout: float = 10.0) -> None:
        t = self._bg_thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
