"""Shared execution context and common helpers for TaskEngine handlers."""
from __future__ import annotations

from dataclasses import dataclass
import sys
import threading
from typing import Any, Callable, TypeVar

from core.app_models import MailAccount
from core.task_control import check_task_cancelled

T = TypeVar("T")
TaskHandler = Callable[["ExecutionContext"], dict[str, Any]]


class _PoolLease:
    """Holds at most one pool semaphore ('protocol' or 'browser') and switches cleanly without nesting."""

    def __init__(self, engine: Any, stop_event: threading.Event) -> None:
        self._engine = engine
        self._stop_event = stop_event
        self.pool: str | None = None

    def acquire(self, pool: str) -> None:
        target = "browser" if pool == "browser" else "protocol"
        if self.pool == target:
            return
        if self.pool is not None:
            self.release()
        sem = self._engine._browser_sem if target == "browser" else self._engine._protocol_sem
        self._engine._acquire_cancellable(sem, self._stop_event)
        self.pool = target
        on_pool = getattr(self._engine, "_adjust_pool_in_use", None)
        if callable(on_pool):
            on_pool(target, 1)

    def switch_to(self, pool: str) -> None:
        target = "browser" if pool == "browser" else "protocol"
        if self.pool == target:
            return
        if self.pool is not None:
            self.release()
        self.acquire(target)

    def release(self) -> None:
        if self.pool is None:
            return
        released_pool = self.pool
        sem = self._engine._browser_sem if released_pool == "browser" else self._engine._protocol_sem
        self.pool = None
        on_pool = getattr(self._engine, "_adjust_pool_in_use", None)
        if callable(on_pool):
            on_pool(released_pool, -1)
        sem.release()

    def __enter__(self) -> "_PoolLease":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.release()


# Task kinds that may poll local mailbox APIs and should honor mailbox concurrency limits.
MAILBOX_GUARDED_KINDS: frozenset[str] = frozenset(
    {
        "protocol_login",
        "protocol_mfa",
        "rotate_mfa",
        "phone_verify",
        "logout_devices",
        "promo_check",
        "iq_check",
        "quota_check",
        "register",
        "password_update",
        "rebind",
        "device_auth",
        "team_join",
    }
)


