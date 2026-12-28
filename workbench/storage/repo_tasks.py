"""Task batch and item persistence repository."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from .db import WorkbenchDB, now_iso


def _loads(raw: Any, default: Any) -> Any:
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, type(default)) else default
    except Exception:
        return default


_SENSITIVE_OR_BULKY_RESULT_KEYS: frozenset[str] = frozenset(
    {
        "storage_state_json",
        "session_json",
        "access_token",
        "accesstoken",
        "oauth_access_token",
        "refresh_token",
        "openai_rt",
        "rotated_rt",
        "openai_totp_secret",
        "totp_secret",
        "openai_password",
        "id_token",
        "refreshed_session",
        "cookies",
    }
)

_SAFE_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "allow_cookie_refresh",
        "pool_key",
        "use_proxy_pool",
        "auto_relogin",
        "auto_register_mfa",
        "enable_mfa",
        "has_totp_secret",
        "force_rotate",
        "relogin_after",
    }
)

_SENSITIVE_CONFIG_KEY_PARTS: tuple[str, ...] = (
    "password",
    "passwd",
    "totp",
    "secret",
    "token",
    "api_key",
    "apikey",
    "openai_rt",
    "refresh_token",
    "access_token",
    "id_token",
    "private_key",
    "authorization",
    "storage_state",
    "cookies",
    "cvv",
    "cvc",
    "card_number",
)

_URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+):([^/\s@]+)@")
_QUERY_SECRET_RE = re.compile(r"([?&](?:api_key|apikey|token|password|secret)=)[^&\s]+", re.IGNORECASE)


def _redact_url_or_secret_text(text: str) -> str:
    redacted = _URL_CREDS_RE.sub(r"\1***:***@", text)
    redacted = _QUERY_SECRET_RE.sub(r"\1***", redacted)
    return redacted


def _is_sensitive_config_key(key_lower: str) -> bool:
    if key_lower in _SAFE_CONFIG_KEYS:
        return False
    if key_lower.endswith(("_enabled", "_count", "_timeout", "_retries", "_mode", "_interval", "_hours", "_seconds")):
        return False
    return any(part in key_lower for part in _SENSITIVE_CONFIG_KEY_PARTS)


def sanitize_task_config(value: Any, *, _depth: int = 0) -> Any:
    """Return a non-mutating redacted copy of task config safe for persisting in tasks.config_json."""
    if _depth > 8:
        return "[truncated]"
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            key_low = key_str.strip().lower()
            if isinstance(v, (bool, int, float)) or v is None:
                cleaned[key_str] = v
            elif _is_sensitive_config_key(key_low):
                cleaned[key_str] = "***REDACTED***" if v else ""
            else:
                cleaned[key_str] = sanitize_task_config(v, _depth=_depth + 1)
        return cleaned
    if isinstance(value, list):
        return [sanitize_task_config(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return [sanitize_task_config(item, _depth=_depth + 1) for item in value]
    if isinstance(value, str):
        return _redact_url_or_secret_text(value)
    return value


def sanitize_task_result(value: Any, *, max_str_len: int = 2048, _depth: int = 0) -> Any:
    """Strip sensitive tokens/cookies and oversized blobs before persisting task_items.result_json."""
    if _depth > 6:
        return "[truncated]"
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.lower() in _SENSITIVE_OR_BULKY_RESULT_KEYS:
                continue
            cleaned[key_str] = sanitize_task_result(v, max_str_len=max_str_len, _depth=_depth + 1)
        return cleaned
    if isinstance(value, list):
        return [sanitize_task_result(item, max_str_len=max_str_len, _depth=_depth + 1) for item in value[:200]]
    if isinstance(value, str) and len(value) > max_str_len:
        return value[:max_str_len] + f"...({len(value)} chars)"
    return value


class TasksRepo:
    def __init__(self, db: WorkbenchDB) -> None:
        self.db = db

    def create_task(
        self,
        kind: str,
        emails: list[str],
        *,
        config: dict[str, Any] | None = None,
        task_id: str = "",
    ) -> str:
        tid = task_id or f"{kind}-{uuid.uuid4().hex[:10]}"
        ts = now_iso()
        unique_emails: list[str] = []
        seen: set[str] = set()
        for em in emails:
            cleaned = str(em or "").strip()
            if cleaned and cleaned.lower() not in seen:
                seen.add(cleaned.lower())
                unique_emails.append(cleaned)
        # Never mutate caller's config dict; redact only the serialized DB copy.
        safe_config = sanitize_task_config(config or {})
        with self.db.write_tx() as conn:
            conn.execute(
                """
                INSERT INTO tasks (task_id, kind, status, total, succeeded, failed, cancelled, config_json, summary, created_at, updated_at, finished_at)
                VALUES (?, ?, 'queued', ?, 0, 0, 0, ?, '', ?, ?, '')
                """,
                (tid, str(kind), len(unique_emails), json.dumps(safe_config, ensure_ascii=False), ts, ts),
            )
            if unique_emails:
                conn.executemany(
                    """
                    INSERT INTO task_items (task_id, email, status, stage, message, result_json, elapsed_ms, updated_at)
                    VALUES (?, ?, 'pending', '', '', '{}', 0, ?)
                    """,
                    [(tid, em, ts) for em in unique_emails],
                )
        return tid

    def update_task_status(
        self,
        task_id: str,
        *,
        status: str | None = None,
        summary: str | None = None,
        finished: bool = False,
    ) -> None:
        ts = now_iso()
        with self.db.write_tx() as conn:
            counts = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END) AS succeeded,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                    SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled
                FROM task_items WHERE task_id = ?
                """,
                (task_id,),
            ).fetchone()
            total = int(counts["total"] or 0) if counts else 0
            succeeded = int(counts["succeeded"] or 0) if counts else 0
            failed = int(counts["failed"] or 0) if counts else 0
            cancelled = int(counts["cancelled"] or 0) if counts else 0
            sets = ["total = ?", "succeeded = ?", "failed = ?", "cancelled = ?", "updated_at = ?"]
            params: list[Any] = [total, succeeded, failed, cancelled, ts]
            if status is not None:
                sets.append("status = ?")
                params.append(status)
            if summary is not None:
                sets.append("summary = ?")
                params.append(summary)
            if finished:
                sets.append("finished_at = ?")
                params.append(ts)
            params.append(task_id)
            conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE task_id = ?", params)

    def update_task_item(
        self,
        task_id: str,
        email: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        message: str | None = None,
        result: dict[str, Any] | None = None,
        elapsed_ms: int | None = None,
    ) -> None:
        ts = now_iso()
        sets = ["updated_at = ?"]
        params: list[Any] = [ts]
        if status is not None:
            sets.append("status = ?")
            params.append(status)
        if stage is not None:
            sets.append("stage = ?")
            params.append(stage)
        if message is not None:
            sets.append("message = ?")
            params.append(str(message)[:400])
        if result is not None:
            safe_result = sanitize_task_result(result)
            sets.append("result_json = ?")
            params.append(json.dumps(safe_result, ensure_ascii=False, separators=(",", ":")))
        if elapsed_ms is not None:
            sets.append("elapsed_ms = ?")
            params.append(int(elapsed_ms))
        params.extend([task_id, str(email or "").strip()])
        with self.db.write_tx() as conn:
            conn.execute(
                f"UPDATE task_items SET {', '.join(sets)} WHERE task_id = ? AND email = ?",
                params,
            )

    def list_tasks(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?",
                (max(1, min(500, int(limit or 50))),),
            ).fetchall()
        return [
            {
                "task_id": str(r["task_id"]),
                "kind": str(r["kind"]),
                "status": str(r["status"]),
                "total": int(r["total"]),
                "succeeded": int(r["succeeded"]),
                "failed": int(r["failed"]),
                "cancelled": int(r["cancelled"]),
                "config": _loads(r["config_json"], {}),
                "summary": str(r["summary"]),
                "created_at": str(r["created_at"]),
                "updated_at": str(r["updated_at"]),
                "finished_at": str(r["finished_at"]),
            }
            for r in rows
        ]

    def get_task_detail(self, task_id: str) -> dict[str, Any] | None:
        with self.db.read() as conn:
            t = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if not t:
                return None
            items = conn.execute(
                "SELECT * FROM task_items WHERE task_id = ? ORDER BY id ASC",
                (task_id,),
            ).fetchall()
        return {
            "task_id": str(t["task_id"]),
            "kind": str(t["kind"]),
            "status": str(t["status"]),
            "total": int(t["total"]),
            "succeeded": int(t["succeeded"]),
            "failed": int(t["failed"]),
            "cancelled": int(t["cancelled"]),
            "config": _loads(t["config_json"], {}),
            "summary": str(t["summary"]),
            "created_at": str(t["created_at"]),
            "updated_at": str(t["updated_at"]),
            "finished_at": str(t["finished_at"]),
            "items": [
                {
                    "email": str(it["email"]),
                    "status": str(it["status"]),
                    "stage": str(it["stage"]),
                    "message": str(it["message"]),
                    "result": _loads(it["result_json"], {}),
                    "elapsed_ms": int(it["elapsed_ms"]),
                    "updated_at": str(it["updated_at"]),
                }
                for it in items
            ],
        }

    def mark_interrupted_on_startup(self) -> int:
        ts = now_iso()
        with self.db.write_tx() as conn:
            cur = conn.execute(
                """
                UPDATE tasks
                SET status = 'cancelled', summary = CASE WHEN summary = '' THEN '服务重启中断' ELSE summary END,
                    updated_at = ?, finished_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (ts, ts),
            )
            conn.execute(
                """
                UPDATE task_items
                SET status = 'cancelled', message = CASE WHEN message = '' THEN '服务重启中断' ELSE message END,
                    updated_at = ?
                WHERE status IN ('pending', 'running')
                """,
                (ts,),
            )
            return int(cur.rowcount or 0)
