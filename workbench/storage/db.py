"""Thread-safe SQLite WAL database manager for Workbench v2."""
from __future__ import annotations

import sqlite3
import threading
import time
import weakref
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from workbench.config import DB_SCHEMA_VERSION, WORKBENCH_DB_PATH

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    email                TEXT PRIMARY KEY COLLATE NOCASE,
    account_type         TEXT NOT NULL DEFAULT 'free',
    group_name           TEXT NOT NULL DEFAULT '未分组',
    status               TEXT NOT NULL DEFAULT '',
    last_activity        TEXT NOT NULL DEFAULT '',
    raw                  TEXT NOT NULL DEFAULT '',
    mail_password        TEXT NOT NULL DEFAULT '',
    client_id            TEXT NOT NULL DEFAULT '',
    refresh_token        TEXT NOT NULL DEFAULT '',
    mail_api_url         TEXT NOT NULL DEFAULT '',
    openai_password      TEXT NOT NULL DEFAULT '',
    openai_mfa_enabled   INTEGER NOT NULL DEFAULT 0,
    openai_mfa_method    TEXT NOT NULL DEFAULT '',
    openai_totp_secret   TEXT NOT NULL DEFAULT '',
    openai_rt            TEXT NOT NULL DEFAULT '',
    auth_phone_number    TEXT NOT NULL DEFAULT '',
    auth_phone_sms_url   TEXT NOT NULL DEFAULT '',
    notes                TEXT NOT NULL DEFAULT '',
    link_attempt_count   INTEGER NOT NULL DEFAULT 0,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_accounts_group_status ON accounts(group_name, status);
