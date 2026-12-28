"""register_worker 基础设施：带宽拦截常量、auth-cdn 静态资源缓存、端点观察器与异常定义。"""
from __future__ import annotations

import os
import sys

from ._common import *
from core.app_models import AccountFatalError

_BEST_EFFORT_DEBUG_ENABLED = str(os.environ.get("WORKBENCH_DEBUG_WORKER", "") or "").strip() == "1"
_NON_IGNORABLE_WORKER_ERRORS = (TaskCancelledError, AccountFatalError, KeyboardInterrupt, SystemExit)


def ignore_best_effort_error(exc: BaseException, context: str = "", log_fn=None) -> None:
    """处理非致命清理/UI 探测异常：绝不吞掉任务取消与账号致命错误，debug 模式可观测。"""
    if isinstance(exc, _NON_IGNORABLE_WORKER_ERRORS):
        if sys.exc_info()[1] is exc:
            raise
        raise exc
    if not (_BEST_EFFORT_DEBUG_ENABLED or str(os.environ.get("WORKBENCH_DEBUG_WORKER", "") or "").strip() == "1"):
        return
    if callable(log_fn):
        label = str(context or "best_effort")
        try:
            log_fn(f"[debug][ignored] {label}: {type(exc).__name__}: {exc}")
        except Exception as log_exc:
            if isinstance(log_exc, _NON_IGNORABLE_WORKER_ERRORS):
                raise
            return


def safe_call(fn, *args, default=None, context: str = "", log_fn=None, **kwargs):
    """安全执行单步清理/UI 探测/可选回调；遇到取消或致命异常立即重新抛出。"""
    if fn is None:
        return default
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        ignore_best_effort_error(exc, context=context, log_fn=log_fn)
        return default

# 低流量模式：始终拦截的第三方统计 / 遥测 / 字体域名（纯浪费流量，不影响注册流程）
BANDWIDTH_BLOCKED_HOSTS = (
    "google-analytics.com",
    "googletagmanager.com",
    "googleadservices.com",
    "googlesyndication.com",
    "doubleclick.net",
    "analytics.google.com",
    "sentry.io",
    "mixpanel.com",
    "segment.io",
    "segment.com",
    "amplitude.com",
    "fullstory.com",
    "hotjar.com",
    "newrelic.com",
    "logrocket.com",
    "facebook.net",
    "connect.facebook.net",
    "scorecardresearch.com",
    "clarity.ms",
    "bat.bing.com",
    "zendesk.com",
    "intercom.io",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "accounts.google.com/gsi",
    "clients2.google.com",
    "update.googleapis.com",
    "optimizationguide-pa.googleapis.com",
    "safebrowsing.googleapis.com",
    "browser-intake-datadoghq.com",
)


ABOUT_YOU_SUBMIT_LOCKS: dict[str, threading.RLock] = {}
ABOUT_YOU_SUBMIT_LOCKS_GUARD = threading.Lock()

REGISTRATION_ACCOUNT_PROBE_PATHS = (
    "/backend-api/accounts/optimized/check",
    "/backend-api/accounts/check/v4-2023-04-27?timezone_offset_min=0",
)
# 注册闸门需要在页面内直取的 ChatGPT 接口。
# `block_chatgpt_frontend` 会拦掉 chatgpt.com 上除白名单以外的 fetch/xhr，
# 这几条必须放行，否则「浏览器通道探针」会在出浏览器前被自己的路由拦截 abort 掉。
REGISTRATION_PAGE_ALLOWED_API_PATHS = ("/api/auth/session",) + tuple(
    path.split("?", 1)[0] for path in REGISTRATION_ACCOUNT_PROBE_PATHS
)
# `block_chatgpt_frontend` 生效的主域（抽成常量便于审计与回归测试）。
# 注意：ChatGPT 主站静态前端托管在 cdn.oaistatic.com，认证页托管在 auth-cdn.oaistatic.com（两者域名独立，不可误拦后者）。
CHATGPT_FRONTEND_BLOCK_HOSTS = ("chatgpt.com", "ab.chatgpt.com", "cdn.oaistatic.com")

