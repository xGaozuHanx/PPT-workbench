"""
HeroSMS 自动接码模块
通过 HeroSMS API 自动获取手机号和验证码
API 文档: https://hero-sms.com/cn/api
"""

from __future__ import annotations

from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from enum import Enum
import heapq
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Optional

import requests
from requests.adapters import HTTPAdapter


HERO_SMS_OPENAI_SERVICE = "dr"
DEFAULT_HERO_SMS_BASE_URL = (
    os.environ.get("HERO_SMS_BASE_URL", "").strip()
    or "https://hero-sms.com/stubs/handler_api.php"
)
DEFAULT_RATE_LIMIT_INTERVAL_SECONDS = 0.25
DEFAULT_CACHE_TTL_SECONDS = 60.0
EARLY_CANCEL_WINDOW_SECONDS = 125.0
_MAX_429_RETRIES = 3
_ORIG_REQUESTS_GET = requests.get


class HeroSmsLowBalanceError(RuntimeError):
    """Raised when HeroSMS balance is below the configured safety threshold."""


class ActivationStatus(Enum):
    """激活状态"""
    WAIT_CODE = "STATUS_WAIT_CODE"  # 等待验证码
    WAIT_RETRY = "STATUS_WAIT_RETRY"  # 等待重新发送
    WAIT_RESEND = "STATUS_WAIT_RESEND"  # 等待重发
    CANCELLED = "STATUS_CANCEL"  # 已取消
    OK = "STATUS_OK"  # 已收到验证码
    UNKNOWN = "STATUS_UNKNOWN"


@dataclass
class HeroSmsConfig:
    """HeroSMS API 配置"""
    api_key: str = ""
    base_url: str = DEFAULT_HERO_SMS_BASE_URL
    # 默认配置
    default_country: int = 0  # 0 = 任意国家, 4 = 菲律宾, 6 = 印度尼西亚, 73 = 巴西, 187 = 美国（物理）
    default_service: str = HERO_SMS_OPENAI_SERVICE
    max_price: float = 0.0  # 最大价格，0 = 不限制
    auto_lowest_price: bool = True  # 自动查询有库存的最低价格
    prefer_country_lowest_tier: bool = True  # 指定具体国家时，默认仍查该国内最低价有库存档位
    min_balance: float = 0.0  # 余额预警下限（USD），>0 且余额低于此值时中止拿号

    def __post_init__(self) -> None:
        # 旧配置曾错误地使用 go（Google）。所有新请求强制使用 OpenAI 的 dr。
        self.default_service = HERO_SMS_OPENAI_SERVICE
        self.base_url = str(self.base_url or DEFAULT_HERO_SMS_BASE_URL).strip() or DEFAULT_HERO_SMS_BASE_URL

    def is_configured(self) -> bool:
        return bool(self.api_key)


@dataclass
class Activation:
    """激活信息"""
    activation_id: str
    phone_number: str
    service: str
    country: int
    cost: float
    status: ActivationStatus = ActivationStatus.WAIT_CODE
    code: str = ""
    sms_text: str = ""
    created_at: float = 0.0


@dataclass(frozen=True)
class PriceQuote:
    """HeroSMS 某个国家/服务的实时价格与库存。"""
    service: str
    country: int
    price: float
    count: int


def _normalize_base_url(base_url: str | None) -> str:
    return str(base_url or DEFAULT_HERO_SMS_BASE_URL).strip() or DEFAULT_HERO_SMS_BASE_URL


def mask_hero_sms_secrets(text: str, api_key: str = "") -> str:
    """Mask api_key query parameters and raw api_key literals in any URL or message."""
    out = re.sub(r"([?&]api_key=)[^&\s'\"]+", r"\1***", str(text or ""), flags=re.IGNORECASE)
    key = str(api_key or "").strip()
    if key:
        out = out.replace(key, "***")
    return out


