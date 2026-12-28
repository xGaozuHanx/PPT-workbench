"""Persistent SQLite WAL log repository with async batched writer and diagnostic report builder."""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import threading
import time
from typing import Any

from .db import WorkbenchDB
from .repo_tasks import TasksRepo

_SENSITIVE_KEY_PARTS = ("password", "secret", "token", "api_key", "apikey", "cookie", "auth")
_DEFAULT_BATCH_SIZE = 64
_DEFAULT_FLUSH_INTERVAL = 0.2


def _redact_config(obj: Any) -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if isinstance(v, bool):
                out[k] = v
            elif any(part in kl for part in _SENSITIVE_KEY_PARTS):
                out[k] = "***REDACTED***" if v else ""
            else:
                out[k] = _redact_config(v)
        return out
    if isinstance(obj, list):
        return [_redact_config(x) for x in obj]
    return obj


class LogsRepo:
    """Stores task and system logs in SQLite WAL via a single background batched writer thread."""

    def __init__(
        self,
        db: WorkbenchDB,
        *,
        max_rows: int = 20000,
        batch_size: int = _DEFAULT_BATCH_SIZE,
        flush_interval: float = _DEFAULT_FLUSH_INTERVAL,
    ) -> None:
        self.db = db
        self._max_rows = max(500, int(max_rows))
        self._batch_size = max(1, int(batch_size))
        self._flush_interval = max(0.01, float(flush_interval))
        self._writes_since_prune = 0

        self._cond = threading.Condition(threading.Lock())
        self._queue: deque[tuple[str, float, str, str, str, str]] = deque(maxlen=10000)
        self._seq = 0
        self._enqueued_gen = 0
        self._flushed_gen = 0
        self._flush_requested = False
        self._closed = False
        self._worker: threading.Thread | None = None
        self._last_flush_error: Exception | None = None

        self.db.register_flush_hook(self.flush)

    def _ensure_worker_locked(self) -> None:
        if self._closed:
            return
        if self._worker is not None and self._worker.is_alive():
            return
        t = threading.Thread(
            target=self._writer_loop,
            name="sqlite-logs-writer",
            daemon=True,
        )
        self._worker = t
        t.start()

    def _write_batch_to_db(self, batch: list[tuple[str, float, str, str, str, str]]) -> None:
        if not batch:
            return
        with self.db.write_tx() as conn:
            conn.executemany(
                """
                INSERT INTO event_logs (ts, epoch, level, task_id, email, message)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                batch,
            )
            self._writes_since_prune += len(batch)
            if self._writes_since_prune >= 200:
                self._writes_since_prune = 0
                conn.execute(
                    """
                    DELETE FROM event_logs
                    WHERE id <= (
                        SELECT COALESCE(MAX(id), 0) - ? FROM event_logs
                    )
                    """,
                    (self._max_rows,),
                )

    def _writer_loop(self) -> None:
        try:
            while True:
                batch: list[tuple[str, float, str, str, str, str]] = []
                batch_end_gen = 0
                with self._cond:
                    if not self._queue:
                        if self._closed:
                            self._flushed_gen = self._enqueued_gen
                            self._cond.notify_all()
                            return
                        self._cond.wait(timeout=self._flush_interval)
                        if not self._queue:
                            if self._flush_requested:
                                self._flush_requested = False
                                self._flushed_gen = self._enqueued_gen
                                self._cond.notify_all()
                            if self._closed:
                                return
                            continue

                    # Wait briefly to coalesce bursts up to batch_size unless flush/close was requested.
                    if (
                        len(self._queue) < self._batch_size
                        and not self._flush_requested
                        and not self._closed
                    ):
                        deadline = time.monotonic() + self._flush_interval
                        while (
                            len(self._queue) < self._batch_size
                            and not self._flush_requested
                            and not self._closed
                        ):
                            remain = deadline - time.monotonic()
                            if remain <= 0:
                                break
                            self._cond.wait(timeout=remain)

                    take = min(len(self._queue), self._batch_size)
                    for _ in range(take):
                        batch.append(self._queue.popleft())
                    remaining = len(self._queue)
                    batch_end_gen = self._enqueued_gen - remaining

                if batch:
                    try:
                        self._write_batch_to_db(batch)
                        self._last_flush_error = None
                    except Exception as exc:
                        self._last_flush_error = exc
                    finally:
                        with self._cond:
                            if batch_end_gen > self._flushed_gen:
                                self._flushed_gen = batch_end_gen
                            if not self._queue:
                                self._flush_requested = False
                            self._cond.notify_all()
        finally:
            self.db.close_current_thread()

    def append_log(
        self,
        *,
        ts: str,
        epoch: float,
        level: str = "info",
        task_id: str = "",
        email: str = "",
        message: str = "",
    ) -> int:
        row = (
            str(ts or time.strftime("%H:%M:%S")),
            float(epoch or time.time()),
            str(level or "info").lower(),
            str(task_id or "").strip(),
            str(email or "").strip(),
            str(message or "")[:1000],
        )
        with self._cond:
            if self._closed:
                # Fallback synchronous write if called after explicit close()
                self._seq += 1
                seq_id = self._seq
                sync_fallback = True
            else:
                sync_fallback = False
                self._seq += 1
                seq_id = self._seq
                self._queue.append(row)
                self._enqueued_gen += 1
                self._ensure_worker_locked()
                if len(self._queue) >= self._batch_size:
                    self._cond.notify_all()
        if sync_fallback:
            self._write_batch_to_db([row])
        return seq_id

    def flush(self, timeout: float = 5.0) -> None:
        """Wait until all queued log entries up to this point are committed to SQLite."""
        deadline = time.monotonic() + max(0.05, float(timeout))
        with self._cond:
            target_gen = self._enqueued_gen
            if target_gen <= self._flushed_gen and not self._queue:
                return
            if self._closed and (self._worker is None or not self._worker.is_alive()):
                # Drain any leftovers synchronously if worker is already gone
                leftover = list(self._queue)
                self._queue.clear()
                self._flushed_gen = self._enqueued_gen
                self._cond.notify_all()
                drain_sync = leftover
            else:
                drain_sync = None
                self._ensure_worker_locked()
                self._flush_requested = True
                self._cond.notify_all()
                while self._flushed_gen < target_gen:
                    remain = deadline - time.monotonic()
                    if remain <= 0:
                        break
                    self._cond.wait(timeout=min(0.1, remain))
        if drain_sync:
            self._write_batch_to_db(drain_sync)

    def close(self) -> None:
        """Flush all pending logs and stop the background writer thread."""
        self.db.unregister_flush_hook(self.flush)
        self.flush(timeout=5.0)
        worker: threading.Thread | None = None
        with self._cond:
            self._closed = True
            self._flush_requested = True
            self._cond.notify_all()
            worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=5.0)

    def query_logs(
        self,
        *,
        task_id: str = "",
        email: str = "",
        level: str = "",
        search: str = "",
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        self.flush(timeout=0.25)
        where: list[str] = []
        params: list[Any] = []
        if str(task_id or "").strip():
            where.append("task_id = ?")
            params.append(str(task_id).strip())
        if str(email or "").strip():
            where.append("email = ?")
            params.append(str(email).strip())
        if str(level or "").strip():
            where.append("level = ?")
            params.append(str(level).strip().lower())
        q = str(search or "").strip()
        if q:
            where.append("(email LIKE ? OR task_id LIKE ? OR message LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like, like])

        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        cap = max(1, min(10000, int(limit or 500)))
        with self.db.read() as conn:
            rows = conn.execute(
                f"""
                SELECT id, ts, epoch, level, task_id, email, message
                FROM event_logs
                {where_sql}
                ORDER BY id DESC
                LIMIT ?
                """,
                [*params, cap],
            ).fetchall()

        events = [
            {
                "seq": int(r["id"]),
                "type": "log",
                "ts": str(r["ts"]),
                "epoch": float(r["epoch"]),
                "data": {
                    "level": str(r["level"]),
                    "task_id": str(r["task_id"]),
                    "email": str(r["email"]),
                    "message": str(r["message"]),
                },
            }
            for r in reversed(rows)
        ]
        return events

    # Alias for callers expecting list_logs()
    list_logs = query_logs

    def clear_logs(self, *, task_id: str = "") -> int:
        self.flush()
        tid = str(task_id or "").strip()
        with self.db.write_tx() as conn:
            if tid:
                cur = conn.execute("DELETE FROM event_logs WHERE task_id = ?", (tid,))
            else:
                cur = conn.execute("DELETE FROM event_logs")
            return int(cur.rowcount or 0)

    def build_diagnostic_export(
        self,
        *,
        tasks_repo: TasksRepo,
        task_id: str = "",
        email: str = "",
        level: str = "",
        search: str = "",
        limit: int = 5000,
    ) -> dict[str, Any]:
        self.flush()
        now_str = datetime.now().astimezone().isoformat(timespec="seconds")
        tid = str(task_id or "").strip()
        em = str(email or "").strip()
        lvl = str(level or "").strip().lower()
        q = str(search or "").strip()

        lines: list[str] = [
            "============================================================",
            "OpenAI Workbench v2 排查诊断日志报告 (SQLite WAL 持久化导出)",
            f"导出时间: {now_str}",
            f"过滤条件: task_id={tid or 'ALL'} | email={em or 'ALL'} | level={lvl or 'ALL'} | search={q or 'NONE'}",
            "============================================================",
            "",
        ]

        if tid:
            detail = tasks_repo.get_task_detail(tid)
            if detail:
                lines.append(f"[任务概览] {detail['task_id']} ({detail['kind']}) 状态={detail['status']}")
                lines.append(
                    f"统计: 总计={detail['total']} 成功={detail['succeeded']} 失败={detail['failed']} 取消={detail['cancelled']}"
                )
                lines.append(f"时间: 创建={detail['created_at']} 结束={detail['finished_at'] or '运行中'}")
                lines.append(
                    f"参数(已脱敏): {json.dumps(_redact_config(detail.get('config') or {}), ensure_ascii=False)}"
                )
                bad_items = [it for it in detail.get("items", []) if it.get("status") in ("failed", "cancelled")]
                if bad_items:
                    lines.append("")
                    lines.append(f"[失败/取消明细 ({len(bad_items)} 条)]")
                    for it in bad_items:
                        lines.append(
                            f"  - {it['email']} | status={it['status']} | stage={it['stage']} | "
                            f"elapsed={it['elapsed_ms']}ms | {it['message']}"
                        )
                lines.append("")
        else:
            recent_tasks = tasks_repo.list_tasks(limit=20)
            failed_tasks = [t for t in recent_tasks if int(t.get("failed") or 0) > 0 or int(t.get("cancelled") or 0) > 0]
            if failed_tasks:
                lines.append(f"[近期存在失败/取消的任务摘要 ({len(failed_tasks)} 批)]")
                for t in failed_tasks[:10]:
                    lines.append(
                        f"  - {t['task_id']} ({t['kind']}) status={t['status']} "
                        f"ok={t['succeeded']}/{t['total']} failed={t['failed']} cancelled={t['cancelled']} "
                        f"created={t['created_at']}"
                    )
                lines.append("")

        logs = self.query_logs(task_id=tid, email=em, level=lvl, search=q, limit=limit)
        lines.append(f"[持久化时间线日志 ({len(logs)} 条)]")
        for evt in logs:
            d = evt.get("data") or {}
            t_col = f"[{d['task_id']}] " if d.get("task_id") else ""
            e_col = f"[{d['email']}] " if d.get("email") else ""
            lv_col = str(d.get("level") or "info").upper()
            lines.append(f"[{evt['ts']}] [{lv_col}] {t_col}{e_col}{d.get('message') or ''}")

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        suffix = tid or (lvl if lvl else stamp)
        safe_suffix = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in suffix)
        filename = f"workbench_diagnostic_{safe_suffix}.txt"
        content = "\n".join(lines) + "\n"
        return {
            "filename": filename,
            "content_type": "text/plain; charset=utf-8",
            "count": len(logs),
            "content": content,
        }