@dataclass
class ExecutionContext:
    """Per-item runtime context passed to modular TaskEngine handlers."""

    engine: Any
    task_id: str
    kind: str
    email: str
    account: MailAccount
    session: dict[str, Any]
    cfg: dict[str, Any]
    all_settings: dict[str, Any]
    stop_event: threading.Event
    log: Callable[[str], None]
    pool_lease: Any | None
    local_proxy: str
    dynamic_proxy: str
    use_pool: bool
    pool_key: str
    proxy_retries: int
    mb_sem: threading.Semaphore | None
    deps: Any

    @property
    def accounts(self) -> Any:
        return self.engine.accounts

    @property
    def tasks(self) -> Any:
        return self.engine.tasks

    @property
    def settings(self) -> Any:
        return self.engine.settings

    @property
    def bus(self) -> Any:
        return self.engine.bus

    @property
    def proxies(self) -> Any:
        return self.engine.proxies

    def with_mailbox_guard(self, fn: Callable[[], T]) -> T:
        """Run ``fn`` under the per-mailbox semaphore when configured."""
        if self.mb_sem is None:
            return fn()
        with self.engine._cancellable_lock(self.mb_sem, self.stop_event):
            check_task_cancelled(self.stop_event)
            return fn()

    def with_proxy(self, fn: Callable[[str], T], *, override_pool_key: str = "") -> T:
        """Run ``fn(proxy_url)`` with TaskEngine proxy-chain & retry orchestration."""
        return self.engine._call_with_proxy_retry(
            local_proxy=self.local_proxy,
            dynamic_proxy=self.dynamic_proxy,
            use_pool=self.use_pool,
            pool_key=override_pool_key or self.pool_key,
            max_retries=self.proxy_retries,
            stop_event=self.stop_event,
            log=self.log,
            fn=lambda pcfg: fn(pcfg.chain_url or pcfg.dynamic_proxy or pcfg.local_proxy),
        )

    def resolve_browser_proxies(self, pool_key: str = "dynamic_proxies") -> tuple[str, str]:
        """Resolve ``(local_proxy, dynamic_proxy)`` for browser-based flows."""
        lp = self.proxies.local_proxy(self.local_proxy)
        dp = self.dynamic_proxy or (self.proxies.next_dynamic(pool_key) if self.use_pool else "")
        return lp, dp

    def persist_session(self, payload: dict[str, Any] | None) -> None:
        """Decode access-token account metadata and merge-upsert session fields."""
        if not payload:
            return
        self.deps.apply_access_token_account_info(self.account, payload)
        self.accounts.upsert_session(self.email, payload, merge=True)

    def run_in_browser_pool(self, fn: Callable[[], T]) -> T:
        """Switch the active lease to 'browser' (releasing 'protocol' first) or open a fresh lease."""
        if self.pool_lease is not None:
            self.pool_lease.switch_to("browser")
            return fn()
        with _PoolLease(self.engine, self.stop_event) as fb_lease:
            fb_lease.acquire("browser")
            return fn()

    def cfg_bool(self, key: str, default: bool, *, setting_key: str | None = None) -> bool:
        """Resolve a boolean option with per-task cfg overriding global settings."""
        if key in self.cfg:
            return bool(self.cfg[key])
        if setting_key is not None:
            return bool(self.all_settings.get(setting_key, default))
        return bool(default)

    def cfg_str(self, key: str, default: str = "", *, setting_key: str | None = None) -> str:
        """Resolve a string option with per-task cfg overriding global settings."""
        if key in self.cfg:
            return str(self.cfg[key])
        if setting_key is not None:
            return str(self.all_settings.get(setting_key) or default)
        return str(default)

    def use_rt_refresh(self) -> bool:
        """Return whether AT auto-refresh via saved RT is enabled for this item."""
        return self.cfg_bool("use_rt_refresh", True, setting_key="auto_refresh_at_with_rt")


def build_execution_context(
    engine: Any,
    task_id: str,
    kind: str,
    email: str,
    account: MailAccount,
    session: dict[str, Any],
    all_settings: dict[str, Any],
    cfg: dict[str, Any],
    stop_event: threading.Event,
    log: Callable[[str], None],
    *,
    pool_lease: Any | None = None,
    deps: Any | None = None,
) -> ExecutionContext:
    """Build an ``ExecutionContext`` with resolved proxy settings and mailbox semaphore."""
    local_proxy = str(cfg.get("local_proxy") or "")
    dynamic_proxy = str(cfg.get("dynamic_proxy") or "")
    use_pool = (
        bool(cfg["use_proxy_pool"])
        if "use_proxy_pool" in cfg
        else bool(all_settings.get("auto_use_proxy_pool", False))
    )
    pool_key = str(cfg.get("proxy_pool_key") or "dynamic_proxies")
    raw_retries = cfg.get("proxy_retries", all_settings.get("proxy_auto_retry_count", 2))
    try:
        proxy_retries = max(0, min(5, int(raw_retries)))
    except (TypeError, ValueError):
        proxy_retries = 2

    mb_key = engine._mailbox_source_key(account) if kind in MAILBOX_GUARDED_KINDS else ""
    mb_sem = engine._mailbox_sem(mb_key) if mb_key else None
    resolved_deps = deps if deps is not None else sys.modules.get("workbench.jobs.engine")

    return ExecutionContext(
        engine=engine,
        task_id=task_id,
        kind=kind,
        email=email,
        account=account,
        session=session,
        cfg=cfg,
        all_settings=all_settings,
        stop_event=stop_event,
        log=log,
        pool_lease=pool_lease,
        local_proxy=local_proxy,
        dynamic_proxy=dynamic_proxy,
        use_pool=use_pool,
        pool_key=pool_key,
        proxy_retries=proxy_retries,
        mb_sem=mb_sem,
        deps=resolved_deps,
    )