def _sanitize_request_exception(exc: requests.exceptions.RequestException, api_key: str) -> str:
    """Redact api_key from exception args, request.url, response.url, and redirect history."""
    safe_error = mask_hero_sms_secrets(str(exc), api_key)
    exc.args = (safe_error,)

    req = getattr(exc, "request", None)
    if req is not None:
        raw_req_url = getattr(req, "url", None)
        if isinstance(raw_req_url, str) and raw_req_url:
            try:
                req.url = mask_hero_sms_secrets(raw_req_url, api_key)
            except Exception:
                pass

    resp = getattr(exc, "response", None)
    if resp is not None:
        raw_resp_url = getattr(resp, "url", None)
        if isinstance(raw_resp_url, str) and raw_resp_url:
            try:
                resp.url = mask_hero_sms_secrets(raw_resp_url, api_key)
            except Exception:
                pass
        resp_req = getattr(resp, "request", None)
        if resp_req is not None:
            raw_rreq_url = getattr(resp_req, "url", None)
            if isinstance(raw_rreq_url, str) and raw_rreq_url:
                try:
                    resp_req.url = mask_hero_sms_secrets(raw_rreq_url, api_key)
                except Exception:
                    pass
        history = getattr(resp, "history", None) or ()
        for h in history:
            h_url = getattr(h, "url", None)
            if isinstance(h_url, str) and h_url:
                try:
                    h.url = mask_hero_sms_secrets(h_url, api_key)
                except Exception:
                    pass
            h_req = getattr(h, "request", None)
            if h_req is not None:
                hr_url = getattr(h_req, "url", None)
                if isinstance(hr_url, str) and hr_url:
                    try:
                        h_req.url = mask_hero_sms_secrets(hr_url, api_key)
                    except Exception:
                        pass

    return safe_error


def _parse_retry_after_seconds(headers: Any) -> float | None:
    if not headers:
        return None
    raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = float(text)
        return max(0.0, min(120.0, val))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        delta = dt.timestamp() - time.time()
        return max(0.0, min(120.0, delta))
    except Exception:
        return None


class _HeroSmsRateLimiter:
    """Process-wide token-bucket / pacing rate limiter with global HTTP 429 backoff."""

    def __init__(self, min_interval: float = DEFAULT_RATE_LIMIT_INTERVAL_SECONDS) -> None:
        self._lock = threading.Lock()
        self.min_interval = max(0.0, float(min_interval))
        self._next_allowed_at = 0.0
        self._backoff_until = 0.0

    def acquire(self, stop_event: threading.Event | None = None) -> bool:
        """Reserve a request slot and wait outside the lock. Returns False if cancelled."""
        while True:
            if stop_event is not None and stop_event.is_set():
                return False
            with self._lock:
                now = time.monotonic()
                target = max(now, self._next_allowed_at, self._backoff_until)
                wait_s = target - now
                if wait_s <= 0.0:
                    self._next_allowed_at = now + self.min_interval
                    return True
                if stop_event is None or wait_s <= 0.5:
                    self._next_allowed_at = target + self.min_interval
                    reserve_done = True
                else:
                    reserve_done = False
            if reserve_done:
                if stop_event is not None:
                    if stop_event.wait(wait_s):
                        return False
                else:
                    time.sleep(wait_s)
                return True
            if stop_event.wait(min(0.25, wait_s)):
                return False

    def notify_rate_limited(self, retry_after: float | None = None, attempt: int = 0) -> float:
        """Apply a global backoff after receiving HTTP 429 and return the chosen delay."""
        if retry_after is not None and retry_after > 0:
            delay = min(60.0, max(0.25, float(retry_after)))
        else:
            delay = min(30.0, 1.0 * (2 ** max(0, int(attempt))))
        with self._lock:
            now = time.monotonic()
            until = now + delay
            if until > self._backoff_until:
                self._backoff_until = until
            if until > self._next_allowed_at:
                self._next_allowed_at = until
        return delay

    def reset(self) -> None:
        with self._lock:
            self._next_allowed_at = 0.0
            self._backoff_until = 0.0


