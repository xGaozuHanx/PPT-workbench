"""Thread-safe real-time EventBus with ring buffer and SSE subscriber fan-out."""
from __future__ import annotations

import asyncio
import itertools
import json
import queue
import threading
import time
from collections import deque
from typing import Any, Callable


def _enqueue_async_drop_oldest(q: asyncio.Queue[dict[str, Any]], evt: dict[str, Any]) -> None:
    try:
        q.put_nowait(evt)
    except asyncio.QueueFull:
        try:
            q.get_nowait()
            q.put_nowait(evt)
        except Exception:
            pass


class EventBus:
    def __init__(
        self,
        *,
        max_history: int = 2000,
        log_sink: Callable[..., Any] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._seq = itertools.count(1)
        self._history: deque[dict[str, Any]] = deque(maxlen=max_history)
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()
        self._async_subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()
        self._log_sink = log_sink

    def publish(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            evt = {
                "seq": next(self._seq),
                "type": str(event_type),
                "ts": time.strftime("%H:%M:%S"),
                "epoch": time.time(),
                "data": dict(payload or {}),
            }
            self._history.append(evt)
            subs = list(self._subscribers)
            async_subs = list(self._async_subscribers)
        for q in subs:
            try:
                q.put_nowait(evt)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(evt)
                except Exception:
                    pass
        stale_async: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []
        for entry in async_subs:
            loop, aq = entry
            if loop.is_closed():
                stale_async.append(entry)
                continue
            try:
                loop.call_soon_threadsafe(_enqueue_async_drop_oldest, aq, evt)
            except RuntimeError:
                stale_async.append(entry)
        if stale_async:
            with self._lock:
                for entry in stale_async:
                    self._async_subscribers.discard(entry)
        return evt

    def emit_log(
        self,
        message: str,
        *,
        level: str = "info",
        email: str = "",
        task_id: str = "",
    ) -> dict[str, Any]:
        cleaned_msg = str(message or "")[:1000]
        evt = self.publish(
            "log",
            {
                "level": level,
                "email": str(email or ""),
                "task_id": str(task_id or ""),
                "message": cleaned_msg,
            },
        )
        if self._log_sink is not None:
            try:
                self._log_sink(
                    ts=evt["ts"],
                    epoch=evt["epoch"],
                    level=level,
                    email=str(email or ""),
                    task_id=str(task_id or ""),
                    message=cleaned_msg,
                )
            except Exception:
                pass
        return evt

    def recent_events(
        self,
        *,
        event_type: str = "",
        email: str = "",
        task_id: str = "",
        level: str = "",
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._history)
        em_low = str(email or "").strip().lower()
        tid = str(task_id or "").strip()
        lvl = str(level or "").strip().lower()
        out: list[dict[str, Any]] = []
        for evt in reversed(items):
            if event_type and evt["type"] != event_type:
                continue
            d = evt.get("data") or {}
            if em_low and str(d.get("email") or "").lower() != em_low:
                continue
            if tid and str(d.get("task_id") or "") != tid:
                continue
            if lvl and str(d.get("level") or "").lower() != lvl:
                continue
            out.append(evt)
            if len(out) >= limit:
                break
        out.reverse()
        return out

    def events_after(self, last_seq: int, *, limit: int = 500) -> list[dict[str, Any]]:
        """Return historical events with ``seq > last_seq`` in chronological order for SSE replay."""
        since = max(0, int(last_seq or 0))
        cap = max(1, min(2000, int(limit or 500)))
        with self._lock:
            matched = [evt for evt in self._history if int(evt.get("seq") or 0) > since]
        return matched[-cap:]

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers) + len(self._async_subscribers)

    def subscribe(self, *, maxsize: int = 400) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=maxsize)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def subscribe_async(
        self,
        *,
        maxsize: int = 400,
    ) -> tuple[asyncio.Queue[dict[str, Any]], Callable[[], None]]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        entry = (loop, q)
        with self._lock:
            self._async_subscribers.add(entry)

        def _unsubscribe() -> None:
            with self._lock:
                self._async_subscribers.discard(entry)

        return q, _unsubscribe

    @staticmethod
    def format_sse(evt: dict[str, Any]) -> str:
        return f"id: {evt['seq']}\nevent: {evt['type']}\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"
