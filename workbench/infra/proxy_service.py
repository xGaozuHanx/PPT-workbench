"""Proxy pool resolution, circuit-breaker cooldowns, chain management, and provider config helpers."""
from __future__ import annotations

import itertools
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from adapters.hero_sms import HeroSmsConfig, HeroSmsPhoneProvider
from adapters.proxy_core import ProxyChainServer, ProxyConfig, detect_proxy_health
from core.proxy_url_utils import normalize_proxy_url


def parse_proxy_lines(raw: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for line in str(raw or "").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        norm = normalize_proxy_url(text)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def build_hero_sms_provider_from_settings(
    settings: dict[str, Any],
    *,
    log: Callable[[str], None] | None = None,
) -> HeroSmsPhoneProvider | None:
    api_key = str(settings.get("hero_sms_api_key") or "").strip()
    if not api_key:
        return None
    base_url = str(settings.get("hero_sms_base_url") or "").strip() or "https://hero-sms.com/stubs/handler_api.php"
    try:
        max_price = max(0.0, float(settings.get("hero_sms_max_price") or 0.0))
    except (TypeError, ValueError):
        max_price = 0.0
    try:
        default_country = max(0, int(settings.get("hero_sms_default_country") or 0))
    except (TypeError, ValueError):
        default_country = 0
    try:
        min_balance = max(0.0, float(settings.get("hero_sms_min_balance") or 0.0))
    except (TypeError, ValueError):
        min_balance = 0.0
    auto_lowest = bool(settings.get("hero_sms_auto_lowest_price", True))
    prefer_country_lowest = bool(settings.get("hero_sms_prefer_country_lowest_tier", True))
    cfg = HeroSmsConfig(
        api_key=api_key,
        base_url=base_url,
        default_country=default_country,
        max_price=max_price,
        auto_lowest_price=auto_lowest,
        prefer_country_lowest_tier=prefer_country_lowest,
        min_balance=min_balance,
    )
    return HeroSmsPhoneProvider(cfg, log_func=log)


class ProxyService:
    """Thread-safe proxy rotator with circuit-breaker cooldowns and chain context helper."""

    def __init__(
        self,
        settings_getter: Callable[[], dict[str, Any]],
        *,
        failure_threshold: int = 2,
        cooldown_seconds: float = 300.0,
    ) -> None:
        self._get_settings = settings_getter
        self._lock = threading.Lock()
        self._counters: dict[str, itertools.count] = {}
        self._stats: dict[str, dict[str, Any]] = {}
        self._default_threshold = max(1, int(failure_threshold))
        self._default_cooldown = max(5.0, float(cooldown_seconds))

    def _entry(self, proxy_url: str) -> dict[str, Any]:
        key = normalize_proxy_url(proxy_url) or str(proxy_url or "").strip()
        rec = self._stats.get(key)
        if rec is None:
            rec = {
                "successes": 0,
                "failures": 0,
                "consecutive_failures": 0,
                "cooldown_until": 0.0,
                "last_error": "",
                "last_used_at": 0.0,
            }
            self._stats[key] = rec
        return rec

    def record_success(self, proxy_url: str) -> None:
        key = normalize_proxy_url(proxy_url) or str(proxy_url or "").strip()
        if not key:
            return
        now = time.time()
        with self._lock:
            rec = self._entry(key)
            rec["successes"] += 1
            rec["consecutive_failures"] = 0
            rec["cooldown_until"] = 0.0
            rec["last_error"] = ""
            rec["last_used_at"] = now

    def record_failure(
        self,
        proxy_url: str,
        error: str = "",
        *,
        threshold: int | None = None,
        cooldown_seconds: float | None = None,
    ) -> bool:
        """Record a proxy failure; returns True if the node just entered/extended cooldown."""
        key = normalize_proxy_url(proxy_url) or str(proxy_url or "").strip()
        if not key:
            return False
        settings = self._get_settings() or {}
        eff_threshold = max(1, int(threshold if threshold is not None else settings.get("proxy_cooldown_threshold", self._default_threshold)))
        eff_cooldown = max(5.0, float(cooldown_seconds if cooldown_seconds is not None else settings.get("proxy_cooldown_seconds", self._default_cooldown)))
        now = time.time()
        with self._lock:
            rec = self._entry(key)
            rec["failures"] += 1
            rec["consecutive_failures"] += 1
            rec["last_error"] = str(error or "")[:200]
            rec["last_used_at"] = now
            if rec["consecutive_failures"] >= eff_threshold:
                rec["cooldown_until"] = now + eff_cooldown
                return True
            return False

    def reset_cooldowns(self, proxy_url: str = "") -> int:
        key = normalize_proxy_url(proxy_url) if proxy_url else ""
        with self._lock:
            if key:
                rec = self._stats.get(key)
                if not rec:
                    return 0
                rec["consecutive_failures"] = 0
                rec["cooldown_until"] = 0.0
                rec["last_error"] = ""
                return 1
            count = 0
            for rec in self._stats.values():
                if rec["cooldown_until"] > 0 or rec["consecutive_failures"] > 0:
                    count += 1
                rec["consecutive_failures"] = 0
                rec["cooldown_until"] = 0.0
                rec["last_error"] = ""
            return count

    def pool_health_status(self, key: str = "dynamic_proxies") -> dict[str, Any]:
        pool = self.dynamic_pool(key)
        now = time.time()
        items: list[dict[str, Any]] = []
        cooling_count = 0
        with self._lock:
            for p in pool:
                rec = self._stats.get(p) or {}
                until = float(rec.get("cooldown_until") or 0.0)
                rem = max(0, int(round(until - now)))
                cooling = rem > 0
                if cooling:
                    cooling_count += 1
                items.append(
                    {
                        "proxy": p,
                        "successes": int(rec.get("successes") or 0),
                        "failures": int(rec.get("failures") or 0),
                        "consecutive_failures": int(rec.get("consecutive_failures") or 0),
                        "cooling_down": cooling,
                        "cooldown_remaining_s": rem,
                        "last_error": str(rec.get("last_error") or ""),
                    }
                )
        return {
            "pool_key": key,
            "total": len(pool),
            "healthy": len(pool) - cooling_count,
            "cooling_down": cooling_count,
            "items": items,
        }

    def local_proxy(self, override: str = "") -> str:
        if override is not None and str(override).strip():
            return normalize_proxy_url(str(override).strip())
        settings = self._get_settings()
        return normalize_proxy_url(str(settings.get("local_proxy") or "").strip())

    def dynamic_pool(self, key: str = "dynamic_proxies") -> list[str]:
        settings = self._get_settings()
        return parse_proxy_lines(settings.get(key) or "")

    def next_dynamic(self, key: str = "dynamic_proxies", *, override: str = "") -> str:
        if override and str(override).strip():
            return normalize_proxy_url(str(override).strip())
        pool = self.dynamic_pool(key)
        if not pool:
            return ""
        now = time.time()
        with self._lock:
            counter = self._counters.setdefault(key, itertools.count())
            start = next(counter) % len(pool)
            # First pass: round-robin skipping nodes currently in circuit-breaker cooldown
            for offset in range(len(pool)):
                candidate = pool[(start + offset) % len(pool)]
                rec = self._stats.get(candidate)
                if not rec or float(rec.get("cooldown_until") or 0.0) <= now:
                    return candidate
            # Fallback if all nodes are cooling down: pick the node whose cooldown expires soonest
            best = min(
                pool,
                key=lambda p: float((self._stats.get(p) or {}).get("cooldown_until") or 0.0),
            )
            return best

    @contextmanager
    def open_chain(
        self,
        *,
        local_proxy: str = "",
        dynamic_proxy: str = "",
        use_pool: bool = False,
        pool_key: str = "dynamic_proxies",
        log: Callable[[str], None] | None = None,
    ) -> Iterator[ProxyConfig]:
        lp = self.local_proxy(local_proxy)
        dp = normalize_proxy_url(dynamic_proxy) if dynamic_proxy else (self.next_dynamic(pool_key) if use_pool else "")
        say = log or (lambda _m: None)
        with ProxyChainServer(lp, dp, say) as chain:
            yield ProxyConfig(
                local_proxy=lp,
                dynamic_proxy=dp,
                chain_url=chain.url,
                effective_dynamic_getter=getattr(chain, "effective_dynamic_proxy", None),
            )

    def check_proxy_health(self, proxy_url: str, *, check_stripe: bool = False) -> dict[str, Any]:
        h = detect_proxy_health(proxy_url, check_stripe=check_stripe)
        return {
            "success": bool(h.success),
            "ip": h.ip,
            "country": h.country,
            "region": h.region,
            "city": h.city,
            "timezone": h.timezone,
            "org": h.org,
            "chatgpt_status": h.chatgpt_status,
            "stripe_status": h.stripe_status,
            "failed_stage": h.failed_stage,
            "error": h.error,
            "summary": h.summary,
        }