AUTH_CDN_CACHE_HOST = "auth-cdn.oaistatic.com"
AUTH_CDN_CACHE_EXTS = (".js", ".mjs", ".css")
AUTH_CDN_CACHE_MAX_FILE_BYTES = 8 * 1024 * 1024
AUTH_CDN_CACHE_TTL_SECONDS = 7 * 86400
AUTH_CDN_CACHE_MAX_MEM_ENTRIES = 256
AUTH_CDN_CACHE_MAX_DISK_BYTES = 100 * 1024 * 1024
AUTH_CDN_CACHE_MAX_DISK_ENTRIES = 800


def _is_cacheable_auth_cdn_asset(url: str, resource_type: str = "") -> bool:
    """判断是否为 auth-cdn.oaistatic.com 上带内容哈希的不可变静态 JS/CSS 资源。"""
    try:
        parsed = urlparse(str(url or ""))
        if parsed.scheme not in {"http", "https"}:
            return False
        if (parsed.hostname or "").casefold() != AUTH_CDN_CACHE_HOST:
            return False
        path = str(parsed.path or "")
        if not path.startswith("/assets/"):
            return False
        lower_path = path.lower()
        if not lower_path.endswith(AUTH_CDN_CACHE_EXTS):
            return False
        rtype = str(resource_type or "").lower()
        if rtype and rtype not in {"script", "stylesheet", "other", "fetch"}:
            return False
        return True
    except Exception:
        return False