class _DelayedCancelQueue:
    """Process-wide daemon worker retrying early-denied setStatus(8) cancellations with optional disk persistence."""

    def __init__(self, persist_path: Path | str | None = None) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._heap: list[tuple[float, int, str]] = []
        self._entries: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._thread: threading.Thread | None = None
        self._persist_path: Path | None = Path(persist_path) if persist_path else None

    def set_persist_path(self, persist_path: Path | str | None) -> None:
        with self._cond:
            self._persist_path = Path(persist_path) if persist_path else None

    def _persist_locked(self) -> None:
        path = self._persist_path
        if path is None:
            return
        records: list[dict[str, Any]] = []
        for entry in self._entries.values():
            client = entry.get("client")
            cfg = getattr(client, "config", None)
            base_url = str(getattr(cfg, "base_url", "") or "").strip()
            api_key = str(getattr(cfg, "api_key", "") or "").strip()
            if not base_url or not api_key:
                continue
            records.append(
                {
                    "activation_id": str(entry["activation_id"]),
                    "base_url": base_url,
                    "api_key": api_key,
                    "retry_at": float(entry["retry_at"]),
                    "attempts": int(entry.get("attempts") or 0),
                    "max_retries": int(entry.get("max_retries") or 5),
                }
            )
        try:
            if not records:
                if path.exists():
                    path.unlink()
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp_path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_path, path)
        except Exception:
            pass

    def restore_from_disk(
        self,
        *,
        log_func: Callable[[str], None] | None = None,
        client_factory: Callable[[str, str], Any] | None = None,
    ) -> int:
        path = self._persist_path
        if path is None or not path.exists():
            return 0
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return 0
        if not isinstance(raw, list):
            return 0
        restored = 0
        now = time.time()
        for item in raw:
            if not isinstance(item, dict):
                continue
            act_id = str(item.get("activation_id") or "").strip()
            base_url = str(item.get("base_url") or "").strip()
            api_key = str(item.get("api_key") or "").strip()
            if not act_id or not base_url or not api_key:
                continue
            try:
                retry_at = float(item.get("retry_at") or now)
            except (TypeError, ValueError):
                retry_at = now
            # Drop stale entries older than 6 hours (already expired server-side)
            if (now - retry_at) > 21600:
                continue
            attempts = max(0, int(item.get("attempts") or 0))
            max_retries = max(1, int(item.get("max_retries") or 5))
            if callable(client_factory):
                client = client_factory(base_url, api_key)
            else:
                with _STATE_LOCK:
                    default_factory = _DEFAULT_CLIENT_FACTORY
                if not callable(default_factory):
                    raise RuntimeError(
                        "HeroSMS default client factory is not registered; "
                        "import hero_sms / hero_sms_client or pass client_factory"
                    )
                client = default_factory(api_key, base_url=base_url, log_func=log_func)
            with self._cond:
                if act_id in self._entries:
                    continue
                self._entries[act_id] = {
                    "client": client,
                    "activation_id": act_id,
                    "retry_at": retry_at,
                    "attempts": attempts,
                    "max_retries": max_retries,
                }
                self._seq += 1
                heapq.heappush(self._heap, (retry_at, self._seq, act_id))
                self._ensure_worker_locked()
                self._cond.notify_all()
                restored += 1
        with self._cond:
            self._persist_locked()
        if restored and callable(log_func):
            try:
                log_func(f"已从本地恢复 {restored} 条未完成的 HeroSMS 延迟退单任务")
            except Exception:
                pass
        return restored

    def _ensure_worker_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        t = threading.Thread(
            target=self._run_loop,
            name="herosms-delayed-cancel",
            daemon=True,
        )
        self._thread = t
        t.start()

    def enqueue(
        self,
        client: Any,
        activation_id: str,
        retry_at: float,
        *,
        max_retries: int = 5,
    ) -> None:
        act_id = str(activation_id or "").strip()
        if not act_id:
            return
        with self._cond:
            existing = self._entries.get(act_id)
            if existing is not None:
                if retry_at < float(existing["retry_at"]):
                    existing["retry_at"] = float(retry_at)
                    self._seq += 1
                    heapq.heappush(self._heap, (float(retry_at), self._seq, act_id))
                    self._persist_locked()
                    self._cond.notify_all()
                return
            self._entries[act_id] = {
                "client": client,
                "activation_id": act_id,
                "retry_at": float(retry_at),
                "attempts": 0,
                "max_retries": max(1, int(max_retries)),
            }
            self._seq += 1
            heapq.heappush(self._heap, (float(retry_at), self._seq, act_id))
            self._persist_locked()
            self._ensure_worker_locked()
            self._cond.notify_all()

    def remove(self, activation_id: str) -> bool:
        act_id = str(activation_id or "").strip()
        if not act_id:
            return False
        with self._cond:
            removed = self._entries.pop(act_id, None) is not None
            if removed:
                self._persist_locked()
            return removed

    def pending_ids(self) -> list[str]:
        with self._cond:
            return list(self._entries.keys())

    def pending_count(self) -> int:
        with self._cond:
            return len(self._entries)

    def get_retry_at(self, activation_id: str) -> float | None:
        with self._cond:
            entry = self._entries.get(str(activation_id or "").strip())
            return float(entry["retry_at"]) if entry is not None else None

    def clear(self) -> None:
        with self._cond:
            self._entries.clear()
            self._heap.clear()
            self._persist_locked()
            self._cond.notify_all()

    def _pop_due_batch(self, now: float) -> list[dict[str, Any]]:
        due: list[dict[str, Any]] = []
        with self._cond:
            while self._heap:
                retry_at, _seq, act_id = self._heap[0]
                entry = self._entries.get(act_id)
                if entry is None or abs(float(entry["retry_at"]) - retry_at) > 1e-6:
                    heapq.heappop(self._heap)
                    continue
                if retry_at > now:
                    break
                heapq.heappop(self._heap)
                self._entries.pop(act_id, None)
                due.append(entry)
            if due:
                self._persist_locked()
        return due

    def _execute_entry(self, entry: dict[str, Any]) -> bool:
        client: Any = entry["client"]
        act_id: str = entry["activation_id"]
        attempts = int(entry["attempts"]) + 1
        max_retries = int(entry["max_retries"])
        try:
            ok, retry_needed, detail = client._attempt_cancel_once(act_id)
            if ok:
                client._invalidate_balance_cache()
                return True
            if retry_needed and attempts < max_retries:
                next_at = time.time() + min(60.0, 15.0 * attempts)
                with self._cond:
                    if act_id not in self._entries:
                        entry["attempts"] = attempts
                        entry["retry_at"] = next_at
                        self._entries[act_id] = entry
                        self._seq += 1
                        heapq.heappush(self._heap, (next_at, self._seq, act_id))
                        self._persist_locked()
                        self._cond.notify_all()
                return False
            client.log(f"HeroSMS 延迟退单结束 ({act_id}): {detail or '未确认取消'}")
            return False
        except Exception as exc:
            if attempts < max_retries:
                next_at = time.time() + min(60.0, 15.0 * attempts)
                with self._cond:
                    if act_id not in self._entries:
                        entry["attempts"] = attempts
                        entry["retry_at"] = next_at
                        self._entries[act_id] = entry
                        self._seq += 1
                        heapq.heappush(self._heap, (next_at, self._seq, act_id))
                        self._persist_locked()
                        self._cond.notify_all()
            else:
                client.log(f"HeroSMS 延迟退单最终失败 ({act_id}): {exc}")
            return False

    def process_due_now(self, now: float | None = None) -> int:
        """Process all currently due delayed-cancel entries synchronously (handy for tests)."""
        ts = time.time() if now is None else float(now)
        due = self._pop_due_batch(ts)
        completed = 0
        for entry in due:
            if self._execute_entry(entry):
                completed += 1
        return completed

    def _run_loop(self) -> None:
        while True:
            entry: dict[str, Any] | None = None
            with self._cond:
                while True:
                    while self._heap:
                        retry_at, _seq, act_id = self._heap[0]
                        cur = self._entries.get(act_id)
                        if cur is None or abs(float(cur["retry_at"]) - retry_at) > 1e-6:
                            heapq.heappop(self._heap)
                            continue
                        break
                    if not self._heap:
                        self._cond.wait(timeout=60.0)
                        continue
                    retry_at, _seq, act_id = self._heap[0]
                    wait_s = retry_at - time.time()
                    if wait_s <= 0.0:
                        heapq.heappop(self._heap)
                        entry = self._entries.pop(act_id, None)
                        if entry is not None:
                            self._persist_locked()
                        break
                    self._cond.wait(timeout=min(wait_s, 30.0))
            if entry is not None:
                self._execute_entry(entry)


