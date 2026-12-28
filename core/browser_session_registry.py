from __future__ import annotations

"""Thread-safe bounded storage for temporarily retained browser sessions."""

from collections import OrderedDict
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass
import threading
import time
from typing import Any, Callable


BrowserSession = tuple[Any, Any, str]


@dataclass(frozen=True)
class _Entry:
    value: BrowserSession
    expires_at: float


_MISSING = object()


def close_browser_session(session: BrowserSession) -> None:
    """Best-effort close in dependency order: context first, browser second."""

    context = session[0] if len(session) >= 1 else None
    browser = session[1] if len(session) >= 2 else None
    try:
        if context is not None:
            context.close()
    except Exception:
        pass
    try:
        if browser is not None:
            browser.close()
    except Exception:
        pass


class BrowserSessionRegistry(MutableMapping[str, BrowserSession]):
    """A dictionary-compatible LRU with an absolute TTL and owned cleanup.

    Entries are closed when replaced, expired, evicted, or cleared. ``pop`` keeps
    normal ``dict`` ownership semantics: the caller receives the live entry and
    becomes responsible for closing it.
    """

    def __init__(
        self,
        *,
        max_size: int = 3,
        ttl_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        close_callback: Callable[[BrowserSession], None] = close_browser_session,
    ) -> None:
        if int(max_size) < 1:
            raise ValueError("max_size must be at least 1")
        if float(ttl_seconds) <= 0:
            raise ValueError("ttl_seconds must be positive")
        self.max_size = int(max_size)
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._close_callback = close_callback
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._lock = threading.RLock()

    @staticmethod
    def _key(key: str) -> str:
        return str(key or "").strip().casefold()

    def _take_expired_locked(self, now: float) -> list[BrowserSession]:
        expired_keys = [key for key, entry in self._entries.items() if entry.expires_at <= now]
        return [self._entries.pop(key).value for key in expired_keys]

    def _close_many(self, sessions: list[BrowserSession]) -> None:
        for session in sessions:
            self._close_callback(session)

    def __getitem__(self, key: str) -> BrowserSession:
        normalized = self._key(key)
        expired: list[BrowserSession]
        with self._lock:
            expired = self._take_expired_locked(self._clock())
            try:
                entry = self._entries.pop(normalized)
            except KeyError:
                entry = None
            else:
                self._entries[normalized] = entry
        self._close_many(expired)
        if entry is None:
            raise KeyError(key)
        return entry.value

    def get(self, key: str, default: Any = None) -> BrowserSession | Any:
        try:
            return self[key]
        except KeyError:
            return default

    def __setitem__(self, key: str, value: BrowserSession) -> None:
        normalized = self._key(key)
        if not normalized:
            raise ValueError("browser session key cannot be empty")
        if not isinstance(value, tuple) or len(value) < 2:
            raise ValueError("browser session must contain context and browser")

        to_close: list[BrowserSession]
        with self._lock:
            now = self._clock()
            to_close = self._take_expired_locked(now)
            previous = self._entries.pop(normalized, None)
            if previous is not None:
                to_close.append(previous.value)
            self._entries[normalized] = _Entry(value=value, expires_at=now + self.ttl_seconds)
            while len(self._entries) > self.max_size:
                _evicted_key, evicted = self._entries.popitem(last=False)
                to_close.append(evicted.value)
        self._close_many(to_close)

    def __delitem__(self, key: str) -> None:
        normalized = self._key(key)
        expired: list[BrowserSession]
        with self._lock:
            expired = self._take_expired_locked(self._clock())
            try:
                del self._entries[normalized]
            except KeyError:
                missing = True
            else:
                missing = False
        self._close_many(expired)
        if missing:
            raise KeyError(key)

    def pop(self, key: str, default: Any = _MISSING) -> BrowserSession | Any:
        normalized = self._key(key)
        expired: list[BrowserSession]
        with self._lock:
            expired = self._take_expired_locked(self._clock())
            entry = self._entries.pop(normalized, None)
        self._close_many(expired)
        if entry is not None:
            return entry.value
        if default is _MISSING:
            raise KeyError(key)
        return default

    def __iter__(self) -> Iterator[str]:
        expired: list[BrowserSession]
        with self._lock:
            expired = self._take_expired_locked(self._clock())
            keys = tuple(self._entries)
        self._close_many(expired)
        return iter(keys)

    def __len__(self) -> int:
        expired: list[BrowserSession]
        with self._lock:
            expired = self._take_expired_locked(self._clock())
            size = len(self._entries)
        self._close_many(expired)
        return size

    def values(self) -> list[BrowserSession]:  # type: ignore[override]
        expired: list[BrowserSession]
        with self._lock:
            expired = self._take_expired_locked(self._clock())
            values = [entry.value for entry in self._entries.values()]
        self._close_many(expired)
        return values

    def clear(self) -> None:
        with self._lock:
            sessions = [entry.value for entry in self._entries.values()]
            self._entries.clear()
        self._close_many(sessions)

    def prune(self) -> int:
        """Close expired entries and return the number removed."""

        with self._lock:
            expired = self._take_expired_locked(self._clock())
        self._close_many(expired)
        return len(expired)

    close_all = clear
