"""Unified multi-pool TaskEngine replacing global self.running lock and dual runners."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
import json
import os
import queue
import random
import re
import sys
import threading
import time
from typing import Any, Callable, Iterator, TypeVar
from urllib.parse import urlparse

from adapters.account_io import apply_access_token_account_info  # noqa: F401
from core.app_models import MailAccount
from core.task_control import TaskCancelledError, check_task_cancelled
from adapters.token_checker import check_v4_campaigns, token_is_expired  # noqa: F401
from workbench.browser import (  # noqa: F401
    launch_cookie_login,
    launch_interactive_web_login,
    run_browser_device_code_authorization,
    run_browser_password_update,
    run_browser_registration,
    run_browser_rt_authorization,
)
from workbench.infra import (  # noqa: F401
    ProxyService,
    build_hero_sms_provider_from_settings,
)
from workbench.protocol import (  # noqa: F401
    DeviceAuthNeedsBrowserError,
    RtAuthNeedsBrowserError,
    authorize_device_code_via_protocol,
    authorize_rt_via_protocol,
    check_iq_for_account,
    check_liveness_for_account,
    check_promo_for_account,
    check_quota_for_account,
    enable_codex_device_code_setting,
    enable_totp_mfa_via_protocol,
    login_account_via_protocol,
    logout_devices_via_protocol,
    normalize_device_user_code,
    probe_codex_deep_iq_for_account,
    refresh_access_token_via_rt,
    run_protocol_rebind,
    set_password_via_protocol,
    activate_team_workspace_for_member,
    verify_phone_via_protocol,
)
from workbench.storage import AccountsRepo, SettingsRepo, TasksRepo, WorkbenchDB
from workbench.storage.db import now_iso

from .catalog import (  # noqa: F401
    PIPELINE_ALLOWED_STEPS,
    PIPELINE_DEFAULT_PRESETS,
    PIPELINE_NODE_CATALOG,
    TASK_KINDS,
    _NON_RETRYABLE_AUTH_KEYWORDS,
    _RETRYABLE_PROXY_KEYWORDS,
    is_account_deactivated_error,
    is_mfa_credential_error as _is_mfa_credential_error,
    is_retryable_proxy_error,
)
from .handlers import (
    HANDLER_REGISTRY,
    ExecutionContext,  # noqa: F401
    _PoolLease,
    build_execution_context,
    launch_cookie_browser_session,
)

T = TypeVar("T")


class TaskEngine:
    """Resource-pooled concurrent job runner with per-account locks and mailbox rate limits."""

    _proxy_retry_base_delay: float = 0.5
    _proxy_retry_max_delay: float = 8.0

    def __init__(
        self,
        db: WorkbenchDB,
        event_bus: Any,
        proxy_service: ProxyService,
        *,
        protocol_limit: int = 8,
        browser_limit: int = 0,
        mailbox_limit: int = 3,
    ) -> None:
        self.db = db
        self.accounts = AccountsRepo(db)
        self.tasks = TasksRepo(db)
        self.settings = SettingsRepo(db)
        self.bus = event_bus
        self.proxies = proxy_service

        # 浏览器并发上限支持环境变量放宽：WORKBENCH_BROWSER_LIMIT / WORKBENCH_BROWSER_MAX_CONCURRENCY
        resolved_browser_limit = int(browser_limit or 0) or self._env_int("WORKBENCH_BROWSER_LIMIT", 6)
        self.browser_limit = max(1, resolved_browser_limit)
        self.browser_max_concurrency = max(1, self._env_int("WORKBENCH_BROWSER_MAX_CONCURRENCY", self.browser_limit))

        self.protocol_limit = max(1, int(protocol_limit))
        self._protocol_sem = threading.Semaphore(self.protocol_limit)
        self._browser_sem = threading.Semaphore(self.browser_limit)
        self._mailbox_limit = max(1, int(mailbox_limit))

        self._guard = threading.Lock()
        self._protocol_in_use = 0
        self._browser_in_use = 0
        self._account_locks: dict[str, threading.Lock] = {}
        self._mailbox_sems: dict[str, threading.Semaphore] = {}
        self._stop_events: dict[str, threading.Event] = {}
        self._active_threads: dict[str, threading.Thread] = {}
        self._code_queues: dict[str, queue.Queue[str]] = {}
        self._pending_codes: dict[str, dict[str, Any]] = {}
        self._custom_handlers: dict[str, Callable[..., dict[str, Any]]] = {}
        self._rt_invalid_listeners: list[Callable[[str, str, str], None]] = []

    @staticmethod
    def _env_int(name: str, default: int) -> int:
        try:
            value = int(str(os.environ.get(name) or "").strip())
        except (TypeError, ValueError):
            return int(default)
        return value if value > 0 else int(default)

    def _adjust_pool_in_use(self, pool: str, delta: int) -> None:
        with self._guard:
            if pool == "browser":
                self._browser_in_use = max(0, self._browser_in_use + int(delta))
            else:
                self._protocol_in_use = max(0, self._protocol_in_use + int(delta))

    def get_runtime_metrics(self) -> dict[str, Any]:
        with self._guard:
            return {
                "protocol_in_use": self._protocol_in_use,
                "protocol_limit": self.protocol_limit,
                "browser_in_use": self._browser_in_use,
                "browser_limit": self.browser_limit,
                "active_tasks": len(self._stop_events),
                "pending_codes": len(self._pending_codes),
            }

    def register_handler(self, kind: str, fn: Callable[..., dict[str, Any]]) -> None:
        """Allow tests or extensions to override a task kind handler."""
        self._custom_handlers[kind] = fn

    def add_rt_invalid_listener(self, fn: Callable[[str, str, str], None]) -> None:
        with self._guard:
            if fn not in self._rt_invalid_listeners:
                self._rt_invalid_listeners.append(fn)

    def _notify_rt_invalid(self, email: str, rt_value: str, reason: str) -> None:
        with self._guard:
            listeners = list(self._rt_invalid_listeners)
        for fn in listeners:
            try:
                fn(email, rt_value, reason)
            except Exception:
                pass

    @staticmethod
    def _acquire_cancellable(lock_or_sem: Any, stop_event: threading.Event, step: float = 0.2) -> None:
        """Acquire a lock/semaphore while polling stop_event so cancellation never stalls."""
        wait_step = max(0.01, float(step or 0.2))
        while True:
            if stop_event.is_set():
                raise TaskCancelledError("任务已手动停止")
            if lock_or_sem.acquire(timeout=wait_step):
                if stop_event.is_set():
                    lock_or_sem.release()
                    raise TaskCancelledError("任务已手动停止")
                return

    @contextmanager
    def _cancellable_lock(
        self, lock_or_sem: Any, stop_event: threading.Event, step: float = 0.2
    ) -> Iterator[None]:
        self._acquire_cancellable(lock_or_sem, stop_event, step=step)
        try:
            yield
        finally:
            lock_or_sem.release()

    def _close_thread_db(self) -> None:
        closer = getattr(self.db, "close_current_thread", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass

    def _get_task_summary(self, task_id: str) -> dict[str, Any] | None:
        """Fetch lightweight task header summary without scanning N task_items."""
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if not row:
            return None
        cfg_obj: dict[str, Any] = {}
        raw_cfg = str(row["config_json"] or "").strip()
        if raw_cfg:
            try:
                parsed = json.loads(raw_cfg)
                cfg_obj = parsed if isinstance(parsed, dict) else {}
            except Exception:
                pass
        s, f, c = int(row["succeeded"] or 0), int(row["failed"] or 0), int(row["cancelled"] or 0)
        return {
            "task_id": str(row["task_id"]), "kind": str(row["kind"]), "status": str(row["status"]),
            "total": int(row["total"] or 0), "succeeded": s, "failed": f, "cancelled": c,
            "done_count": s + f + c, "config": cfg_obj, "summary": str(row["summary"] or ""),
            "created_at": str(row["created_at"] or ""), "updated_at": str(row["updated_at"] or ""),
            "finished_at": str(row["finished_at"] or ""),
        }

    def _cancel_pending_items(self, task_id: str) -> int:
        """Bulk-mark all unstarted pending task items as cancelled in one transaction."""
        with self.db.write_tx() as conn:
            cur = conn.execute(
                "UPDATE task_items SET status = 'cancelled', stage = '已停止', message = '任务已取消', updated_at = ? "
                "WHERE task_id = ? AND status = 'pending'",
                (now_iso(), task_id),
            )
            return int(cur.rowcount or 0)

    def _clear_session_fields(self, email: str, clear_fields: tuple[str, ...]) -> None:
        """Clear specific session fields with compatibility fallback for parallel storage upgrades."""
        try:
            self.accounts.upsert_session(email, {}, merge=True, clear_fields=clear_fields)
        except TypeError:
            existing = self.accounts.get_session(email) or {}
            for field in clear_fields:
                existing[field] = 0 if field in ("token_exp", "plan_exp") else ""
            self.accounts.upsert_session(email, existing, merge=False)

    def _account_lock(self, email: str) -> threading.Lock:
        key = str(email or "").strip().lower()
        with self._guard:
            lock = self._account_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._account_locks[key] = lock
            return lock

    def _mailbox_source_key(self, account: MailAccount) -> str:
        url = str(account.mail_api_url or "").strip()
        if not url:
            return ""
        try:
            parsed = urlparse(url)
            if parsed.netloc:
                return f"api:{parsed.netloc.lower()}"
        except Exception:
            pass
        return "api:default"

    def _mailbox_sem(self, key: str) -> threading.Semaphore | None:
        if not key:
            return None
        with self._guard:
            sem = self._mailbox_sems.get(key)
            if sem is None:
                sem = threading.Semaphore(self._mailbox_limit)
                self._mailbox_sems[key] = sem
            return sem

    def active_task_ids(self) -> list[str]:
        with self._guard:
            return [tid for tid, t in self._active_threads.items() if t.is_alive()]

    def submit_task(
        self, kind: str, emails: list[str], *, config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if kind not in TASK_KINDS and kind not in self._custom_handlers:
            raise ValueError(f"未知任务类型: {kind}")
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_e in emails:
            em = str(raw_e or "").strip()
            low = em.lower()
            if em and low not in seen:
                seen.add(low)
                cleaned.append(em)
        if not cleaned:
            raise ValueError("未指定任何目标账号")
        cfg = dict(config or {})
        meta = TASK_KINDS.get(kind, {"label": kind, "pool": "protocol", "default_concurrency": 2})
        concurrency = int(cfg.get("concurrency") or meta["default_concurrency"])
        max_pool = int(getattr(self, "protocol_limit", 8)) if meta["pool"] == "protocol" else int(getattr(self, "browser_max_concurrency", 6))
        if kind == "rebind":
            # Interactive OTP queue is keyed by task_id; enforce sequential execution to prevent overwrite races.
            max_pool = 1
        cfg["concurrency"] = max(1, min(max_pool, concurrency, len(cleaned)))

        task_id = self.tasks.create_task(kind, cleaned, config=cfg)
        stop_event = threading.Event()
        thread = threading.Thread(
            target=self._run_batch,
            args=(task_id, kind, cleaned, cfg, stop_event),
            name=f"task-{task_id}",
            daemon=True,
        )
        with self._guard:
            self._stop_events[task_id] = stop_event
            self._active_threads[task_id] = thread
        thread.start()
        self.bus.publish("task_created", {"task_id": task_id, "kind": kind, "total": len(cleaned)})
        return self.tasks.get_task_detail(task_id) or {"task_id": task_id, "kind": kind, "status": "queued"}

    def shutdown(self, timeout: float = 5.0) -> None:
        """Signal all active tasks to stop and join background task threads within timeout."""
        with self._guard:
            events = list(self._stop_events.values())
            threads = list(self._active_threads.values())
        for ev in events:
            ev.set()
        deadline = time.monotonic() + max(0.0, float(timeout or 0.0))
        for t in threads:
            if not t.is_alive():
                continue
            remaining = max(0.0, deadline - time.monotonic())
            if remaining <= 0:
                break
            t.join(timeout=remaining)

    def cancel_task(self, task_id: str) -> bool:
        with self._guard:
            ev = self._stop_events.get(task_id)
        if ev is None:
            return False
        ev.set()
        self.bus.emit_log(f"已发送停止信号给任务 {task_id}", level="warn", task_id=task_id)
        self.bus.publish("task_cancelling", {"task_id": task_id})
        return True

    @staticmethod
    def _find_redacted_config_paths(value: Any, prefix: str = "") -> list[str]:
        found: list[str] = []
        if isinstance(value, dict):
            for k, v in value.items():
                path = f"{prefix}.{k}" if prefix else str(k)
                found.extend(TaskEngine._find_redacted_config_paths(v, path))
        elif isinstance(value, (list, tuple)):
            for idx, item in enumerate(value):
                path = f"{prefix}[{idx}]"
                found.extend(TaskEngine._find_redacted_config_paths(item, path))
        elif isinstance(value, str):
            if value == "***REDACTED***" or "://***:***@" in value:
                found.append(prefix or "config")
        return found

    def retry_failed_task(
        self,
        task_id: str,
        *,
        config_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        detail = self.tasks.get_task_detail(task_id)
        if detail is None:
            raise ValueError(f"任务不存在: {task_id}")
        failed_emails = [
            str(it["email"])
            for it in detail.get("items", [])
            if str(it.get("status") or "") in ("failed", "cancelled") and str(it.get("email") or "").strip()
        ]
        if not failed_emails:
            raise ValueError("该任务没有可重试的失败或已取消项")
        cfg = {**dict(detail.get("config") or {})}
        if isinstance(config_overrides, dict):
            for k, v in config_overrides.items():
                cfg[k] = v
        redacted_keys = self._find_redacted_config_paths(cfg)
        if redacted_keys:
            joined = ", ".join(redacted_keys[:5])
            raise ValueError(
                f"原任务配置包含已脱敏的敏感参数（{joined}），禁止直接重放；请在页面重新填写密码/代理等参数后再提交"
            )
        cfg["retried_from"] = task_id
        self.bus.emit_log(f"正在重试任务 {task_id} 的 {len(failed_emails)} 个失败项…", task_id=task_id)
        return self.submit_task(str(detail["kind"]), failed_emails, config=cfg)

    def submit_task_code(self, task_id: str, code: str) -> bool:
        cleaned = re.sub(r"\D+", "", str(code or ""))[:8]
        if len(cleaned) < 4:
            raise ValueError("请输入有效的数字验证码")
        with self._guard:
            q = self._code_queues.get(task_id)
            meta = self._pending_codes.pop(task_id, None)
        if q is None:
            return False
        q.put(cleaned)
        email_val = str((meta or {}).get("email") or "")
        self.bus.emit_log("已收到手动提交的换绑验证码，继续验证…", email=email_val, task_id=task_id)
        self.bus.publish("code_submitted", {"task_id": task_id, "email": email_val})
        return True

    def list_pending_codes(self) -> list[dict[str, Any]]:
        with self._guard:
            return [dict(v) for v in self._pending_codes.values()]

    def _call_with_proxy_retry(
        self,
        *,
        local_proxy: str,
        dynamic_proxy: str,
        use_pool: bool,
        pool_key: str,
        max_retries: int,
        stop_event: threading.Event,
        log: Callable[[str], None],
        fn: Callable[[Any], T],
    ) -> T:
        """Open a proxy chain and auto-rotate to the next pool proxy on retryable proxy/TLS/CF errors."""
        can_rotate = bool(
            use_pool and not str(dynamic_proxy or "").strip() and len(self.proxies.dynamic_pool(pool_key)) > 0
        )
        retries = max(0, int(max_retries)) if can_rotate else 0
        for attempt in range(retries + 1):
            check_task_cancelled(stop_event)
            active_dynamic = ""
            try:
                with self.proxies.open_chain(
                    local_proxy=local_proxy,
                    dynamic_proxy=dynamic_proxy,
                    use_pool=use_pool,
                    pool_key=pool_key,
                    log=log,
                ) as pcfg:
                    active_dynamic = str(pcfg.dynamic_proxy or "")
                    result = fn(pcfg)
                if active_dynamic:
                    self.proxies.record_success(active_dynamic)
                return result
            except Exception as exc:
                retryable = is_retryable_proxy_error(exc)
                if retryable and active_dynamic and self.proxies.record_failure(active_dynamic, str(exc)[:180]):
                    log(f"代理节点 {active_dynamic} 连续异常，已触发熔断冷却（后续并发将自动跳过）")
                if attempt < retries and retryable:
                    check_task_cancelled(stop_event)
                    base_delay = min(float(self._proxy_retry_max_delay), float(self._proxy_retry_base_delay) * (2**attempt))
                    delay = base_delay + random.uniform(0.0, min(0.5, base_delay * 0.35))
                    log(
                        f"代理/网络异常（{str(exc)[:120]}），{delay:.2f}s 后自动切换代理池下一个健康节点重试 ({attempt + 1}/{retries})…"
                    )
                    if stop_event.wait(delay):
                        raise TaskCancelledError("任务已手动停止") from exc
                    continue
                raise
        raise RuntimeError("代理重试循环意外结束")

    def wait_for_task_completion(self, task_id: str, timeout: float = 10.0) -> bool:
        with self._guard:
            t = self._active_threads.get(task_id)
        if t is None:
            return True
        t.join(timeout=timeout)
        return not t.is_alive()

    def launch_interactive(
        self, mode: str, email: str, *, local_proxy: str = "", dynamic_proxy: str = ""
    ) -> dict[str, Any]:
        return launch_cookie_browser_session(
            self, mode, email, local_proxy=local_proxy, dynamic_proxy=dynamic_proxy, deps=sys.modules[__name__]
        )

    def _delete_deactivated_account(self, email: str, *, task_id: str, reason: str) -> bool:
        removed = self.accounts.delete_accounts([email], delete_sessions=True)
        if removed:
            self.bus.emit_log(
                f"[自动清理] 检测到账号已被 OpenAI 停用，已自动删除账号及 Session（原因：{reason}）",
                level="warn",
                email=email,
                task_id=task_id,
            )
        return bool(removed)

    def _run_batch(
        self, task_id: str, kind: str, emails: list[str], cfg: dict[str, Any], stop_event: threading.Event
    ) -> None:
        meta = TASK_KINDS.get(kind, {"label": kind, "pool": "protocol", "default_concurrency": 2})
        concurrency = int(cfg.get("concurrency") or meta["default_concurrency"])
        is_pipeline = kind == "pipeline" and "pipeline" not in self._custom_handlers

        self.tasks.update_task_status(task_id, status="running")
        self.bus.emit_log(f"任务启动：{meta['label']}（共 {len(emails)} 个账号，并发={concurrency}）", task_id=task_id)
        self.bus.publish("task_updated", self._get_task_summary(task_id) or {"task_id": task_id, "status": "running"})

        def _finish_item(
            email: str, status: str, stage: str, message: str, elapsed_ms: int, result: dict[str, Any] | None = None
        ) -> None:
            kwargs: dict[str, Any] = {"status": status, "stage": stage, "message": message, "elapsed_ms": elapsed_ms}
            if result is not None:
                kwargs["result"] = result
            self.tasks.update_task_item(task_id, email, **kwargs)
            self.tasks.update_task_status(task_id)

        def _run_one(email: str) -> None:
            if stop_event.is_set():
                return
            started = time.monotonic()
            item_status = item_stage = item_message = ""
            elapsed_ms = 0
            item_started = False
            try:
                with self._cancellable_lock(self._account_lock(email), stop_event):
                    with _PoolLease(self, stop_event) as pool_lease:
                        if not is_pipeline:
                            pool_lease.acquire(meta["pool"])
                        if stop_event.is_set():
                            return
                        item_started = True
                        self.tasks.update_task_item(task_id, email, status="running", stage="执行中")
                        self.bus.publish(
                            "task_item",
                            {"task_id": task_id, "email": email, "status": "running", "stage": "执行中"},
                        )
                        try:
                            out = self._execute_item(
                                task_id, kind, email, cfg, stop_event, pool_lease=None if is_pipeline else pool_lease
                            )
                            elapsed_ms = int((time.monotonic() - started) * 1000)
                            item_status, item_stage, item_message = "ok", "完成", str(out.get("message") or "完成")
                            _finish_item(email, item_status, item_stage, item_message, elapsed_ms, result=out)
                            self.bus.emit_log(
                                f"[{meta['label']}] 成功：{item_message} ({elapsed_ms / 1000:.1f}s)", email=email, task_id=task_id
                            )
                            self.bus.publish("account_updated", {"email": email, "task_id": task_id})
                        except TaskCancelledError:
                            elapsed_ms = int((time.monotonic() - started) * 1000)
                            item_status, item_stage, item_message = "cancelled", "已停止", "已手动停止"
                            _finish_item(email, item_status, item_stage, item_message, elapsed_ms)
                        except Exception as exc:
                            elapsed_ms = int((time.monotonic() - started) * 1000)
                            err_text = str(exc)[:300] or type(exc).__name__
                            auto_deleted = False
                            if is_account_deactivated_error(err_text) and bool(cfg.get("auto_delete_deactivated", True)):
                                auto_deleted = self._delete_deactivated_account(email, task_id=task_id, reason=err_text)
                                if auto_deleted and "已自动删除" not in err_text:
                                    err_text = f"{err_text}（已自动删除）"
                            elif _is_mfa_credential_error(err_text):
                                try:
                                    self.accounts.update_account_fields(
                                        email, status="2FA异常", last_activity=f"2FA异常: {err_text[:80]}"
                                    )
                                except Exception:
                                    pass
                            item_status, item_stage, item_message = "failed", "失败", err_text
                            _finish_item(email, item_status, item_stage, item_message, elapsed_ms)
                            self.bus.emit_log(f"[{meta['label']}] 失败：{err_text}", level="error", email=email, task_id=task_id)
                            self.bus.publish("account_updated", {"email": email, "task_id": task_id, "deleted": auto_deleted})
                        finally:
                            summary_payload = self._get_task_summary(task_id)
                            if summary_payload:
                                summary_payload["changed_item"] = {
                                    "email": email, "status": item_status, "stage": item_stage,
                                    "message": item_message, "elapsed_ms": elapsed_ms,
                                }
                                self.bus.publish("task_updated", summary_payload)
            except TaskCancelledError:
                if not item_started:
                    return

        def _run_one_worker(email: str) -> None:
            try:
                _run_one(email)
            finally:
                self._close_thread_db()

        try:
            if concurrency <= 1 or len(emails) <= 1:
                for em in emails:
                    if stop_event.is_set():
                        break
                    _run_one(em)
            else:
                with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix=f"job-{kind}") as pool:
                    it_emails = iter(emails)
                    in_flight: set[Future[None]] = set()
                    while True:
                        while not stop_event.is_set() and len(in_flight) < concurrency:
                            try:
                                em = next(it_emails)
                            except StopIteration:
                                break
                            in_flight.add(pool.submit(_run_one_worker, em))
                        if not in_flight:
                            break
                        done, in_flight = wait(in_flight, timeout=0.2, return_when=FIRST_COMPLETED)
                        for fut in done:
                            try:
                                fut.result()
                            except Exception as exc:
                                self.bus.emit_log(f"任务工作线程异常: {exc}", level="error", task_id=task_id)
        finally:
            try:
                if stop_event.is_set() and self._cancel_pending_items(task_id) > 0:
                    self.tasks.update_task_status(task_id)
                final_status = "cancelled" if stop_event.is_set() else "completed"
                so = self._get_task_summary(task_id) or {}
                summary = f"成功 {so.get('succeeded', 0)} · 失败 {so.get('failed', 0)} · 取消 {so.get('cancelled', 0)}"
                self.tasks.update_task_status(task_id, status=final_status, summary=summary, finished=True)
                final_summary = self._get_task_summary(task_id) or {"task_id": task_id, "status": final_status}
                self.bus.emit_log(f"任务结束：{meta['label']}（{summary}）", task_id=task_id)
                self.bus.publish("task_finished", final_summary)
            finally:
                with self._guard:
                    self._stop_events.pop(task_id, None)
                    self._active_threads.pop(task_id, None)
                self._close_thread_db()

    def _execute_item(
        self,
        task_id: str,
        kind: str,
        email: str,
        cfg: dict[str, Any],
        stop_event: threading.Event,
        *,
        pool_lease: _PoolLease | None = None,
    ) -> dict[str, Any]:
        check_task_cancelled(stop_event)
        account = self.accounts.get_account(email)
        if account is None:
            raise ValueError(f"账号不存在: {email}")
        session = self.accounts.get_session(email) or {}
        all_settings = self.settings.get_all()

        def log(msg: str) -> None:
            self.bus.emit_log(str(msg), email=email, task_id=task_id)

        if kind in self._custom_handlers:
            return dict(self._custom_handlers[kind](account, session, cfg, stop_event, log) or {})

        handler = HANDLER_REGISTRY.get(kind)
        if handler is None:
            raise ValueError(f"未实现的任务类型: {kind}")

        ctx = build_execution_context(
            self, task_id, kind, email, account, session, all_settings, cfg, stop_event, log,
            pool_lease=pool_lease, deps=sys.modules[__name__],
        )
        return handler(ctx)
