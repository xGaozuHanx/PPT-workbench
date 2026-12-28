"""Background scheduled RT-to-AT auto-refresh keeper."""
from __future__ import annotations

import hashlib
import threading
import time
from datetime import datetime, timezone
from typing import Any

from workbench.storage import AccountsRepo, SettingsRepo, WorkbenchDB

from .event_bus import EventBus
from .engine import TaskEngine


def _iso_from_ts(ts: float) -> str:
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def _rt_fingerprint(rt_value: str) -> str:
    cleaned = str(rt_value or "").strip()
    if not cleaned:
        return ""
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:20]


class RtAutoRefreshKeeper:
    """Periodically scans accounts with stored RT whose AT is missing or expiring soon and submits ``rt_refresh``."""

    def __init__(
        self,
        db: WorkbenchDB,
        accounts: AccountsRepo,
        settings: SettingsRepo,
        engine: TaskEngine,
        bus: EventBus,
        *,
        poll_interval_seconds: float = 60.0,
        status_cache_ttl: float = 3.0,
        invalid_rt_cooldown_seconds: float = 24.0 * 3600.0,
        enable_delay_seconds: float = 15.0,
        startup_delay_seconds: float = 90.0,
    ) -> None:
        self.db = db
        self.accounts = accounts
        self.settings = settings
        self.engine = engine
        self.bus = bus
        self._poll_seconds = max(0.2, float(poll_interval_seconds or 60.0))
        self._status_cache_ttl = max(0.0, float(status_cache_ttl))
        self._invalid_rt_cooldown_seconds = max(60.0, float(invalid_rt_cooldown_seconds or 86400.0))
        self._enable_delay_seconds = max(0.1, float(enable_delay_seconds))
        self._startup_delay_seconds = max(0.1, float(startup_delay_seconds))
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_run_ts: float = 0.0
        self._next_run_ts: float = 0.0
        self._last_task_id: str = ""
        self._last_candidate_count: int = 0
        self._last_summary: str = ""
        # email.lower() -> (rt_fingerprint, cooldown_until_epoch, reason)
        self._invalid_rt_cooldowns: dict[str, tuple[str, float, str]] = {}
        self._status_cache: dict[str, Any] | None = None
        self._status_cache_ts: float = 0.0

        add_listener = getattr(engine, "add_rt_invalid_listener", None)
        if callable(add_listener):
            add_listener(self._on_rt_invalid)

    def _close_thread_db(self) -> None:
        closer = getattr(self.db, "close_current_thread", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass

    def _on_rt_invalid(self, email: str, rt_value: str, reason: str) -> None:
        self.mark_rt_invalid(email, rt_value, reason=reason)

    def mark_rt_invalid(
        self,
        email: str,
        rt_value: str = "",
        *,
        reason: str = "",
        cooldown_seconds: float | None = None,
    ) -> None:
        key = str(email or "").strip().lower()
        if not key:
            return
        ttl = self._invalid_rt_cooldown_seconds if cooldown_seconds is None else max(1.0, float(cooldown_seconds))
        fp = _rt_fingerprint(rt_value)
        expires_at = time.time() + ttl
        with self._lock:
            self._invalid_rt_cooldowns[key] = (fp, expires_at, str(reason or "invalid_grant")[:200])
            self._status_cache = None
            self._status_cache_ts = 0.0

    def clear_rt_invalid(self, email: str) -> None:
        key = str(email or "").strip().lower()
        if not key:
            return
        with self._lock:
            self._invalid_rt_cooldowns.pop(key, None)
            self._status_cache = None
            self._status_cache_ts = 0.0

    def invalidate_cache(self) -> None:
        with self._lock:
            self._status_cache = None
            self._status_cache_ts = 0.0

    def notify_config_changed(self) -> None:
        """Refresh schedule immediately when settings change (short delay when enabling at runtime)."""
        cfg = self._read_config()
        now = time.time()
        with self._lock:
            self._status_cache = None
            self._status_cache_ts = 0.0
            if not cfg["enabled"]:
                self._next_run_ts = 0.0
            elif self._next_run_ts <= 0:
                self._next_run_ts = now + self._enable_delay_seconds
        self._wake_event.set()

    def _is_rt_cooled_down(self, email: str, current_rt: str, now_ts: float) -> bool:
        key = str(email or "").strip().lower()
        if not key:
            return False
        cur_fp = _rt_fingerprint(current_rt)
        with self._lock:
            entry = self._invalid_rt_cooldowns.get(key)
            if entry is None:
                return False
            failed_fp, expires_at, _reason = entry
            if now_ts >= expires_at:
                self._invalid_rt_cooldowns.pop(key, None)
                return False
            if failed_fp and cur_fp and cur_fp != failed_fp:
                # RT was replaced/rotated; lift cooldown immediately
                self._invalid_rt_cooldowns.pop(key, None)
                return False
            return True

    def _active_cooldown_count(self, now_ts: float | None = None) -> int:
        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            expired = [k for k, (_fp, exp, _r) in self._invalid_rt_cooldowns.items() if now >= exp]
            for k in expired:
                self._invalid_rt_cooldowns.pop(k, None)
            return len(self._invalid_rt_cooldowns)

    def _read_config(self) -> dict[str, Any]:
        all_s = self.settings.get_all()
        enabled = bool(all_s.get("rt_keeper_enabled", False))
        try:
            interval_hours = max(1.0, min(72.0, float(all_s.get("rt_keeper_interval_hours") or 6.0)))
        except (TypeError, ValueError):
            interval_hours = 6.0
        try:
            lead_hours = max(1.0, min(168.0, float(all_s.get("rt_keeper_lead_hours") or 24.0)))
        except (TypeError, ValueError):
            lead_hours = 24.0
        try:
            concurrency = max(1, min(4, int(all_s.get("rt_keeper_concurrency") or 2)))
        except (TypeError, ValueError):
            concurrency = 2
        use_proxy_pool = bool(all_s.get("auto_use_proxy_pool", False))
        return {
            "enabled": enabled,
            "interval_hours": interval_hours,
            "lead_hours": lead_hours,
            "concurrency": concurrency,
            "use_proxy_pool": use_proxy_pool,
        }

    def find_due_emails(
        self,
        *,
        lead_hours: float | None = None,
        include_cooled_down: bool = False,
    ) -> tuple[list[str], int]:
        """Return ``(due_emails, total_rt_accounts)`` for accounts needing RT-to-AT refresh."""
        cfg = self._read_config()
        eff_lead = cfg["lead_hours"] if lead_hours is None else max(0.0, float(lead_hours))
        now_ts = time.time()
        cutoff = int(now_ts + eff_lead * 3600.0)
        with self.db.read() as conn:
            total_rt = int(
                conn.execute("SELECT COUNT(*) FROM accounts WHERE COALESCE(openai_rt, '') LIKE 'rt_%'").fetchone()[0] or 0
            )
            rows = conn.execute(
                """
                SELECT a.email, a.openai_rt
                FROM accounts a
                LEFT JOIN account_sessions s ON a.email = s.email
                WHERE COALESCE(a.openai_rt, '') LIKE 'rt_%'
                  AND (
                        COALESCE(s.access_token, '') = ''
                     OR (COALESCE(s.token_exp, 0) > 0 AND s.token_exp <= ?)
                  )
                ORDER BY COALESCE(s.token_exp, 0) ASC, a.email ASC
                """,
                (cutoff,),
            ).fetchall()
        due: list[str] = []
        for r in rows:
            em = str(r["email"])
            cur_rt = str(r["openai_rt"] or "")
            if not include_cooled_down and self._is_rt_cooled_down(em, cur_rt, now_ts):
                continue
            due.append(em)
        return due, total_rt

    def run_once(self, *, force: bool = False) -> dict[str, Any]:
        """Execute one scan cycle; submits an ``rt_refresh`` task if due accounts exist."""
        cfg = self._read_config()
        now = time.time()
        if not force and not cfg["enabled"]:
            return {
                "ok": True,
                "triggered": False,
                "task_id": "",
                "candidate_count": 0,
                "message": "后台 RT 自动续期未开启",
            }

        with self._lock:
            if getattr(self, "_submitting", False):
                return {
                    "ok": True,
                    "triggered": False,
                    "task_id": str(self._last_task_id or ""),
                    "candidate_count": 0,
                    "message": "已有 RT 巡检提交进行中，跳过重复触发",
                }
            active_rt = [tid for tid in self.engine.active_task_ids() if tid.startswith("rt_refresh-")]
            if active_rt:
                return {
                    "ok": True,
                    "triggered": False,
                    "task_id": active_rt[0],
                    "candidate_count": 0,
                    "message": f"已有 RT 刷新任务运行中（{active_rt[0]}），跳过本轮巡检",
                }
            self._submitting = True

        try:
            due_emails, total_rt = self.find_due_emails(lead_hours=cfg["lead_hours"])
            cooldown_count = self._active_cooldown_count(now)

            with self._lock:
                active_rt = [tid for tid in self.engine.active_task_ids() if tid.startswith("rt_refresh-")]
                if active_rt:
                    return {
                        "ok": True,
                        "triggered": False,
                        "task_id": active_rt[0],
                        "candidate_count": 0,
                        "message": f"已有 RT 刷新任务运行中（{active_rt[0]}），跳过本轮巡检",
                    }
                self._last_run_ts = now
                self._next_run_ts = now + cfg["interval_hours"] * 3600.0
                self._last_candidate_count = len(due_emails)
                self._status_cache = None
                self._status_cache_ts = 0.0

                if not due_emails:
                    cooldown_note = f"（已跳过 {cooldown_count} 个冷却中的失效 RT）" if cooldown_count else ""
                    msg = (
                        f"巡检完成：共 {total_rt} 个有 RT 账号，暂无缺失或 {cfg['lead_hours']:g}h 内将过期的 AT{cooldown_note}"
                        if total_rt > 0
                        else "巡检完成：当前暂无已保存 RT 的账号"
                    )
                    self._last_summary = msg
                    return {
                        "ok": True,
                        "triggered": False,
                        "task_id": "",
                        "candidate_count": 0,
                        "message": msg,
                    }

            task = self.engine.submit_task(
                "rt_refresh",
                due_emails,
                config={
                    "concurrency": cfg["concurrency"],
                    "only_if_expired": False,
                    "use_proxy_pool": cfg["use_proxy_pool"],
                    "source": "rt_keeper",
                },
            )
            tid = str(task.get("task_id") or "")
            msg = f"已自动提交 RT 续期任务 {tid}（待刷新 {len(due_emails)}/{total_rt} 个账号）"
            with self._lock:
                self._last_task_id = tid
                self._last_summary = msg
                self._status_cache = None
                self._status_cache_ts = 0.0
            self.bus.emit_log(f"[RT定时续期] {msg}")
            return {
                "ok": True,
                "triggered": True,
                "task_id": tid,
                "candidate_count": len(due_emails),
                "message": msg,
            }
        finally:
            with self._lock:
                self._submitting = False

    def get_status(self, *, force_refresh: bool = False) -> dict[str, Any]:
        now_mono = time.monotonic()
        if not force_refresh and self._status_cache_ttl > 0:
            with self._lock:
                if self._status_cache is not None and (now_mono - self._status_cache_ts) < self._status_cache_ttl:
                    return dict(self._status_cache)

        cfg = self._read_config()
        due_emails, total_rt = self.find_due_emails(lead_hours=cfg["lead_hours"])
        cooldown_count = self._active_cooldown_count()
        with self._lock:
            next_ts = self._next_run_ts if cfg["enabled"] else 0.0
            status = {
                "enabled": cfg["enabled"],
                "running": bool(self._thread is not None and self._thread.is_alive()),
                "interval_hours": cfg["interval_hours"],
                "lead_hours": cfg["lead_hours"],
                "concurrency": cfg["concurrency"],
                "total_rt_accounts": total_rt,
                "due_count": len(due_emails),
                "cooldown_count": cooldown_count,
                "last_run_at": _iso_from_ts(self._last_run_ts),
                "next_run_at": _iso_from_ts(next_ts),
                "last_task_id": self._last_task_id,
                "last_candidate_count": self._last_candidate_count,
                "last_summary": self._last_summary,
            }
            self._status_cache = dict(status)
            self._status_cache_ts = time.monotonic()
            return status

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            cfg = self._read_config()
            if cfg["enabled"] and self._next_run_ts <= 0:
                # Delay first background check slightly after boot so startup stays snappy
                self._next_run_ts = time.time() + self._startup_delay_seconds
            self._status_cache = None
            self._status_cache_ts = 0.0
            t = threading.Thread(target=self._loop, name="rt-auto-refresh-keeper", daemon=True)
            self._thread = t
            t.start()

    def _loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                wait_sec = self._poll_seconds
                with self._lock:
                    if self._next_run_ts > 0:
                        until_next = self._next_run_ts - time.time()
                        wait_sec = min(self._poll_seconds, max(0.1, until_next))
                self._wake_event.wait(timeout=wait_sec)
                self._wake_event.clear()
                if self._stop_event.is_set():
                    break
                try:
                    cfg = self._read_config()
                    if not cfg["enabled"]:
                        with self._lock:
                            if self._next_run_ts != 0.0:
                                self._next_run_ts = 0.0
                                self._status_cache = None
                                self._status_cache_ts = 0.0
                        continue
                    now = time.time()
                    with self._lock:
                        if self._next_run_ts <= 0:
                            # Enabled while already running: schedule a short-delay first scan instead of full interval_hours
                            self._next_run_ts = now + self._enable_delay_seconds
                            self._status_cache = None
                            self._status_cache_ts = 0.0
                        due_now = now >= self._next_run_ts
                    if due_now:
                        self.run_once(force=False)
                except Exception as exc:
                    self.bus.emit_log(f"[RT定时续期] 后台巡检异常: {exc}", level="warn")
        finally:
            self._close_thread_db()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        self.invalidate_cache()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