def apply_v4_result(
    account: MailAccount,
    session_patch: dict[str, Any],
    v4_data: dict[str, Any] | None,
    *,
    require_ok_status: bool = True,
    only_write_team_when_plans_present: bool = False,
) -> str:
    """Apply detected v4 plan/workspace info onto ``account`` and ``session_patch``.

    Supports both raw ``check_v4_campaigns`` payloads (``plan_types`` / ``workspaces``
    with ``status == 'ok'``) and flattened protocol results (``v4_plan_types`` /
    ``v4_workspaces``). Returns normalized ``detected_account_type`` (or ``''``).
    """
    if not isinstance(v4_data, dict):
        return ""
    if require_ok_status and v4_data.get("status") != "ok":
        return ""

    detected_type = str(v4_data.get("detected_account_type") or "").strip().lower()
    if detected_type:
        account.account_type = detected_type

    plan_types = v4_data.get("v4_plan_types") or v4_data.get("plan_types")
    workspaces = v4_data.get("v4_workspaces") or v4_data.get("workspaces")
    if plan_types:
        session_patch["v4_plan_types"] = list(plan_types)
    if workspaces:
        session_patch["v4_workspaces"] = list(workspaces)

    if only_write_team_when_plans_present:
        if "has_team_workspace" in v4_data and (plan_types or workspaces):
            session_patch["has_team_workspace"] = bool(v4_data["has_team_workspace"])
            session_patch["team_workspaces"] = list(v4_data.get("team_workspaces") or [])
            if v4_data.get("team_role"):
                session_patch["team_role"] = str(v4_data.get("team_role") or "").strip().lower()
    else:
        session_patch["has_team_workspace"] = bool(v4_data.get("has_team_workspace"))
        session_patch["team_workspaces"] = list(v4_data.get("team_workspaces") or [])
        if "team_role" in v4_data or v4_data.get("team_workspaces") is not None:
            session_patch["team_role"] = str(v4_data.get("team_role") or "").strip().lower()

    seat_stats = v4_data.get("team_seat_stats")
    if isinstance(seat_stats, dict) and seat_stats.get("status") == "ok":
        session_patch["team_seat_stats"] = dict(seat_stats)

    return detected_type


def persist_rotated_rt(
    accounts: Any,
    email: str,
    new_rt: str,
    *,
    account: MailAccount | None = None,
) -> str:
    """Persist a rotated refresh token immediately and return the cleaned RT (or ``''``)."""
    clean_rt = str(new_rt or "").strip()
    if not clean_rt:
        return ""
    accounts.update_account_fields(email, openai_rt=clean_rt)
    if account is not None:
        account.openai_rt = clean_rt
    return clean_rt


def make_rt_rotated_callback(ctx: ExecutionContext) -> Callable[[str], None]:
    """Create an ``on_rt_rotated`` callback bound to ``ctx`` for immediate RT persistence."""

    def _on_rt_rotated(new_rt: str) -> None:
        persist_rotated_rt(ctx.accounts, ctx.email, new_rt, account=ctx.account)

    return _on_rt_rotated


# Aliases kept for internal convenience and discoverability.
_apply_v4_result = apply_v4_result
_persist_rotated_rt = persist_rotated_rt

__all__ = [
    "ExecutionContext",
    "MAILBOX_GUARDED_KINDS",
    "TaskHandler",
    "_PoolLease",
    "_apply_v4_result",
    "_persist_rotated_rt",
    "apply_v4_result",
    "build_execution_context",
    "make_rt_rotated_callback",
    "persist_rotated_rt",
]
