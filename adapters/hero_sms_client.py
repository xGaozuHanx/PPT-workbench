"""HeroSMS core HTTP client (:class:`HeroSmsClient`) and process-wide client factory.

Strict unidirectional DAG layer:
  ``hero_sms_infra`` <- ``hero_sms_pricing`` <- ``hero_sms_client`` <- ``hero_sms_provider`` <- ``hero_sms``
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

import requests

from adapters.hero_sms_infra import (
    DEFAULT_CACHE_TTL_SECONDS,
    DEFAULT_HERO_SMS_BASE_URL,
    EARLY_CANCEL_WINDOW_SECONDS,
    HERO_SMS_OPENAI_SERVICE,
    Activation,
    ActivationStatus,
    HeroSmsConfig,
    _CLIENT_REGISTRY,
    _DELAYED_CANCEL_QUEUE,
    _GLOBAL_RATE_LIMITER,
    _MAX_429_RETRIES,
    _ORIG_REQUESTS_GET,
    _STATE_LOCK,
    _TTL_CACHE,
    _V2_SUPPORTED_BY_BASE_URL,
    _get_shared_session,
    _lookup_activation_buy_ts,
    _normalize_base_url,
    _parse_retry_after_seconds,
    _record_activation_buy_ts,
    _sanitize_request_exception,
    register_default_client_factory,
)
from adapters.hero_sms_pricing import HeroSmsPricingMixin


def get_hero_sms_client(
    api_key: str,
    base_url: str = DEFAULT_HERO_SMS_BASE_URL,
    *,
    default_country: int = 0,
    max_price: float = 0.0,
    auto_lowest_price: bool = True,
    prefer_country_lowest_tier: bool = True,
    min_balance: float = 0.0,
    log_func: Callable[[str], None] | None = None,
) -> "HeroSmsClient":
    """Return a process-wide shared HeroSmsClient keyed by ``(base_url, api_key)``."""
    norm_url = _normalize_base_url(base_url)
    clean_key = str(api_key or "").strip()
    cache_key = (norm_url, clean_key)
    with _STATE_LOCK:
        client = _CLIENT_REGISTRY.get(cache_key)
        if client is None:
            cfg = HeroSmsConfig(
                api_key=clean_key,
                base_url=norm_url,
                default_country=default_country,
                max_price=max_price,
                auto_lowest_price=auto_lowest_price,
                prefer_country_lowest_tier=prefer_country_lowest_tier,
                min_balance=min_balance,
            )
            client = HeroSmsClient(cfg, log_func=log_func)
            _CLIENT_REGISTRY[cache_key] = client
        return client


class HeroSmsClient(HeroSmsPricingMixin):
    """HeroSMS API 客户端"""

    OPENAI_SERVICE = HERO_SMS_OPENAI_SERVICE

    CACHE_TTL_SECONDS = DEFAULT_CACHE_TTL_SECONDS

    def __init__(self, config: HeroSmsConfig, log_func: Callable[[str], None] = None):
        self.config = config
        self.log = log_func or print
        self.activations: dict[str, Activation] = {}
        self._session: requests.Session = _get_shared_session(config.base_url)
        self._rate_limiter = _GLOBAL_RATE_LIMITER
        self._delayed_cancel_queue = _DELAYED_CANCEL_QUEUE
        self._instance_ttl_cache: dict[tuple[Any, ...], tuple[float, Any]] = {}
        self._last_mock_request: Any = None

    @property
    def _v2_supported(self) -> bool:
        norm = _normalize_base_url(self.config.base_url)
        with _STATE_LOCK:
            return _V2_SUPPORTED_BY_BASE_URL.get(norm, True)

    @_v2_supported.setter
    def _v2_supported(self, value: bool) -> None:
        norm = _normalize_base_url(self.config.base_url)
        with _STATE_LOCK:
            _V2_SUPPORTED_BY_BASE_URL[norm] = bool(value)

    def _use_instance_cache(self) -> bool:
        if "_request" not in self.__dict__:
            return False
        cur_req = self.__dict__["_request"]
        if cur_req is not self._last_mock_request:
            self._instance_ttl_cache.clear()
            self._last_mock_request = cur_req
        return True

    def _cache_scope(self) -> Any:
        return ("live", _normalize_base_url(self.config.base_url), str(self.config.api_key or "").strip())

    def _ttl_cache_get(self, action: str, params_key: Any, *, force_refresh: bool = False) -> tuple[bool, Any]:
        if force_refresh:
            return False, None
        now = time.monotonic()
        if self._use_instance_cache():
            full_key = (action, params_key)
            hit = self._instance_ttl_cache.get(full_key)
            if hit is not None and hit[0] > now:
                return True, hit[1]
            if hit is not None:
                self._instance_ttl_cache.pop(full_key, None)
            return False, None
        full_key = (self._cache_scope(), action, params_key)
        with _STATE_LOCK:
            hit = _TTL_CACHE.get(full_key)
            if hit is not None and hit[0] > now:
                return True, hit[1]
            if hit is not None:
                _TTL_CACHE.pop(full_key, None)
        return False, None

    def _ttl_cache_set(self, action: str, params_key: Any, value: Any, *, ttl: float | None = None) -> None:
        ttl_s = self.CACHE_TTL_SECONDS if ttl is None else max(0.0, float(ttl))
        if ttl_s <= 0:
            return
        expires_at = time.monotonic() + ttl_s
        if self._use_instance_cache():
            self._instance_ttl_cache[(action, params_key)] = (expires_at, value)
            return
        full_key = (self._cache_scope(), action, params_key)
        with _STATE_LOCK:
            if len(_TTL_CACHE) >= 1024:
                now = time.monotonic()
                expired = [k for k, (exp, _) in _TTL_CACHE.items() if exp <= now]
                for k in expired:
                    _TTL_CACHE.pop(k, None)
            _TTL_CACHE[full_key] = (expires_at, value)

    def _invalidate_balance_cache(self) -> None:
        self._instance_ttl_cache.pop(("getBalance", ()), None)
        full_key = (self._cache_scope(), "getBalance", ())
        with _STATE_LOCK:
            _TTL_CACHE.pop(full_key, None)

    def _do_http_get(self, url: str, query_params: dict[str, Any], timeout: float) -> requests.Response:
        # Preserve compatibility with unit tests that patch hero_sms.requests.get directly
        if requests.get is not _ORIG_REQUESTS_GET:
            return requests.get(url, params=query_params, timeout=timeout)
        return self._session.get(url, params=query_params, timeout=timeout)

    def _request(
        self,
        action: str,
        params: dict = None,
        *,
        stop_event: threading.Event | None = None,
    ) -> dict | str:
        """发送 API 请求（带全局令牌桶限速、连接池复用、HTTP 429 自动退避重试与全链路密钥脱敏）。"""
        url = self.config.base_url
        query_params = {"api_key": self.config.api_key, "action": action}
        if params:
            query_params.update(params)

        last_exc: requests.exceptions.RequestException | None = None
        for attempt in range(_MAX_429_RETRIES + 1):
            if not self._rate_limiter.acquire(stop_event=stop_event):
                raise RuntimeError("HeroSMS 请求已取消")

            try:
                resp = self._do_http_get(url, query_params, timeout=30)
                status_code = int(getattr(resp, "status_code", 0) or 0)
                if status_code == 429:
                    retry_after = _parse_retry_after_seconds(getattr(resp, "headers", None))
                    delay = self._rate_limiter.notify_rate_limited(retry_after, attempt=attempt)
                    if attempt < _MAX_429_RETRIES:
                        self.log(
                            f"HeroSMS 触发 HTTP 429 限流 ({action})，全局退避 {delay:.1f}s 后重试 "
                            f"({attempt + 1}/{_MAX_429_RETRIES})"
                        )
                        continue
                resp.raise_for_status()

                # 尝试解析 JSON
                try:
                    return resp.json()
                except ValueError:
                    # 返回纯文本
                    return resp.text.strip()
            except requests.exceptions.HTTPError as e:
                status_code = int(getattr(getattr(e, "response", None), "status_code", 0) or 0)
                if status_code == 429 and attempt < _MAX_429_RETRIES:
                    retry_after = _parse_retry_after_seconds(getattr(getattr(e, "response", None), "headers", None))
                    delay = self._rate_limiter.notify_rate_limited(retry_after, attempt=attempt)
                    self.log(
                        f"HeroSMS 触发 HTTP 429 限流 ({action})，全局退避 {delay:.1f}s 后重试 "
                        f"({attempt + 1}/{_MAX_429_RETRIES})"
                    )
                    last_exc = e
                    continue
                safe_error = _sanitize_request_exception(e, self.config.api_key)
                self.log(f"HeroSMS API 请求失败: {safe_error}")
                raise
            except requests.exceptions.RequestException as e:
                safe_error = _sanitize_request_exception(e, self.config.api_key)
                self.log(f"HeroSMS API 请求失败: {safe_error}")
                raise

        if last_exc is not None:
            safe_error = _sanitize_request_exception(last_exc, self.config.api_key)
            self.log(f"HeroSMS API 请求失败: {safe_error}")
            raise last_exc
        raise RuntimeError(f"HeroSMS API 请求未完成: {action}")

    def _openai_service(self, service: str = None) -> str:
        requested = str(service or self.config.default_service or self.OPENAI_SERVICE).strip().lower()
        if requested != self.OPENAI_SERVICE:
            raise ValueError(
                f"HeroSMS 仅允许购买 OpenAI 服务 ({self.OPENAI_SERVICE})，"
                f"已拒绝服务代码: {requested or '<empty>'}"
            )
        return self.OPENAI_SERVICE

    @staticmethod
    def _raise_if_api_error(result: Any, action_label: str) -> None:
        if isinstance(result, str):
            text = result.strip()
            if not text:
                raise RuntimeError(f"HeroSMS {action_label}失败: 返回空响应")
            if text == "BAD_KEY":
                raise RuntimeError("HeroSMS API Key 无效 (BAD_KEY)")
            if text == "BAD_ACTION":
                raise RuntimeError(f"HeroSMS 接口不支持该操作 ({text})")
            if text.startswith("BANNED"):
                raise RuntimeError(f"HeroSMS 账号受限 ({text})")
            if text.startswith(("BAD_", "WRONG_", "ERROR_", "NO_KEY")):
                raise RuntimeError(f"HeroSMS {action_label}失败: {text}")

    def get_balance(self, *, force_refresh: bool = False) -> float:
        """获取账户余额（USD），支持 60s TTL 缓存。遇到无效 Key 或接口错误时抛出 RuntimeError。"""
        hit, cached = self._ttl_cache_get("getBalance", (), force_refresh=force_refresh)
        if hit:
            return float(cached)

        result = self._request("getBalance")
        balance: float
        if isinstance(result, str):
            text = result.strip()
            if text.startswith("ACCESS_BALANCE:"):
                balance = float(text.split(":", 1)[1].strip())
            else:
                self._raise_if_api_error(text, "获取余额")
                raise RuntimeError(f"HeroSMS 获取余额失败: {text}")
        elif isinstance(result, dict):
            found = False
            balance = 0.0
            for key in ("balance", "amount"):
                if key in result:
                    balance = float(result[key])
                    found = True
                    break
            if not found:
                err = result.get("error") or result.get("message") or str(result)
                raise RuntimeError(f"HeroSMS 获取余额失败: {err}")
        else:
            raise RuntimeError(f"HeroSMS 获取余额返回异常格式: {result!r}")

        self._ttl_cache_set("getBalance", (), balance)
        return balance

    def get_number(self, service: str = None, country: int = None, max_price: float = None) -> Optional[Activation]:
        """
        获取手机号

        Args:
            service: 服务代码，默认使用配置中的服务
            country: 国家 ID，默认使用配置中的国家
            max_price: 最大价格

        Returns:
            Activation 对象或 None
        """
        service = self._openai_service(service)
        country = country if country is not None else self.config.default_country
        max_price = self.config.max_price if max_price is None else max_price

        params = {"service": service, "country": str(country)}
        if max_price and max_price > 0:
            params["maxPrice"] = str(max_price)

        result = self._request("getNumber", params)

        if isinstance(result, str):
            if result.startswith("ACCESS_NUMBER:"):
                parts = result.split(":")
                if len(parts) >= 3:
                    activation_id = parts[1]
                    phone_number = parts[2]
                    buy_ts = time.time()

                    activation = Activation(
                        activation_id=activation_id,
                        phone_number=phone_number,
                        service=service,
                        country=country,
                        cost=0.0,
                        status=ActivationStatus.WAIT_CODE,
                        created_at=buy_ts,
                    )
                    with _STATE_LOCK:
                        self.activations[activation_id] = activation
                    _record_activation_buy_ts(activation_id, buy_ts)
                    self._invalidate_balance_cache()
                    self.log(f"获取手机号成功: {phone_number} (激活ID: {activation_id})")
                    return activation
            elif result == "NO_NUMBERS":
                self.log("HeroSMS: 暂无可用号码")
            elif result == "NO_BALANCE":
                self.log("HeroSMS: 余额不足")
            elif result == "BAD_SERVICE":
                self.log(f"HeroSMS: 无效的服务代码: {service}")
            elif result.startswith("BANNED"):
                self.log(f"HeroSMS: 账号被封禁: {result}")

        return None

    def get_number_v2(self, service: str = None, country: int = None, max_price: float = None) -> Optional[Activation]:
        """
        获取手机号（V2 版本，返回更多信息；若服务端不支持 404/405 则自动按 base_url 进程级记住并直走 getNumber）
        """
        service = self._openai_service(service)
        country = country if country is not None else self.config.default_country
        max_price = self.config.max_price if max_price is None else max_price

        if not self._v2_supported:
            return self.get_number(service=service, country=country, max_price=max_price)

        params = {"service": service, "country": str(country)}
        if max_price and max_price > 0:
            params["maxPrice"] = str(max_price)

        try:
            result = self._request("getNumberV2", params)
        except requests.exceptions.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else 0
            if status_code not in {404, 405}:
                raise
            self._v2_supported = False
            self.log(f"HeroSMS getNumberV2 返回 HTTP {status_code}，自动回退 getNumber")
            return self.get_number(service=service, country=country, max_price=max_price)

        if isinstance(result, dict) and "activationId" in result:
            buy_ts = time.time()
            activation = Activation(
                activation_id=str(result["activationId"]),
                phone_number=str(result["phoneNumber"]),
                service=service,
                country=result.get("countryCode", country),
                cost=float(result.get("activationCost", 0)),
                status=ActivationStatus.WAIT_CODE,
                created_at=buy_ts,
            )
            with _STATE_LOCK:
                self.activations[activation.activation_id] = activation
            _record_activation_buy_ts(activation.activation_id, buy_ts)
            self._invalidate_balance_cache()
            self.log(f"获取手机号成功: {activation.phone_number} (激活ID: {activation.activation_id}, 费用: {activation.cost})")
            return activation

        return None

    def get_number_at_lowest_price(
        self,
        service: str = None,
        country: int = None,
        max_price: float = None,
        excluded_countries: set[int] | None = None,
    ) -> Optional[Activation]:
        """查询最低实时价格后获取号码；若牌价档无货则自动查 freePriceMap 真实有库存档位并向上阶梯兜底。"""
        service = self._openai_service(service)
        country = country if country is not None else self.config.default_country
        price_cap = self.config.max_price if max_price is None else max_price
        try:
            quote = self.get_lowest_price(service, country, price_cap, excluded_countries)
        except requests.exceptions.HTTPError as exc:
            status_code = exc.response.status_code if exc.response is not None else 0
            if status_code not in {404, 405}:
                raise
            self.log(f"HeroSMS 价格接口返回 HTTP {status_code}，按现有价格限制直接拿号")
            return self.get_number_v2(service, country, price_cap)

        if quote is None:
            cap_text = f"，价格上限 ${price_cap:g}" if price_cap and price_cap > 0 else ""
            self.log(f"HeroSMS: 服务 {service} 暂无符合条件的号码{cap_text}")
            return None

        self.log(
            f"HeroSMS 最低可用报价: 国家 {quote.country}，"
            f"${quote.price:g}，库存 {quote.count}"
        )
        activation = self.get_number_v2(service, quote.country, quote.price)
        if activation:
            if activation.cost <= 0:
                activation.cost = quote.price
            return activation

        # getPrices 的 retail_price 档位可能已瞬时售罄：自动查 freePriceMap 真实在售低价档位阶梯重试
        real_tiers = self.get_country_free_price_tiers(
            service,
            quote.country,
            min_exclusive=quote.price,
            max_price=price_cap or 0.0,
        )
        tried_prices: set[float] = {round(quote.price, 6)}
        for tier_price, tier_count in real_tiers[:3]:
            if tier_price in tried_prices:
                continue
            tried_prices.add(tier_price)
            self.log(
                f"HeroSMS 牌价档 ${quote.price:g} 无货，自动切换真实有库存档位: "
                f"国家 {quote.country}，${tier_price:g}，库存 {tier_count}"
            )
            activation = self.get_number_v2(service, quote.country, tier_price)
            if activation:
                if activation.cost <= 0:
                    activation.cost = tier_price
                return activation

        # 最终在用户配置的价格上限内兜底拿号（避免被过时的最低牌价卡死）
        if price_cap and price_cap > quote.price and round(price_cap, 6) not in tried_prices:
            self.log(f"HeroSMS 按价格上限 ${price_cap:g} 兜底拿号（国家 {quote.country}）")
            activation = self.get_number_v2(service, quote.country, price_cap)
            if activation:
                if activation.cost <= 0:
                    activation.cost = price_cap
                return activation

        return None

    def get_status(
        self,
        activation_id: str,
        *,
        stop_event: threading.Event | None = None,
    ) -> ActivationStatus:
        """获取激活状态"""
        if stop_event is not None and "_request" not in self.__dict__:
            result = self._request("getStatus", {"id": activation_id}, stop_event=stop_event)
        else:
            result = self._request("getStatus", {"id": activation_id})

        if isinstance(result, str):
            if result.startswith("STATUS_OK:"):
                code = result.split(":")[1] if ":" in result else ""
                if activation_id in self.activations:
                    self.activations[activation_id].status = ActivationStatus.OK
                    self.activations[activation_id].code = code
                return ActivationStatus.OK
            elif result == "STATUS_WAIT_CODE":
                return ActivationStatus.WAIT_CODE
            elif result == "STATUS_WAIT_RETRY":
                return ActivationStatus.WAIT_RETRY
            elif result == "STATUS_WAIT_RESEND":
                return ActivationStatus.WAIT_RESEND
            elif result == "STATUS_CANCEL":
                return ActivationStatus.CANCELLED

        return ActivationStatus.UNKNOWN

    def get_status_v2(
        self,
        activation_id: str,
        *,
        stop_event: threading.Event | None = None,
    ) -> dict:
        """获取激活状态（V2 版本，返回详细信息）"""
        if stop_event is not None and "_request" not in self.__dict__:
            result = self._request("getStatusV2", {"id": activation_id}, stop_event=stop_event)
        else:
            result = self._request("getStatusV2", {"id": activation_id})

        if isinstance(result, dict):
            if activation_id in self.activations:
                activation = self.activations[activation_id]
                sms_data = result.get("sms", {})
                if sms_data:
                    activation.code = str(sms_data.get("code", ""))
                    activation.sms_text = str(sms_data.get("text", ""))
                    if activation.code:
                        activation.status = ActivationStatus.OK

        return result if isinstance(result, dict) else {}

    def set_status(self, activation_id: str, status: int) -> bool:
        """
        设置激活状态

        Args:
            activation_id: 激活 ID
            status: 状态码
                3 = 请求重新发送短信
                6 = 完成激活（收到并确认验证码）
                8 = 取消激活（返还资金）

        Returns:
            是否成功
        """
        result = self._request("setStatus", {"id": activation_id, "status": str(status)})

        if isinstance(result, str):
            if result == "ACCESS_RETRY_GET":
                self.log(f"已请求重新发送验证码: {activation_id}")
                return True
            elif result == "ACCESS_CANCEL":
                self.log(f"已取消激活: {activation_id}")
                if activation_id in self.activations:
                    self.activations[activation_id].status = ActivationStatus.CANCELLED
                return True
            elif result == "ACCESS_ACTIVATION":
                self.log(f"激活已完成: {activation_id}")
                if activation_id in self.activations:
                    self.activations[activation_id].status = ActivationStatus.OK
                return True

        return False

    def finish_activation(self, activation_id: str) -> bool:
        """完成激活（确认收到验证码）"""
        self._delayed_cancel_queue.remove(activation_id)
        return self.set_status(activation_id, 6)

    def _attempt_cancel_once(self, activation_id: str) -> tuple[bool, bool, str]:
        """Execute one immediate setStatus(8). Returns ``(cancelled, should_defer_retry, detail)``."""
        try:
            result = self._request("setStatus", {"id": activation_id, "status": "8"})
        except requests.exceptions.HTTPError as exc:
            status_code = int(getattr(getattr(exc, "response", None), "status_code", 0) or 0)
            if status_code in (409, 429) or status_code >= 500:
                return False, True, f"HTTP {status_code}"
            raise
        except requests.exceptions.RequestException as exc:
            return False, True, str(exc)

        if isinstance(result, str):
            text = result.strip()
            if text == "ACCESS_CANCEL":
                self.log(f"已取消激活: {activation_id}")
                if activation_id in self.activations:
                    self.activations[activation_id].status = ActivationStatus.CANCELLED
                return True, False, text
            if "EARLY_CANCEL" in text.upper():
                return False, True, text
            if text in ("NO_ACTIVATION", "ACCESS_ACTIVATION"):
                return True, False, text
            return False, False, text

        if isinstance(result, dict):
            status_val = str(result.get("status") or result.get("error") or result.get("message") or "")
            if "EARLY_CANCEL" in status_val.upper():
                return False, True, status_val
            if status_val.upper() == "ACCESS_CANCEL":
                self.log(f"已取消激活: {activation_id}")
                if activation_id in self.activations:
                    self.activations[activation_id].status = ActivationStatus.CANCELLED
                return True, False, status_val
            return False, False, status_val

        return False, False, str(result)

    def cancel_activation(
        self,
        activation_id: str,
        *,
        created_at: float | None = None,
        allow_defer: bool = True,
    ) -> bool:
        """取消激活（返还资金）；遇购号不足 125s 或 HTTP 409 / EARLY_CANCEL_DENIED 自动入延迟退单队列。"""
        act_id = str(activation_id or "").strip()
        if not act_id:
            return False

        buy_ts = 0.0
        if created_at is not None and float(created_at) > 0:
            buy_ts = float(created_at)
        elif act_id in self.activations and self.activations[act_id].created_at > 0:
            buy_ts = float(self.activations[act_id].created_at)
        else:
            buy_ts = _lookup_activation_buy_ts(act_id)

        now = time.time()
        if allow_defer and buy_ts > 0 and (now - buy_ts) < EARLY_CANCEL_WINDOW_SECONDS:
            retry_at = buy_ts + EARLY_CANCEL_WINDOW_SECONDS
            wait_s = max(1, int(round(retry_at - now)))
            self._delayed_cancel_queue.enqueue(self, act_id, retry_at)
            self.log(
                f"HeroSMS 激活 {act_id} 距购号不足 {int(EARLY_CANCEL_WINDOW_SECONDS)}s，"
                f"已加入延迟退单队列（约 {wait_s}s 后自动执行 setStatus(8) 退费）"
            )
            return True

        ok, retry_needed, detail = self._attempt_cancel_once(act_id)
        if ok:
            self._delayed_cancel_queue.remove(act_id)
            self._invalidate_balance_cache()
            return True
        if allow_defer and retry_needed:
            base_ts = buy_ts if buy_ts > 0 else now
            retry_at = max(base_ts + EARLY_CANCEL_WINDOW_SECONDS, now + 15.0)
            wait_s = max(1, int(round(retry_at - now)))
            self._delayed_cancel_queue.enqueue(self, act_id, retry_at)
            self.log(
                f"HeroSMS 立即退单受限 ({act_id}: {detail})，"
                f"已加入延迟退单队列（约 {wait_s}s 后自动重试 setStatus(8)）"
            )
            return True
        return False

    def request_retry(self, activation_id: str) -> bool:
        """请求重新发送验证码"""
        return self.set_status(activation_id, 3)

    def wait_for_code(
        self,
        activation_id: str,
        timeout: int = 180,
        interval: int = 5,
        stop_event: threading.Event | None = None,
    ) -> Optional[str]:
        """
        等待验证码（支持 stop_event 响应取消，遇到瞬时 HTTP 429 / 网络抖动时重试不直接中止）

        Args:
            activation_id: 激活 ID
            timeout: 超时时间（秒）
            interval: 检查间隔（秒）
            stop_event: 可选任务取消事件

        Returns:
            验证码或 None
        """
        if activation_id not in self.activations:
            self.log(f"未知的激活 ID: {activation_id}")
            return None

        activation = self.activations[activation_id]
        start_time = time.time()
        last_notice = 0.0
        eff_interval = max(0.05, float(interval))

        self.log(f"等待验证码: {activation.phone_number}")

        while time.time() - start_time < timeout:
            if stop_event is not None and stop_event.is_set():
                self.log("等待验证码已取消")
                return None

            try:
                status = self.get_status(activation_id, stop_event=stop_event)
            except requests.exceptions.HTTPError as exc:
                status_code = int(getattr(getattr(exc, "response", None), "status_code", 0) or 0)
                if status_code == 429 or status_code >= 500:
                    retry_after = _parse_retry_after_seconds(getattr(getattr(exc, "response", None), "headers", None))
                    wait_s = max(eff_interval, float(retry_after or 0.0))
                    self.log(f"HeroSMS 轮询验证码遇到 HTTP {status_code}，{wait_s:.1f}s 后继续重试")
                    if stop_event is not None:
                        if stop_event.wait(wait_s):
                            return None
                    else:
                        time.sleep(wait_s)
                    continue
                raise
            except requests.exceptions.RequestException as exc:
                self.log(f"HeroSMS 轮询验证码网络抖动（继续等待）: {exc}")
                if stop_event is not None:
                    if stop_event.wait(eff_interval):
                        return None
                else:
                    time.sleep(eff_interval)
                continue
            except RuntimeError as exc:
                if stop_event is not None and stop_event.is_set():
                    return None
                if "已取消" in str(exc):
                    return None
                raise

            if status == ActivationStatus.OK:
                code = activation.code
                if code:
                    self.log(f"收到验证码: {code}")
                    return code
                # 尝试 V2 获取更多信息
                v2_data = self.get_status_v2(activation_id, stop_event=stop_event)
                if v2_data.get("sms", {}).get("code"):
                    code = v2_data["sms"]["code"]
                    self.log(f"收到验证码: {code}")
                    return code
            elif status == ActivationStatus.CANCELLED:
                self.log("激活已取消")
                return None

            # 定期输出等待提示
            if time.time() - last_notice >= 20:
                remain = max(0, int(timeout - (time.time() - start_time)))
                self.log(f"仍在等待验证码，剩余约 {remain}s")
                last_notice = time.time()

            remaining_timeout = timeout - (time.time() - start_time)
            if remaining_timeout <= 0:
                break
            sleep_s = min(eff_interval, remaining_timeout)
            if stop_event is not None:
                if stop_event.wait(sleep_s):
                    self.log("等待验证码已取消")
                    return None
            else:
                time.sleep(sleep_s)

        self.log("等待验证码超时")
        return None

    def get_active_activations(self) -> list[dict]:
        """获取所有活动激活"""
        result = self._request("getActiveActivations")
        if isinstance(result, dict) and result.get("status") == "success":
            return result.get("data", [])
        return []


register_default_client_factory(get_hero_sms_client)