def _default_delayed_cancel_path() -> Path:
    try:
        from core.paths import APP_DIR
        return Path(APP_DIR) / "state_data" / "hero_sms_pending_cancels.json"
    except Exception:
        return Path(__file__).resolve().parent.parent / "state_data" / "hero_sms_pending_cancels.json"


_STATE_LOCK = threading.RLock()
_CLIENT_REGISTRY: dict[tuple[str, str], Any] = {}
_SHARED_SESSIONS: dict[str, requests.Session] = {}
_V2_SUPPORTED_BY_BASE_URL: dict[str, bool] = {}
_TTL_CACHE: dict[tuple[Any, ...], tuple[float, Any]] = {}
_ACTIVATION_BUY_TS: dict[str, float] = {}
_DEFAULT_CLIENT_FACTORY: Callable[..., Any] | None = None
_GLOBAL_RATE_LIMITER = _HeroSmsRateLimiter()
_DELAYED_CANCEL_QUEUE = _DelayedCancelQueue(persist_path=_default_delayed_cancel_path())


def register_default_client_factory(factory: Callable[..., Any]) -> None:
    """Register the default client factory for delayed-cancel disk restoration (IoC)."""
    global _DEFAULT_CLIENT_FACTORY
    with _STATE_LOCK:
        _DEFAULT_CLIENT_FACTORY = factory


