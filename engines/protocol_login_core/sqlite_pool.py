"""Shared per-file SQLite lock coordination and optional thread-local connection pooling.

Design notes:
- Multiple stores (`CdkAndConfigStore`, `MetricsStore`, `fingerprint_store`) share
  `data/desk_metrics.db`. Coordinating them through a single re-entrant lock per
  normalized DB file path prevents cross-store `SQLITE_BUSY` sleep storms.
- `PRAGMA journal_mode=WAL` is persistent in the SQLite header and should be run
  once during schema initialization (`init_wal_once`), NOT on every connection open.
- `SQLiteConnectionPool(..., persistent=True)` keeps one warm connection per thread
  (enabled for long-lived production singletons in `server.py`), while defaulting to
  `persistent=False` so short-lived instances inside Windows `TemporaryDirectory`
  unit tests never leave open OS file handles at teardown.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import weakref
from pathlib import Path
from typing import Any

_REGISTRY_LOCK = threading.Lock()
_DB_FILE_LOCKS: dict[str, threading.RLock] = {}
_POOLS_BY_PATH: dict[str, list[weakref.ref[SQLiteConnectionPool]]] = {}


def _normalize_db_key(db_path: Path | str) -> str:
    resolved = str(Path(db_path).resolve())
    return resolved.lower() if os.name == "nt" else resolved


def get_db_file_lock(db_path: Path | str) -> threading.RLock:
    """Return a shared re-entrant lock for all stores targeting the same SQLite file."""
    key = _normalize_db_key(db_path)
    with _REGISTRY_LOCK:
        lk = _DB_FILE_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _DB_FILE_LOCKS[key] = lk
        return lk


def init_wal_once(conn: sqlite3.Connection) -> None:
    """Enable WAL mode once during DB initialization (persists in SQLite file header)."""
    raw = unwrap_raw_connection(conn)
    raw.execute("PRAGMA journal_mode=WAL;")
    raw.execute("PRAGMA synchronous=NORMAL;")


def unwrap_raw_connection(conn: Any) -> sqlite3.Connection:
    """Return the underlying `sqlite3.Connection` (needed by C APIs like `.backup()`)."""
    raw = getattr(conn, "_raw_conn", None)
    return raw if isinstance(raw, sqlite3.Connection) else conn


class _PooledConnectionProxy:
    """Thin proxy over a thread-local `sqlite3.Connection` whose `.close()` returns it to the pool."""

    __slots__ = ("_raw_conn", "_pool", "_closed")

    def __init__(self, raw_conn: sqlite3.Connection, pool: SQLiteConnectionPool) -> None:
        self._raw_conn = raw_conn
        self._pool = pool
        self._closed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw_conn, name)

    def execute(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._raw_conn.execute(*args, **kwargs)

    def executemany(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._raw_conn.executemany(*args, **kwargs)

    def executescript(self, *args: Any, **kwargs: Any) -> sqlite3.Cursor:
        return self._raw_conn.executescript(*args, **kwargs)

    def commit(self) -> None:
        self._raw_conn.commit()

    def rollback(self) -> None:
        self._raw_conn.rollback()

    def backup(self, target: Any, **kwargs: Any) -> None:
        self._raw_conn.backup(unwrap_raw_connection(target), **kwargs)

    @property
    def in_transaction(self) -> bool:
        return bool(self._raw_conn.in_transaction)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._pool._release_thread_conn(self._raw_conn)

    def __enter__(self) -> _PooledConnectionProxy:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc_type is not None and self._raw_conn.in_transaction:
            try:
                self._raw_conn.rollback()
            except Exception:
                pass
        self.close()


def _close_dead_thread_conn(
    pool_ref: weakref.ref[SQLiteConnectionPool],
    raw_conn: sqlite3.Connection,
) -> None:
    """Close a pooled connection when its owning thread is garbage-collected."""
    pool = pool_ref()
    if pool is not None:
        pool._reclaim_conn(raw_conn)
    else:
        try:
            raw_conn.close()
        except Exception:
            pass


class SQLiteConnectionPool:
    """Per-store SQLite connection factory with optional thread-local connection reuse."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        timeout: float = 15.0,
        isolation_level: str | None = None,
        persistent: bool = False,
        cache_size_kb: int = 16384,
    ) -> None:
        self.db_path = Path(db_path)
        self._path_key = _normalize_db_key(self.db_path)
        self._timeout = max(1.0, float(timeout))
        self._isolation_level = isolation_level
        self._persistent = bool(persistent)
        self._cache_size_kb = max(1024, int(cache_size_kb))
        self._local = threading.local()
        self._track_lock = threading.Lock()
        self._open_conns: set[sqlite3.Connection] = set()
        self._conn_owners: dict[sqlite3.Connection, weakref.ref[threading.Thread]] = {}
        self._conn_finalizers: dict[sqlite3.Connection, weakref.finalize] = {}
        self._generation = 0

        with _REGISTRY_LOCK:
            bucket = _POOLS_BY_PATH.setdefault(self._path_key, [])
            bucket[:] = [ref for ref in bucket if ref() is not None]
            bucket.append(weakref.ref(self))

    @property
    def persistent(self) -> bool:
        return self._persistent

    def set_persistent(self, enabled: bool) -> None:
        want = bool(enabled)
        if want == self._persistent:
            return
        if not want:
            self.close_all()
        self._persistent = want

    def _open_raw(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=self._timeout,
            isolation_level=self._isolation_level,
            check_same_thread=False,
        )
        busy_ms = int(round(self._timeout * 1000))
        conn.execute(f"PRAGMA busy_timeout={busy_ms};")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute(f"PRAGMA cache_size=-{self._cache_size_kb};")
        return conn

    def connect(self) -> Any:
        if not self._persistent:
            return self._open_raw()

        # Re-entrancy guard: if this thread already has the pooled connection checked out,
        # hand back an independent raw connection so nested helpers never touch the outer tx.
        if getattr(self._local, "in_use", False):
            return self._open_raw()

        gen = self._generation
        cached_gen = getattr(self._local, "gen", -1)
        raw: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if raw is not None and cached_gen == gen:
            try:
                if raw.in_transaction:
                    raw.rollback()
                self._local.in_use = True
                return _PooledConnectionProxy(raw, self)
            except sqlite3.Error:
                self._discard_raw(raw)
                raw = None

        if raw is not None:
            self._discard_raw(raw)

        self.reap_dead_threads()
        new_conn = self._open_raw()
        cur_thread = threading.current_thread()
        owner_ref = weakref.ref(cur_thread)
        fin = weakref.finalize(cur_thread, _close_dead_thread_conn, weakref.ref(self), new_conn)
        with self._track_lock:
            gen = self._generation
            self._open_conns.add(new_conn)
            self._conn_owners[new_conn] = owner_ref
            self._conn_finalizers[new_conn] = fin
        self._local.conn = new_conn
        self._local.gen = gen
        self._local.in_use = True
        return _PooledConnectionProxy(new_conn, self)

    def _release_thread_conn(self, raw_conn: sqlite3.Connection) -> None:
        if getattr(self._local, "conn", None) is raw_conn:
            self._local.in_use = False
        try:
            if raw_conn.in_transaction:
                raw_conn.rollback()
        except Exception:
            self._discard_raw(raw_conn)
            return
        if not self._persistent:
            self._discard_raw(raw_conn)

    def _reclaim_conn(self, raw_conn: sqlite3.Connection) -> None:
        with self._track_lock:
            if raw_conn not in self._open_conns:
                return
            self._open_conns.discard(raw_conn)
            self._conn_owners.pop(raw_conn, None)
            fin = self._conn_finalizers.pop(raw_conn, None)
        if fin is not None:
            fin.detach()
        try:
            if raw_conn.in_transaction:
                raw_conn.rollback()
        except Exception:
            pass
        try:
            raw_conn.close()
        except Exception:
            pass

    def reap_dead_threads(self) -> int:
        """Close pooled connections whose owning threads have exited."""
        dead_conns: list[sqlite3.Connection] = []
        dead_fins: list[weakref.finalize] = []
        with self._track_lock:
            for conn, owner_ref in list(self._conn_owners.items()):
                owner = owner_ref()
                if owner is None or not owner.is_alive():
                    self._open_conns.discard(conn)
                    self._conn_owners.pop(conn, None)
                    fin = self._conn_finalizers.pop(conn, None)
                    if fin is not None:
                        dead_fins.append(fin)
                    dead_conns.append(conn)
        for fin in dead_fins:
            fin.detach()
        for conn in dead_conns:
            try:
                if conn.in_transaction:
                    conn.rollback()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
        return len(dead_conns)

    def _discard_raw(self, raw_conn: sqlite3.Connection) -> None:
        with self._track_lock:
            self._open_conns.discard(raw_conn)
            self._conn_owners.pop(raw_conn, None)
            fin = self._conn_finalizers.pop(raw_conn, None)
        if fin is not None:
            fin.detach()
        if getattr(self._local, "conn", None) is raw_conn:
            self._local.conn = None
            self._local.gen = -1
            self._local.in_use = False
        try:
            raw_conn.close()
        except Exception:
            pass

    def close_all(self) -> None:
        """Close every pooled SQLite connection across all threads and bump pool generation."""
        with self._track_lock:
            self._generation += 1
            conns = list(self._open_conns)
            fins = list(self._conn_finalizers.values())
            self._open_conns.clear()
            self._conn_owners.clear()
            self._conn_finalizers.clear()
        for fin in fins:
            fin.detach()
        self._local.conn = None
        self._local.gen = -1
        self._local.in_use = False
        for conn in conns:
            try:
                if conn.in_transaction:
                    conn.rollback()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass


def close_pools_for_path(db_path: Path | str) -> None:
    """Close all registered pooled connections pointing to `db_path` (e.g. before DB restore or shutdown)."""
    key = _normalize_db_key(db_path)
    with _REGISTRY_LOCK:
        refs = list(_POOLS_BY_PATH.get(key) or [])
    for ref in refs:
        pool = ref()
        if pool is not None:
            pool.close_all()