CREATE INDEX IF NOT EXISTS idx_accounts_type ON accounts(account_type);
CREATE INDEX IF NOT EXISTS idx_accounts_type_nocase ON accounts(account_type COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS idx_accounts_openai_rt_nonempty ON accounts(openai_rt) WHERE openai_rt != '';
CREATE INDEX IF NOT EXISTS idx_accounts_updated_at ON accounts(updated_at DESC);

CREATE TABLE IF NOT EXISTS account_sessions (
    email                TEXT PRIMARY KEY COLLATE NOCASE,
    access_token         TEXT NOT NULL DEFAULT '',
    token_exp            INTEGER NOT NULL DEFAULT 0,
    openai_created_ts    INTEGER NOT NULL DEFAULT 0,
    plan_exp             INTEGER NOT NULL DEFAULT 0,
    plan_expires_at      TEXT NOT NULL DEFAULT '',
    session_json         TEXT NOT NULL DEFAULT '',
    storage_state_json   TEXT NOT NULL DEFAULT '',
    liveness_status      TEXT NOT NULL DEFAULT '',
    iq_status            TEXT NOT NULL DEFAULT '',
    iq_difficulty        TEXT NOT NULL DEFAULT '',
    iq_json              TEXT NOT NULL DEFAULT '{}',
    quota_json           TEXT NOT NULL DEFAULT '{}',
    promo_json           TEXT NOT NULL DEFAULT '{}',
    trial_json           TEXT NOT NULL DEFAULT '{}',
    paylink_url          TEXT NOT NULL DEFAULT '',
    paylink_mode         TEXT NOT NULL DEFAULT '',
    promo_eligible       INTEGER NOT NULL DEFAULT 0,
    has_session          INTEGER NOT NULL DEFAULT 0,
    team_role            TEXT NOT NULL DEFAULT '',
    extra_json           TEXT NOT NULL DEFAULT '{}',
    updated_at           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_liveness ON account_sessions(liveness_status);
CREATE INDEX IF NOT EXISTS idx_sessions_token_exp ON account_sessions(token_exp);

CREATE TABLE IF NOT EXISTS tasks (
    task_id              TEXT PRIMARY KEY,
    kind                 TEXT NOT NULL,
    status               TEXT NOT NULL,
    total                INTEGER NOT NULL DEFAULT 0,
    succeeded            INTEGER NOT NULL DEFAULT 0,
    failed               INTEGER NOT NULL DEFAULT 0,
    cancelled            INTEGER NOT NULL DEFAULT 0,
    config_json          TEXT NOT NULL DEFAULT '{}',
    summary              TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    finished_at          TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at DESC);

CREATE TABLE IF NOT EXISTS task_items (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id              TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    email                TEXT NOT NULL COLLATE NOCASE,
    status               TEXT NOT NULL DEFAULT 'pending',
    stage                TEXT NOT NULL DEFAULT '',
    message              TEXT NOT NULL DEFAULT '',
    result_json          TEXT NOT NULL DEFAULT '{}',
    elapsed_ms           INTEGER NOT NULL DEFAULT 0,
    updated_at           TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_task_items_task ON task_items(task_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS idx_task_items_task_email ON task_items(task_id, email);

CREATE TABLE IF NOT EXISTS rebind_requests (
    old_email            TEXT PRIMARY KEY COLLATE NOCASE,
    payload_json         TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS phones (
    number               TEXT PRIMARY KEY,
    payload_json         TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payment_cards (
    card_id              TEXT PRIMARY KEY,
    payload_json         TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv_settings (
    key                  TEXT PRIMARY KEY,
    value_json           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS event_logs (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    ts                   TEXT NOT NULL,
    epoch                REAL NOT NULL,
    level                TEXT NOT NULL DEFAULT 'info',
    task_id              TEXT NOT NULL DEFAULT '',
    email                TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    message              TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_event_logs_task ON event_logs(task_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_event_logs_level ON event_logs(level, id DESC);
CREATE INDEX IF NOT EXISTS idx_event_logs_email ON event_logs(email, id DESC);
"""


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class WorkbenchDB:
    """Thread-safe SQLite WAL store with per-thread connection pooling, orphan reaping, and maintenance barrier."""

    def __init__(self, db_path: Path | str = WORKBENCH_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._conns_lock = threading.Lock()
        self._all_conns: set[sqlite3.Connection] = set()
        self._conn_entries: dict[int, tuple[weakref.ref[threading.Thread] | None, sqlite3.Connection]] = {}
        self._conn_generation = 0
        self._write_lock = threading.RLock()
        self._write_version = 0
        self._version_lock = threading.Lock()

        # Read/write maintenance barrier for safe restore_backup() & VACUUM
        self._barrier_cond = threading.Condition(threading.Lock())
        self._active_reads = 0
        self._maintenance_waiting = 0
        self._in_maintenance = False
        self._maintenance_owner: int | None = None
        self._maintenance_depth = 0

        # Optional pre-close flush hooks (e.g., async LogsRepo)
        self._flush_hooks: list[Callable[[], None]] = []
        self._hooks_lock = threading.Lock()

        try:
            self._init_schema()
        except BaseException:
            self.close_all()
            raise

    @property
    def write_version(self) -> int:
        with self._version_lock:
            return self._write_version

    def bump_write_version(self) -> int:
        with self._version_lock:
            self._write_version += 1
            return self._write_version

    def register_flush_hook(self, hook: Callable[[], None]) -> None:
        with self._hooks_lock:
            if hook not in self._flush_hooks:
                self._flush_hooks.append(hook)

    def unregister_flush_hook(self, hook: Callable[[], None]) -> None:
        with self._hooks_lock:
            self._flush_hooks = [h for h in self._flush_hooks if h is not hook]

    def flush_hooks(self) -> None:
        with self._hooks_lock:
            hooks = list(self._flush_hooks)
        for hook in hooks:
            try:
                hook()
            except Exception:
                pass

    def _is_maintenance_owner(self) -> bool:
        return self._in_maintenance and self._maintenance_owner == threading.get_ident()

    def _wait_if_maintenance(self) -> None:
        if not self._in_maintenance and self._maintenance_waiting == 0:
            return
        cur_tid = threading.get_ident()
        with self._barrier_cond:
            while (self._in_maintenance or self._maintenance_waiting > 0) and self._maintenance_owner != cur_tid:
                self._barrier_cond.wait(timeout=0.5)

    def begin_maintenance(self, timeout: float = 30.0) -> None:
        """Acquire exclusive maintenance barrier: block new queries, drain in-flight reads, hold write lock."""
        self._write_lock.acquire()
        cur_tid = threading.get_ident()
        try:
            with self._barrier_cond:
                if self._in_maintenance and self._maintenance_owner == cur_tid:
                    self._maintenance_depth += 1
                    return
                self._maintenance_waiting += 1
                self._in_maintenance = True
                self._maintenance_owner = cur_tid
                deadline = time.monotonic() + max(0.1, float(timeout))
                while self._active_reads > 0:
                    remain = deadline - time.monotonic()
                    if remain <= 0:
                        self._maintenance_waiting -= 1
                        self._in_maintenance = False
                        self._maintenance_owner = None
                        self._barrier_cond.notify_all()
                        raise TimeoutError("等待在途数据库读连接归零超时")
                    self._barrier_cond.wait(timeout=min(0.25, remain))
                self._maintenance_waiting -= 1
                self._maintenance_depth = 1
        except BaseException:
            self._write_lock.release()
            raise

    def end_maintenance(self) -> None:
        """Release the maintenance barrier acquired by begin_maintenance()."""
        cur_tid = threading.get_ident()
        with self._barrier_cond:
            if not self._in_maintenance or self._maintenance_owner != cur_tid:
                return
            self._maintenance_depth = max(0, self._maintenance_depth - 1)
            if self._maintenance_depth == 0:
                self._in_maintenance = False
                self._maintenance_owner = None
                self.bump_write_version()
                self._barrier_cond.notify_all()
        self._write_lock.release()

    @contextmanager
    def maintenance_lock(self, timeout: float = 30.0) -> Iterator[None]:
        """Context manager blocking new reads/writes and draining in-flight reads before maintenance."""
        self.begin_maintenance(timeout=timeout)
        try:
            yield
        finally:
            self.end_maintenance()

    def reap_orphan_connections(self) -> int:
        """Close and remove SQLite connections whose owning threads have exited."""
        stale_conns: list[sqlite3.Connection] = []
        with self._conns_lock:
            for cid, (t_ref, conn) in list(self._conn_entries.items()):
                thread_obj = t_ref() if t_ref is not None else None
                if thread_obj is None or not thread_obj.is_alive():
                    self._conn_entries.pop(cid, None)
                    self._all_conns.discard(conn)
                    stale_conns.append(conn)
        for conn in stale_conns:
            try:
                conn.close()
            except Exception:
                pass
        return len(stale_conns)

    def connect(self) -> sqlite3.Connection:
        self._wait_if_maintenance()
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        conn_gen: int = getattr(self._local, "gen", -1)
        if conn is not None and conn_gen == self._conn_generation:
            return conn

        # Reap connections left behind by exited worker threads before opening a new one.
        self.reap_orphan_connections()

        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            isolation_level=None,  # explicit BEGIN / COMMIT
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-16000;")

        cur_thread = threading.current_thread()
        try:
            t_ref: weakref.ref[threading.Thread] | None = weakref.ref(cur_thread)
        except TypeError:
            t_ref = None

        with self._conns_lock:
            self._all_conns.add(conn)
            self._conn_entries[id(conn)] = (t_ref, conn)
            self._local.conn = conn
            self._local.gen = self._conn_generation
        return conn

    def close_current_thread(self) -> None:
        """Close and detach the current thread's pooled SQLite connection."""
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            with self._conns_lock:
                self._all_conns.discard(conn)
                self._conn_entries.pop(id(conn), None)
            try:
                conn.close()
            except Exception:
                pass
        for attr in ("conn", "gen", "tx_depth"):
            if hasattr(self._local, attr):
                try:
                    delattr(self._local, attr)
                except Exception:
                    pass

    def _init_schema(self) -> None:
        # Configure WAL mode and base DDL outside write_tx() because sqlite3.Connection.executescript()
        # implicitly issues COMMIT before running, which would otherwise terminate BEGIN IMMEDIATE.
        base_conn = self.connect()
        base_conn.execute("PRAGMA journal_mode=WAL;")
        base_conn.executescript(SCHEMA_SQL)

        with self.write_tx() as conn:
            acct_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(accounts)").fetchall()}
            if "notes" not in acct_cols:
                conn.execute("ALTER TABLE accounts ADD COLUMN notes TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_accounts_type_nocase ON accounts(account_type COLLATE NOCASE)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_accounts_openai_rt_nonempty "
                "ON accounts(openai_rt) WHERE openai_rt != ''"
            )

            sess_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(account_sessions)").fetchall()}
            added_materialized = False
            if "plan_exp" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN plan_exp INTEGER NOT NULL DEFAULT 0")
            if "openai_created_ts" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN openai_created_ts INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_openai_created_ts ON account_sessions(openai_created_ts)")
            if "plan_expires_at" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN plan_expires_at TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_plan_exp ON account_sessions(plan_exp)")
            if "iq_status" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN iq_status TEXT NOT NULL DEFAULT ''")
            if "iq_difficulty" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN iq_difficulty TEXT NOT NULL DEFAULT ''")
            if "iq_json" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN iq_json TEXT NOT NULL DEFAULT '{}'")
            if "quota_json" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN quota_json TEXT NOT NULL DEFAULT '{}'")
            if "promo_eligible" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN promo_eligible INTEGER NOT NULL DEFAULT 0")
                added_materialized = True
            if "has_session" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN has_session INTEGER NOT NULL DEFAULT 0")
                added_materialized = True
            if "team_role" not in sess_cols:
                conn.execute("ALTER TABLE account_sessions ADD COLUMN team_role TEXT NOT NULL DEFAULT ''")

            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_promo_eligible ON account_sessions(promo_eligible)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_has_session ON account_sessions(has_session)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_team_role ON account_sessions(team_role)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_iq_status ON account_sessions(iq_status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_task_items_email ON task_items(email)")

            meta_row = conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'materialized_session_cols_v1'"
            ).fetchone()
            if added_materialized or not meta_row:
                conn.execute(
                    """
                    UPDATE account_sessions
                    SET
                        has_session = CASE
                            WHEN COALESCE(access_token, '') != '' OR COALESCE(storage_state_json, '') != ''
                            THEN 1 ELSE 0
                        END,
                        promo_eligible = CASE
                            WHEN COALESCE(trial_json, '') LIKE '%"trial_check_eligible":true%'
                              OR COALESCE(promo_json, '') LIKE '%"promo_eligible":true%'
                              OR COALESCE(promo_json, '') LIKE '%"promo_team_status":"eligible"%'
                              OR COALESCE(promo_json, '') LIKE '%"promo_plus_status":"eligible"%'
                            THEN 1
                            WHEN COALESCE(promo_json, '') LIKE '%"promo_eligible":false%'
                            THEN -1
                            ELSE 0
                        END
                    WHERE
                        has_session != (
                            CASE
                                WHEN COALESCE(access_token, '') != '' OR COALESCE(storage_state_json, '') != ''
                                THEN 1 ELSE 0
                            END
                        )
                        OR promo_eligible != (
                            CASE
                                WHEN COALESCE(trial_json, '') LIKE '%"trial_check_eligible":true%'
                                  OR COALESCE(promo_json, '') LIKE '%"promo_eligible":true%'
                                  OR COALESCE(promo_json, '') LIKE '%"promo_team_status":"eligible"%'
                                  OR COALESCE(promo_json, '') LIKE '%"promo_plus_status":"eligible"%'
                                THEN 1
                                WHEN COALESCE(promo_json, '') LIKE '%"promo_eligible":false%'
                                THEN -1
                                ELSE 0
                            END
                        )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO schema_meta(key, value, updated_at)
                    VALUES ('materialized_session_cols_v1', '1', ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (now_iso(),),
                )

            conn.execute(
                """
                INSERT INTO schema_meta(key, value, updated_at)
                VALUES ('schema_version', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (str(DB_SCHEMA_VERSION), now_iso()),
            )

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        cur_tid = threading.get_ident()
        tracked = False
        with self._barrier_cond:
            while (self._in_maintenance or self._maintenance_waiting > 0) and self._maintenance_owner != cur_tid:
                self._barrier_cond.wait(timeout=0.5)
            if self._maintenance_owner != cur_tid:
                self._active_reads += 1
                tracked = True
        try:
            yield self.connect()
        finally:
            if tracked:
                with self._barrier_cond:
                    self._active_reads = max(0, self._active_reads - 1)
                    if self._active_reads == 0:
                        self._barrier_cond.notify_all()

    @contextmanager
    def write_tx(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self.connect()
            depth = int(getattr(self._local, "tx_depth", 0) or 0)
            outermost = depth == 0 and not conn.in_transaction
            if outermost:
                conn.execute("BEGIN IMMEDIATE;")
            self._local.tx_depth = depth + 1
            try:
                yield conn
                if outermost and conn.in_transaction:
                    conn.execute("COMMIT;")
                    self.bump_write_version()
            except BaseException:
                if outermost and conn.in_transaction:
                    try:
                        conn.execute("ROLLBACK;")
                    except Exception:
                        pass
                raise
            finally:
                next_depth = max(0, int(getattr(self._local, "tx_depth", 1) or 1) - 1)
                self._local.tx_depth = next_depth

    def get_meta(self, key: str, default: str = "") -> str:
        with self.read() as conn:
            row = conn.execute("SELECT value FROM schema_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO schema_meta(key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, str(value), now_iso()),
            )

    def close_all(self) -> None:
        if not self._is_maintenance_owner():
            self.flush_hooks()
        with self._conns_lock:
            self._conn_generation += 1
            conns = list(self._all_conns)
            self._all_conns.clear()
            self._conn_entries.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass
        for attr in ("conn", "gen", "tx_depth"):
            if hasattr(self._local, attr):
                try:
                    delattr(self._local, attr)
                except Exception:
                    pass
