"""HeroSMS country list, price quote parsing, and free-price tier query mixin."""
from __future__ import annotations

from typing import Any, Optional

from adapters.hero_sms_infra import PriceQuote


class HeroSmsPricingMixin:
    """Country & pricing query methods mixed into :class:`hero_sms.HeroSmsClient`."""

    @classmethod
    def _parse_countries(cls, payload: Any) -> dict[int, dict[str, Any]]:
        """解析 HeroSMS getCountries 返回的国家字典/列表。"""
        raw = payload
        if isinstance(raw, dict) and isinstance(raw.get("data"), (dict, list)):
            raw = raw["data"]

        items: list[tuple[Any, Any]] = []
        if isinstance(raw, dict):
            items = list(raw.items())
        elif isinstance(raw, list):
            items = [(None, item) for item in raw]

        countries: dict[int, dict[str, Any]] = {}
        for key, item in items:
            if not isinstance(item, dict):
                continue
            cid = cls._integer(item.get("id", item.get("country", key)), -1)
            if cid <= 0:
                continue
            chn = str(item.get("chn") or item.get("zh") or "").strip()
            eng = str(item.get("eng") or item.get("en") or item.get("name") or "").strip()
            rus = str(item.get("rus") or "").strip()
            visible = bool(cls._integer(item.get("visible", 1), 1))
            countries[cid] = {
                "id": cid,
                "name": chn or eng or rus or f"国家 #{cid}",
                "chn": chn,
                "eng": eng,
                "rus": rus,
                "visible": visible,
            }
        return countries

    def get_countries(self, *, force_refresh: bool = False) -> dict[int, dict[str, Any]]:
        """获取 HeroSMS 支持的国家列表（按国家 ID 索引），支持 60s TTL 缓存。"""
        hit, cached = self._ttl_cache_get("getCountries", (), force_refresh=force_refresh)
        if hit and isinstance(cached, dict):
            return {cid: dict(meta) for cid, meta in cached.items()}
        result = self._request("getCountries")
        self._raise_if_api_error(result, "获取国家列表")
        parsed = self._parse_countries(result)
        self._ttl_cache_set("getCountries", (), parsed)
        return {cid: dict(meta) for cid, meta in parsed.items()}

    @classmethod
    def build_country_quotes_summary(
        cls,
        quotes: list[PriceQuote],
        countries: dict[int, dict[str, Any]] | None = None,
        *,
        max_price: float = 0.0,
        include_out_of_stock: bool = True,
    ) -> list[dict[str, Any]]:
        """合并国家名称与实时 OpenAI 报价/库存，按有库存优先、最低价升序排序。"""
        country_map = countries or {}
        grouped: dict[int, list[PriceQuote]] = {}
        for q in quotes:
            if q.country > 0:
                grouped.setdefault(q.country, []).append(q)

        cap = max(0.0, cls._number(max_price, 0.0))
        all_ids = set(grouped.keys()) | set(country_map.keys())
        rows: list[dict[str, Any]] = []
        for cid in all_ids:
            if cid <= 0:
                continue
            meta = country_map.get(cid) or {}
            c_quotes = grouped.get(cid) or []
            if not c_quotes:
                if not include_out_of_stock or not meta.get("visible", True):
                    continue
                price: Optional[float] = None
                count = 0
                in_stock = False
                within_cap = False
            else:
                min_price = min(q.price for q in c_quotes)
                total_count = sum(q.count for q in c_quotes)
                price = round(min_price, 6)
                count = total_count
                in_stock = total_count > 0
                within_cap = (price <= cap) if cap > 0 else True

            rows.append(
                {
                    "id": cid,
                    "name": str(meta.get("name") or f"国家 #{cid}"),
                    "chn": str(meta.get("chn") or ""),
                    "eng": str(meta.get("eng") or ""),
                    "price": price,
                    "count": count,
                    "in_stock": in_stock,
                    "within_cap": within_cap,
                }
            )

        rows.sort(
            key=lambda item: (
                0 if item["in_stock"] else 1,
                item["price"] if item["price"] is not None else 999999.0,
                -int(item["count"]),
                int(item["id"]),
            )
        )
        return rows

    def get_country_quotes_summary(
        self,
        service: str = None,
        max_price: float = 0.0,
        include_out_of_stock: bool = True,
        *,
        force_refresh: bool = False,
    ) -> list[dict[str, Any]]:
        """查询国家列表与实时 OpenAI (dr) 价格/库存汇总。"""
        service = self._openai_service(service)
        countries = self.get_countries(force_refresh=force_refresh)
        quotes = self.get_price_quotes(service=service, country=0, force_refresh=force_refresh)
        return self.build_country_quotes_summary(
            quotes,
            countries,
            max_price=max_price,
            include_out_of_stock=include_out_of_stock,
        )

    @staticmethod
    def _number(value: Any, default: float = 0.0) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _integer(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @classmethod
    def _parse_price_quotes(cls, payload: Any, service: str) -> list[PriceQuote]:
        """兼容标准 handler_api 及 HeroSMS 包装后的价格响应。"""
        quotes: list[PriceQuote] = []

        def walk(node: Any, path: tuple[str, ...] = ()) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item, path)
                return
            if not isinstance(node, dict):
                return

            price_value = next(
                (node[key] for key in ("cost", "price", "retailPrice", "retail_price") if key in node),
                None,
            )
            if price_value is not None:
                quote_service = str(
                    node.get("service")
                    or node.get("serviceCode")
                    or next((part for part in reversed(path) if part == service), service)
                ).strip()
                country_value = (
                    node.get("country")
                    if "country" in node
                    else node.get("countryId", node.get("country_id", node.get("countryCode")))
                )
                if country_value is None:
                    country_value = next((part for part in path if part.lstrip("-").isdigit()), None)
                price = cls._number(price_value, -1.0)
                count = cls._integer(
                    node.get("count", node.get("quantity", node.get("stock", 1))),
                    1,
                )
                country = cls._integer(country_value, -1)
                if quote_service == service and country >= 0 and price > 0 and count > 0:
                    quotes.append(PriceQuote(quote_service, country, price, count))

            for key, value in node.items():
                if isinstance(value, (dict, list)):
                    walk(value, path + (str(key),))

        walk(payload)
        unique: dict[tuple[str, int, float], PriceQuote] = {}
        for quote in quotes:
            key = (quote.service, quote.country, quote.price)
            previous = unique.get(key)
            if previous is None or quote.count > previous.count:
                unique[key] = quote
        return list(unique.values())

    def get_prices(
        self,
        service: str = None,
        country: int = None,
        *,
        force_refresh: bool = False,
    ) -> dict | str:
        """查询原始价格载荷，支持 60s TTL 缓存。"""
        service = self._openai_service(service)
        country = country if country is not None else self.config.default_country
        eff_country = int(country or 0)
        cache_params = (service, eff_country)
        hit, cached = self._ttl_cache_get("getPrices", cache_params, force_refresh=force_refresh)
        if hit:
            return cached

        params = {"service": service}
        if eff_country > 0:
            params["country"] = str(eff_country)
        result = self._request("getPrices", params)
        self._raise_if_api_error(result, "查询价格")
        self._ttl_cache_set("getPrices", cache_params, result)
        return result

    def get_price_quotes(
        self,
        service: str = None,
        country: int = None,
        *,
        force_refresh: bool = False,
    ) -> list[PriceQuote]:
        """查询实时价格；country=0 按当前 UI 约定表示在所有国家中选择。"""
        service = self._openai_service(service)
        country = country if country is not None else self.config.default_country
        eff_country = int(country or 0)
        result = self.get_prices(service=service, country=eff_country, force_refresh=force_refresh)
        quotes = self._parse_price_quotes(result, service)
        if eff_country > 0:
            quotes = [quote for quote in quotes if quote.country == eff_country]
        return sorted(quotes, key=lambda quote: (quote.price, -quote.count, quote.country))

    def get_lowest_price(
        self,
        service: str = None,
        country: int = None,
        max_price: float = None,
        excluded_countries: set[int] | None = None,
        *,
        force_refresh: bool = False,
    ) -> Optional[PriceQuote]:
        """返回有库存且不超过价格上限的最低报价。"""
        service = self._openai_service(service)
        country = country if country is not None else self.config.default_country
        price_cap = self.config.max_price if max_price is None else max_price
        quotes = self.get_price_quotes(service, country, force_refresh=force_refresh)
        if excluded_countries:
            quotes = [quote for quote in quotes if quote.country not in excluded_countries]
        if price_cap and price_cap > 0:
            quotes = [quote for quote in quotes if quote.price <= price_cap]
        return quotes[0] if quotes else None

    def get_top_countries_by_service(
        self,
        service: str = None,
        *,
        free_price: bool = True,
        force_refresh: bool = False,
    ) -> Any:
        """通过 getTopCountriesByService 查询各国家在售价格档位，支持 60s TTL 缓存。"""
        service = self._openai_service(service)
        cache_params = (service, bool(free_price))
        hit, cached = self._ttl_cache_get("getTopCountriesByService", cache_params, force_refresh=force_refresh)
        if hit:
            return cached

        params: dict[str, str] = {"service": service}
        if free_price:
            params["freePrice"] = "true"
        payload = self._request("getTopCountriesByService", params)
        self._raise_if_api_error(payload, "查询国家档位")
        self._ttl_cache_set("getTopCountriesByService", cache_params, payload)
        return payload

    def get_country_free_price_tiers(
        self,
        service: str,
        country: int,
        *,
        min_exclusive: float = 0.0,
        max_price: float = 0.0,
        force_refresh: bool = False,
    ) -> list[tuple[float, int]]:
        """通过 getTopCountriesByService(freePrice=true) 查询指定国家真实有库存的升序价格档位。"""
        if country <= 0:
            return []
        try:
            payload = self.get_top_countries_by_service(
                service,
                free_price=True,
                force_refresh=force_refresh,
            )
        except Exception:
            return []

        entries: list[dict[str, Any]] = []
        if isinstance(payload, dict):
            for v in payload.values():
                if isinstance(v, dict):
                    entries.append(v)
        elif isinstance(payload, list):
            entries = [v for v in payload if isinstance(v, dict)]

        tiers: dict[float, int] = {}
        for item in entries:
            cid = self._integer(item.get("country", item.get("countryId", -1)), -1)
            if cid != country:
                continue
            fpm = item.get("freePriceMap")
            if isinstance(fpm, dict):
                for raw_p, raw_cnt in fpm.items():
                    p = round(self._number(raw_p, -1.0), 6)
                    cnt = self._integer(raw_cnt, 0)
                    if p > 0 and cnt > 0:
                        if p > min_exclusive and (max_price <= 0 or p <= max_price):
                            tiers[p] = max(tiers.get(p, 0), cnt)
            top_price = round(self._number(item.get("price"), -1.0), 6)
            top_cnt = self._integer(item.get("count"), 0)
            if top_price > 0 and top_cnt > 0:
                if top_price > min_exclusive and (max_price <= 0 or top_price <= max_price):
                    tiers[top_price] = max(tiers.get(top_price, 0), top_cnt)

        return sorted(tiers.items(), key=lambda pair: pair[0])