def restore_pending_hero_sms_cancels(
    log_func: Callable[[str], None] | None = None,
    *,
    client_factory: Callable[[str, str], Any] | None = None,
) -> int:
    """Restore persisted delayed-cancel entries on service startup."""
    return _DELAYED_CANCEL_QUEUE.restore_from_disk(log_func=log_func, client_factory=client_factory)


def _get_shared_session(base_url: str) -> requests.Session:
    norm = _normalize_base_url(base_url)
    with _STATE_LOCK:
        sess = _SHARED_SESSIONS.get(norm)
        if sess is None:
            sess = requests.Session()
            sess.trust_env = False
            adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            _SHARED_SESSIONS[norm] = sess
        return sess


def _record_activation_buy_ts(activation_id: str, buy_ts: float) -> None:
    act_id = str(activation_id or "").strip()
    if not act_id or buy_ts <= 0:
        return
    with _STATE_LOCK:
        if len(_ACTIVATION_BUY_TS) >= 4096:
            # Drop oldest half to keep memory bounded
            oldest = sorted(_ACTIVATION_BUY_TS.items(), key=lambda kv: kv[1])[:2048]
            for k, _ in oldest:
                _ACTIVATION_BUY_TS.pop(k, None)
        _ACTIVATION_BUY_TS[act_id] = float(buy_ts)


def _lookup_activation_buy_ts(activation_id: str) -> float:
    act_id = str(activation_id or "").strip()
    if not act_id:
        return 0.0
    with _STATE_LOCK:
        return float(_ACTIVATION_BUY_TS.get(act_id, 0.0))


def reset_hero_sms_caches(*, clear_delayed_cancels: bool = True) -> None:
    """Reset process-wide HeroSMS caches, rate-limiter backoff, and client registry (for tests)."""
    with _STATE_LOCK:
        _CLIENT_REGISTRY.clear()
        _V2_SUPPORTED_BY_BASE_URL.clear()
        _TTL_CACHE.clear()
        _ACTIVATION_BUY_TS.clear()
        sessions = list(_SHARED_SESSIONS.values())
        _SHARED_SESSIONS.clear()
    for sess in sessions:
        try:
            sess.close()
        except Exception:
            pass
    _GLOBAL_RATE_LIMITER.reset()
    if clear_delayed_cancels:
        _DELAYED_CANCEL_QUEUE.clear()