class _AuthCdnStaticCache:
    """线程安全的 auth-cdn.oaistatic.com 静态资源内存+磁盘共享缓存，消除多账号重复下载。"""

    def __init__(
        self,
        cache_dir: Path | str,
        *,
        max_mem_entries: int = AUTH_CDN_CACHE_MAX_MEM_ENTRIES,
        max_disk_bytes: int | None = None,
        max_disk_entries: int | None = None,
        ttl_seconds: float | None = None,
    ):
        self.cache_dir = Path(cache_dir)
        self.max_mem_entries = max(16, int(max_mem_entries or AUTH_CDN_CACHE_MAX_MEM_ENTRIES))
        self._max_disk_bytes = int(max_disk_bytes) if max_disk_bytes is not None else None
        self._max_disk_entries = int(max_disk_entries) if max_disk_entries is not None else None
        self._ttl_seconds = float(ttl_seconds) if ttl_seconds is not None else None
        self._lock = threading.Lock()
        self._disk_lock = threading.Lock()
        self._mem: dict[str, tuple[str, str, bytes, float]] = {}

    def _effective_ttl(self, ttl_seconds: float | None = None) -> float:
        if ttl_seconds is not None:
            return max(0.0, float(ttl_seconds))
        if self._ttl_seconds is not None:
            return max(0.0, self._ttl_seconds)
        raw = str(os.environ.get("AUTH_CDN_CACHE_TTL_SECONDS", "") or "").strip()
        if raw:
            try:
                val = float(raw)
                if val > 0:
                    return val
            except ValueError as exc:
                ignore_best_effort_error(exc, "auth_cdn_cache.ttl_env")
        return float(AUTH_CDN_CACHE_TTL_SECONDS)

    def _effective_max_disk_bytes(self, max_disk_bytes: int | None = None) -> int:
        if max_disk_bytes is not None:
            return max(0, int(max_disk_bytes))
        if self._max_disk_bytes is not None:
            return max(0, self._max_disk_bytes)
        raw_bytes = str(os.environ.get("AUTH_CDN_CACHE_MAX_DISK_BYTES", "") or "").strip()
        if raw_bytes:
            try:
                val = int(raw_bytes)
                if val > 0:
                    return val
            except ValueError as exc:
                ignore_best_effort_error(exc, "auth_cdn_cache.max_disk_bytes_env")
        raw_mb = str(os.environ.get("AUTH_CDN_CACHE_MAX_DISK_MB", "") or "").strip()
        if raw_mb:
            try:
                val_mb = float(raw_mb)
                if val_mb > 0:
                    return int(val_mb * 1024 * 1024)
            except ValueError as exc:
                ignore_best_effort_error(exc, "auth_cdn_cache.max_disk_mb_env")
        return AUTH_CDN_CACHE_MAX_DISK_BYTES

    def _effective_max_disk_entries(self, max_disk_entries: int | None = None) -> int:
        if max_disk_entries is not None:
            return max(0, int(max_disk_entries))
        if self._max_disk_entries is not None:
            return max(0, self._max_disk_entries)
        raw = str(os.environ.get("AUTH_CDN_CACHE_MAX_DISK_ENTRIES", "") or "").strip()
        if raw:
            try:
                val = int(raw)
                if val > 0:
                    return val
            except ValueError as exc:
                ignore_best_effort_error(exc, "auth_cdn_cache.max_disk_entries_env")
        return AUTH_CDN_CACHE_MAX_DISK_ENTRIES

    @staticmethod
    def _unlink_paths(*paths: Path) -> int:
        freed = 0
        for p in paths:
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            try:
                p.unlink(missing_ok=True)
                freed += size
            except OSError as exc:
                ignore_best_effort_error(exc, "auth_cdn_cache.unlink")
        return freed

    @staticmethod
    def _key(url: str) -> str:
        return hashlib.sha256(str(url or "").encode("utf-8")).hexdigest()

    def _paths(self, url: str) -> tuple[Path, Path]:
        digest = self._key(url)
        return self.cache_dir / f"{digest}.json", self.cache_dir / f"{digest}.bin"

    def has(self, url: str) -> bool:
        return self.get(url) is not None

    def get(self, url: str) -> tuple[str, str, bytes] | None:
        now = time.time()
        ttl = self._effective_ttl()
        with self._lock:
            hit = self._mem.get(url)
            if hit is not None:
                ct, acao, body, ts = hit
                if ttl <= 0 or now - ts <= ttl:
                    return ct, acao, body
                self._mem.pop(url, None)
        meta_path, bin_path = self._paths(url)
        try:
            if not meta_path.is_file() or not bin_path.is_file():
                return None
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (ValueError, json.JSONDecodeError):
                self._unlink_paths(meta_path, bin_path)
                return None
            if not isinstance(meta, dict):
                self._unlink_paths(meta_path, bin_path)
                return None
            ts = float(meta.get("ts") or 0.0)
            if meta.get("url") != url:
                return None
            if ttl > 0 and ts and now - ts > ttl:
                self._unlink_paths(meta_path, bin_path)
                with self._lock:
                    self._mem.pop(url, None)
                return None
            body = bin_path.read_bytes()
            if not body or len(body) > AUTH_CDN_CACHE_MAX_FILE_BYTES:
                self._unlink_paths(meta_path, bin_path)
                return None
            ct = str(meta.get("content_type") or "application/javascript; charset=utf-8")
            acao = str(meta.get("acao") or "*")
            try:
                os.utime(bin_path, None)
                os.utime(meta_path, None)
            except OSError as exc:
                ignore_best_effort_error(exc, "auth_cdn_cache.utime")
        except Exception:
            return None
        with self._lock:
            if len(self._mem) >= self.max_mem_entries:
                oldest = next(iter(self._mem))
                self._mem.pop(oldest, None)
            self._mem[url] = (ct, acao, body, ts or now)
        return ct, acao, body

    def put(self, url: str, content_type: str, acao: str, body: bytes) -> bool:
        if not url or not body or len(body) > AUTH_CDN_CACHE_MAX_FILE_BYTES:
            return False
        ct = str(content_type or "").strip() or (
            "text/css; charset=utf-8" if url.lower().split("?", 1)[0].endswith(".css") else "application/javascript; charset=utf-8"
        )
        allow_origin = str(acao or "").strip() or "*"
        now = time.time()
        with self._lock:
            if len(self._mem) >= self.max_mem_entries and url not in self._mem:
                oldest = next(iter(self._mem))
                self._mem.pop(oldest, None)
            self._mem[url] = (ct, allow_origin, bytes(body), now)
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            meta_path, bin_path = self._paths(url)
            tmp_bin = bin_path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp_meta = meta_path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp_bin.write_bytes(body)
            tmp_bin.replace(bin_path)
            tmp_meta.write_text(
                json.dumps({"url": url, "content_type": ct, "acao": allow_origin, "size": len(body), "ts": now}, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp_meta.replace(meta_path)
        except Exception:
            return False
        safe_call(self.prune_expired_and_oversized, protect_key=self._key(url), context="auth_cdn_cache.prune")
        return True

    def prune_expired_and_oversized(
        self,
        *,
        max_disk_bytes: int | None = None,
        max_disk_entries: int | None = None,
        ttl_seconds: float | None = None,
        protect_key: str = "",
    ) -> dict[str, int]:
        """清理过期条目、孤儿半成品文件，并按 mtime LRU 淘汰超出容量/数量上限的最老条目。"""
        expired_removed = 0
        evicted_removed = 0
        orphan_removed = 0
        bytes_freed = 0

        if not self.cache_dir.is_dir():
            return {
                "expired_removed": 0,
                "evicted_removed": 0,
                "orphan_removed": 0,
                "total_removed": 0,
                "bytes_freed": 0,
                "remaining_entries": 0,
                "remaining_bytes": 0,
            }

        ttl = self._effective_ttl(ttl_seconds)
        limit_bytes = self._effective_max_disk_bytes(max_disk_bytes)
        limit_entries = self._effective_max_disk_entries(max_disk_entries)
        now = time.time()
        drop_mem_urls: list[str] = []

        with self._disk_lock:
            pairs: dict[str, dict[str, tuple[Path, os.stat_result]]] = {}
            stale_tmps: list[tuple[Path, int]] = []
            try:
                with os.scandir(self.cache_dir) as entries:
                    for entry in entries:
                        try:
                            if not entry.is_file():
                                continue
                            st = entry.stat()
                        except OSError:
                            continue
                        name = entry.name
                        p = Path(entry.path)
                        if name.endswith(".tmp"):
                            if now - st.st_mtime > 3600:
                                stale_tmps.append((p, st.st_size))
                            continue
                        if name.endswith(".json"):
                            key = name[:-5]
                            pairs.setdefault(key, {})["json"] = (p, st)
                        elif name.endswith(".bin"):
                            key = name[:-4]
                            pairs.setdefault(key, {})["bin"] = (p, st)
            except OSError:
                return {
                    "expired_removed": 0,
                    "evicted_removed": 0,
                    "orphan_removed": 0,
                    "total_removed": 0,
                    "bytes_freed": 0,
                    "remaining_entries": 0,
                    "remaining_bytes": 0,
                }

            for tmp_path, _tmp_sz in stale_tmps:
                bytes_freed += self._unlink_paths(tmp_path)
                orphan_removed += 1

            # live_entries: (lru_mtime, total_bytes, key, url, meta_path, bin_path)
            live_entries: list[tuple[float, int, str, str, Path, Path]] = []
            for key, files in pairs.items():
                meta_item = files.get("json")
                bin_item = files.get("bin")
                if meta_item is None or bin_item is None:
                    if key == protect_key:
                        continue
                    only_path, only_st = meta_item or bin_item  # type: ignore[misc]
                    # 维护任务调用（protect_key 为空）或孤儿文件已静置超过 60s 时清理，避免与并发写入竞态
                    if not protect_key or (now - only_st.st_mtime > 60.0):
                        bytes_freed += self._unlink_paths(only_path)
                        orphan_removed += 1
                    continue

                meta_path, meta_st = meta_item
                bin_path, bin_st = bin_item
                entry_bytes = int(meta_st.st_size) + int(bin_st.st_size)
                lru_mtime = max(float(meta_st.st_mtime), float(bin_st.st_mtime))

                if key == protect_key:
                    live_entries.append((lru_mtime, entry_bytes, key, "", meta_path, bin_path))
                    continue

                url = ""
                ts = 0.0
                corrupt = False
                try:
                    meta_obj = json.loads(meta_path.read_text(encoding="utf-8"))
                    if not isinstance(meta_obj, dict):
                        corrupt = True
                    else:
                        url = str(meta_obj.get("url") or "")
                        ts = float(meta_obj.get("ts") or 0.0)
                except Exception:
                    corrupt = True

                effective_ts = ts if ts > 0 else lru_mtime
                if corrupt or (ttl > 0 and now - effective_ts > ttl):
                    bytes_freed += self._unlink_paths(meta_path, bin_path)
                    expired_removed += 1
                    if url:
                        drop_mem_urls.append(url)
                    continue

                live_entries.append((lru_mtime, entry_bytes, key, url, meta_path, bin_path))

            live_entries.sort(key=lambda item: (item[0], item[2]))
            remaining_bytes = sum(item[1] for item in live_entries)
            remaining_entries = len(live_entries)

            idx = 0
            while idx < len(live_entries) and (
                (limit_entries > 0 and remaining_entries > limit_entries)
                or (limit_bytes > 0 and remaining_bytes > limit_bytes)
            ):
                _mtime, entry_bytes, key, url, meta_path, bin_path = live_entries[idx]
                idx += 1
                if protect_key and key == protect_key:
                    continue
                bytes_freed += self._unlink_paths(meta_path, bin_path)
                evicted_removed += 1
                remaining_entries -= 1
                remaining_bytes -= entry_bytes
                if url:
                    drop_mem_urls.append(url)

        if drop_mem_urls:
            with self._lock:
                for u in drop_mem_urls:
                    self._mem.pop(u, None)

        return {
            "expired_removed": expired_removed,
            "evicted_removed": evicted_removed,
            "orphan_removed": orphan_removed,
            "total_removed": expired_removed + evicted_removed + orphan_removed,
            "bytes_freed": bytes_freed,
            "remaining_entries": max(0, remaining_entries),
            "remaining_bytes": max(0, remaining_bytes),
        }


AUTH_CDN_STATIC_CACHE = _AuthCdnStaticCache(Path(APP_DIR) / "state_data" / "auth_cdn_cache")
REGISTRATION_CAPTURE_CHATGPT_PATHS = {
    "/api/auth/session",
    "/backend-api/sentinel/chat-requirements/prepare",
    "/backend-api/sentinel/chat-requirements/finalize",
    "/backend-api/accounts/optimized/check",
    "/backend-api/accounts/check/v4-2023-04-27",
}


class PageChannelProbe(NamedTuple):
    """页面通道探针结果。

    reason:
      - "ok"      拿到了真实 HTTP 状态（可能非 2xx，由上层判权威性）
      - "timeout" 页面内 fetch 被自己的 AbortController 切断：网络本身就慢，
                  再走一趟 requests 只会把等待翻倍，所以不再回退
      - "error"   fetch 压根没发出去（路由拦截 / CSP / 连不上）：requests 是真正有效的备用通道
    """

    status: int
    payload: object
    reason: str


def _redact_auth_diagnostic_text(value: str, limit: int = 160) -> str:
    """脱敏认证接口诊断文本中的邮箱与长令牌，保留错误码与可读原因。"""
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "<email>", str(value or ""))
    text = re.sub(r"\b(?=[A-Za-z0-9_-]{32,}\b)(?=[A-Za-z0-9_-]*[0-9A-Z])[A-Za-z0-9_-]+\b", "<token>", text)
    return " ".join(text.split())[:limit]


class _AuthEndpointObserver:
    """无侵入观察浏览器对 auth.openai.com / sentinel.openai.com 指定接口的原生请求与响应。"""

    def __init__(
        self,
        page,
        target_path: str,
        *,
        target_host: str = "auth.openai.com",
        method: str | None = "POST",
        prefix: bool = False,
    ):
        self.page = page
        self.target_path = str(target_path or "")
        self.target_host = str(target_host or "").casefold()
        self.method = str(method).upper() if method else None
        self.prefix = bool(prefix)
        self.started = False
        self.last_activity_at = 0.0
        self.inflight: set[int] = set()
        self.statuses: list[int] = []
        self.error_details: list[str] = []
        self.failures: list[str] = []
        self._listeners: list[tuple[str, object]] = []

    def _matches(self, request) -> bool:
        try:
            if self.method and str(getattr(request, "method", "") or "").upper() != self.method:
                return False
            parsed = urlparse(str(getattr(request, "url", "") or ""))
            if (parsed.hostname or "").casefold() != self.target_host:
                return False
            if self.prefix:
                return parsed.path.startswith(self.target_path)
            return parsed.path == self.target_path
        except Exception:
            return False

    def __enter__(self):
        if callable(getattr(self.page, "on", None)):
            for event, cb in (
                ("request", self._on_request),
                ("response", self._on_response),
                ("requestfailed", self._on_failed),
            ):
                try:
                    self.page.on(event, cb)
                    self._listeners.append((event, cb))
                except Exception as exc:
                    ignore_best_effort_error(exc, f"auth_observer.on.{event}")
        return self

    def __exit__(self, *_args):
        remove = getattr(self.page, "remove_listener", None)
        if callable(remove):
            for event, cb in self._listeners:
                safe_call(remove, event, cb, context=f"auth_observer.off.{event}")
        self._listeners.clear()
        self.inflight.clear()

    def _on_request(self, request) -> None:
        if not self._matches(request):
            return
        self.started = True
        self.last_activity_at = time.time()
        self.inflight.add(id(request))

    def _extract_error_detail(self, response) -> str:
        payload = None
        try:
            payload = response.json()
        except Exception:
            payload = None
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                code = str(err.get("code") or err.get("type") or "").strip()
                if code and not re.fullmatch(r"[a-z][a-z0-9_.-]{1,63}", code):
                    code = _redact_auth_diagnostic_text(code, limit=64)
                msg = _redact_auth_diagnostic_text(str(err.get("message") or ""), limit=120)
                if code and msg:
                    return f"{code}: {msg}"
                if code or msg:
                    return code or msg
            elif isinstance(err, str) and err.strip():
                return _redact_auth_diagnostic_text(err, limit=140)
            detail = str(payload.get("detail") or payload.get("message") or "").strip()
            if detail:
                return _redact_auth_diagnostic_text(detail, limit=140)
        try:
            text = str(response.text() or "").strip()
            if text and not text.lstrip().startswith("<"):
                return _redact_auth_diagnostic_text(text, limit=140)
        except Exception as exc:
            ignore_best_effort_error(exc, "auth_observer.response_text")
        return ""

    def _on_response(self, response) -> None:
        req = getattr(response, "request", None)
        if not self._matches(req):
            return
        self.started = True
        self.last_activity_at = time.time()
        self.inflight.discard(id(req))
        try:
            status = int(response.status)
        except Exception:
            status = 0
        self.statuses.append(status)
        if status >= 400:
            detail = self._extract_error_detail(response)
            if detail:
                self.error_details.append(detail)

    def _on_failed(self, request) -> None:
        if not self._matches(request):
            return
        self.started = True
        self.last_activity_at = time.time()
        self.inflight.discard(id(request))
        self.statuses.append(0)
        failure = _redact_auth_diagnostic_text(str(getattr(request, "failure", "") or ""), limit=140)
        if failure:
            self.failures.append(failure)

    @property
    def has_success(self) -> bool:
        return any(200 <= s < 300 for s in self.statuses)

    @property
    def has_conflict(self) -> bool:
        return 409 in self.statuses

    @property
    def has_client_error(self) -> bool:
        return any(400 <= s < 500 for s in self.statuses)

    @property
    def last_status(self) -> int | None:
        return self.statuses[-1] if self.statuses else None

    def summary(self) -> str:
        parts = []
        if self.statuses:
            if len(self.statuses) == 1:
                parts.append(f"HTTP {self.statuses[0]}")
            else:
                parts.append(f"HTTP {self.statuses}")
        elif self.inflight:
            parts.append("请求仍在进行中")
        elif self.started:
            parts.append("请求已发出但未收到响应")
        else:
            parts.append("未观察到接口请求")
        if self.error_details:
            parts.append(self.error_details[-1])
        elif self.failures:
            parts.append(self.failures[-1])
        return " - ".join(parts)


LOGIN_VERIFICATION_MAX_ATTEMPTS = 2
LOGIN_VERIFICATION_RESPONSE_TIMEOUT = 30.0


class TurnstileGateError(RuntimeError):
    """Sentinel 要求 Turnstile 交互验证，需要浏览器界面兜底。"""


class NeedsUIFallback(RuntimeError):
    """低流量 API 模式遇到无 API 的环节，需要切回 UI 填表流程（由外层 _register 统一兜底）。"""

    def __init__(self, reason: str = ""):
        super().__init__(reason)
        self.reason = reason


class NeedsLogin(RuntimeError):
    """authorize/continue 返回 user_already_exists：该邮箱已有 OpenAI 账号，需改用登录流程。"""


class RegistrationReadinessError(RuntimeError):
    """注册已到达会话阶段，但 Callback/Session/账号探针就绪门未全部通过。"""



__all__ = [
    "ABOUT_YOU_SUBMIT_LOCKS",
    "ABOUT_YOU_SUBMIT_LOCKS_GUARD",
    "AUTH_CDN_CACHE_EXTS",
    "AUTH_CDN_CACHE_HOST",
    "AUTH_CDN_CACHE_MAX_DISK_BYTES",
    "AUTH_CDN_CACHE_MAX_DISK_ENTRIES",
    "AUTH_CDN_CACHE_MAX_FILE_BYTES",
    "AUTH_CDN_CACHE_MAX_MEM_ENTRIES",
    "AUTH_CDN_CACHE_TTL_SECONDS",
    "AUTH_CDN_STATIC_CACHE",
    "AccountFatalError",
    "BANDWIDTH_BLOCKED_HOSTS",
    "CHATGPT_FRONTEND_BLOCK_HOSTS",
    "LOGIN_VERIFICATION_MAX_ATTEMPTS",
    "LOGIN_VERIFICATION_RESPONSE_TIMEOUT",
    "NeedsLogin",
    "NeedsUIFallback",
    "PageChannelProbe",
    "REGISTRATION_ACCOUNT_PROBE_PATHS",
    "REGISTRATION_CAPTURE_CHATGPT_PATHS",
    "REGISTRATION_PAGE_ALLOWED_API_PATHS",
    "RegistrationReadinessError",
    "TurnstileGateError",
    "_AuthCdnStaticCache",
    "_AuthEndpointObserver",
    "_BEST_EFFORT_DEBUG_ENABLED",
    "_is_cacheable_auth_cdn_asset",
    "_redact_auth_diagnostic_text",
    "ignore_best_effort_error",
    "safe_call",
]
