from __future__ import annotations

"""代理：配置模型、出口探测、提供商代理池与本地代理链服务。"""

import dataclasses
import json
import random
import re
import secrets
import select
import socket
import threading
import time
from typing import Any
from ipaddress import ip_address
from concurrent.futures import ThreadPoolExecutor
from collections import deque
import base64
import ssl
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse, urlsplit, urlunsplit
import requests
from core.app_models import ProxyExitCheckError, ProxyHealthResult
from core.proxy_url_utils import (
    _provider_api_strings,
    _proxy_exit_failed_text,
    format_proxy_chain_label,
    normalize_proxy_url,
    parse_provider_api_proxies,
    parse_provider_regions,
    provider_api_request_url,
    proxy_exit_country,
    random_provider_sid,
)


CHATGPT_BASE_URL = "https://chatgpt.com"


PAY_LONG_LINK_TIMEOUT = 30


PROVIDER_PROXY_TARGET_STOCK = 24


PROVIDER_PROXY_LOW_WATER = 6


PROVIDER_PROXY_MAX_WORKERS = 12


PROVIDER_PROXY_BACKOFF_SECONDS = (1, 2, 5, 10, 30)


PROVIDER_PROXY_ROLES = ("create", "followup", "approve")


# Older GUI builds could persist only the ClipProxy Traffic port after the
# endpoint field was edited. Keep this migration deliberately narrow so a
# port-only value from another provider is not guessed silently.
CLIPROXY_LEGACY_PORT_ENDPOINTS = {"3010": "us.cliproxy.io:3010"}


def _provider_proxy_exit_ip(proxy_exit: str) -> str:
    first_token = str(proxy_exit or "").strip().split(maxsplit=1)[0]
    try:
        return str(ip_address(first_token))
    except ValueError:
        return ""


@dataclasses.dataclass
class ProxyConfig:
    local_proxy: str = ""
    dynamic_proxy: str = ""
    chain_url: str = ""
    effective_dynamic_getter: Any = None

    @property
    def effective_dynamic_proxy(self) -> str:
        if callable(self.effective_dynamic_getter):
            try:
                val = str(self.effective_dynamic_getter() or "").strip()
                if val:
                    return val
            except Exception:
                pass
        return self.dynamic_proxy

    @property
    def label(self) -> str:
        return format_proxy_chain_label(self.local_proxy, self.effective_dynamic_proxy)


def _proxy_location_from_ipinfo(payload: dict) -> dict:
    return {
        "ip": payload.get("ip"),
        "country": payload.get("country"),
        "region": payload.get("region"),
        "city": payload.get("city"),
        "timezone": payload.get("timezone"),
        "org": payload.get("org"),
    }


def _proxy_location_from_ipwho(payload: dict) -> dict:
    timezone_payload = payload.get("timezone") or {}
    connection_payload = payload.get("connection") or {}
    return {
        "ip": payload.get("ip"),
        "country": payload.get("country_code"),
        "region": payload.get("region"),
        "city": payload.get("city"),
        "timezone": timezone_payload.get("id") if isinstance(timezone_payload, dict) else timezone_payload,
        "org": connection_payload.get("org") if isinstance(connection_payload, dict) else "",
    }


def _proxy_location_from_country_is(payload: dict) -> dict:
    return {
        "ip": payload.get("ip"),
        "country": payload.get("country"),
        "region": "",
        "city": "",
        "timezone": "",
        "org": "",
    }


def _detect_proxy_location(client, timeout: int) -> dict:
    # Residential gateways may throttle one IP lookup provider. A timeout from
    # one provider does not prove that the proxy itself is unavailable.
    geo_timeout = min(max(1, int(timeout or 15)), 5)
    providers = (
        ("IPInfo", "https://ipinfo.io/json", _proxy_location_from_ipinfo),
        ("IPWho", "https://ipwho.is/", _proxy_location_from_ipwho),
        ("CountryIs", "https://api.country.is/", _proxy_location_from_country_is),
    )
    errors: list[str] = []
    for provider_name, url, normalize_payload in providers:
        try:
            response = client.get(url, timeout=geo_timeout)
            if response.status_code != 200:
                errors.append(f"{provider_name} HTTP {response.status_code}")
                continue
            payload = normalize_payload(response.json() or {})
            ip = str(payload.get("ip") or "").strip()
            country = str(payload.get("country") or "").strip().upper()
            if not ip or not re.fullmatch(r"[A-Z]{2}", country):
                errors.append(f"{provider_name} missing IP/country")
                continue
            return {
                "ip": ip,
                "country": country,
                "region": str(payload.get("region") or "").strip(),
                "city": str(payload.get("city") or "").strip(),
                "timezone": str(payload.get("timezone") or "").strip(),
                "org": str(payload.get("org") or "").strip(),
            }
        except Exception as exc:
            errors.append(f"{provider_name}: {exc}")
    raise RuntimeError("; ".join(errors) or "all proxy location providers failed")


def _new_proxy_probe_session(normalized_proxy: str) -> requests.Session:
    sess = requests.Session()
    sess.trust_env = False
    if normalized_proxy:
        sess.proxies.update({"http": normalized_proxy, "https": normalized_proxy})
    return sess


def detect_proxy_health(proxy_url: str, timeout: int = 15, session=None, expected_country: str = "", *, check_stripe: bool = True) -> ProxyHealthResult:
    normalized = normalize_proxy_url(proxy_url)

    # 真实调用（未注入 mock session）时并行探测 IP 归属地、ChatGPT 与 Stripe，将体检耗时压缩一半
    if session is None:
        from concurrent.futures import ThreadPoolExecutor

        def _probe_geo():
            s = _new_proxy_probe_session(normalized)
            try:
                return _detect_proxy_location(s, timeout)
            finally:
                try:
                    s.close()
                except Exception:
                    pass

        def _probe_chatgpt():
            s = _new_proxy_probe_session(normalized)
            try:
                resp = s.get(f"{CHATGPT_BASE_URL}/api/auth/csrf", timeout=timeout)
                return int(resp.status_code)
            finally:
                try:
                    s.close()
                except Exception:
                    pass

        def _probe_stripe():
            s = _new_proxy_probe_session(normalized)
            try:
                resp = s.get("https://api.stripe.com/v1/payment_pages/__connectivity_check__", timeout=timeout)
                return int(resp.status_code)
            finally:
                try:
                    s.close()
                except Exception:
                    pass

        max_workers = 3 if check_stripe else 2
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            f_geo = pool.submit(_probe_geo)
            f_gpt = pool.submit(_probe_chatgpt)
            f_stripe = pool.submit(_probe_stripe) if check_stripe else None

            try:
                base = f_geo.result()
            except Exception as exc:
                exp_cc = str(expected_country or "").strip().upper()
                if not re.fullmatch(r"[A-Z]{2}", exp_cc):
                    return ProxyHealthResult(False, failed_stage="出口", error=str(exc))
                base = {
                    "ip": "",
                    "country": exp_cc,
                    "region": "",
                    "city": "",
                    "timezone": "",
                    "org": "country-source=provider-selector",
                }

            try:
                chatgpt_status = f_gpt.result()
                if chatgpt_status not in (200, 403):
                    return ProxyHealthResult(False, **base, chatgpt_status=chatgpt_status, failed_stage="ChatGPT", error=f"HTTP {chatgpt_status}")
            except Exception as exc:
                return ProxyHealthResult(False, **base, failed_stage="ChatGPT", error=str(exc))

            if not check_stripe or f_stripe is None:
                return ProxyHealthResult(True, **base, chatgpt_status=chatgpt_status)

            try:
                stripe_status = f_stripe.result()
                if stripe_status == 407 or stripe_status == 429 or stripe_status >= 500:
                    return ProxyHealthResult(
                        False,
                        **base,
                        chatgpt_status=chatgpt_status,
                        stripe_status=stripe_status,
                        failed_stage="Stripe",
                        error=f"HTTP {stripe_status}",
                    )
            except Exception as exc:
                return ProxyHealthResult(False, **base, failed_stage="Stripe", error=str(exc))

            return ProxyHealthResult(True, **base, chatgpt_status=chatgpt_status, stripe_status=stripe_status)

    client = session
    if hasattr(client, "trust_env"):
        client.trust_env = False
    if normalized:
        client.proxies.update({"http": normalized, "https": normalized})
    try:
        base = _detect_proxy_location(client, timeout)
    except Exception as exc:
        expected_country = str(expected_country or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", expected_country):
            return ProxyHealthResult(False, failed_stage="出口", error=str(exc))
        # For provider credentials with an explicit region selector, geo lookup
        # is advisory. ChatGPT and Stripe connectivity below remain mandatory.
        base = {
            "ip": "",
            "country": expected_country,
            "region": "",
            "city": "",
            "timezone": "",
            "org": "country-source=provider-selector",
        }

    try:
        response = client.get(f"{CHATGPT_BASE_URL}/api/auth/csrf", timeout=timeout)
        chatgpt_status = int(response.status_code)
        if chatgpt_status not in (200, 403):
            return ProxyHealthResult(False, **base, chatgpt_status=chatgpt_status, failed_stage="ChatGPT", error=f"HTTP {chatgpt_status}")
    except Exception as exc:
        return ProxyHealthResult(False, **base, failed_stage="ChatGPT", error=str(exc))

    if not check_stripe:
        return ProxyHealthResult(True, **base, chatgpt_status=chatgpt_status)

    try:
        response = client.get("https://api.stripe.com/v1/payment_pages/__connectivity_check__", timeout=timeout)
        stripe_status = int(response.status_code)
        if stripe_status == 407 or stripe_status == 429 or stripe_status >= 500:
            return ProxyHealthResult(
                False,
                **base,
                chatgpt_status=chatgpt_status,
                stripe_status=stripe_status,
                failed_stage="Stripe",
                error=f"HTTP {stripe_status}",
            )
    except Exception as exc:
        return ProxyHealthResult(False, **base, chatgpt_status=chatgpt_status, failed_stage="Stripe", error=str(exc))

    return ProxyHealthResult(True, **base, chatgpt_status=chatgpt_status, stripe_status=stripe_status)










def fetch_provider_api_proxies(api_url: str, region: str, duration: int, num: int = 1, session=None) -> list[str]:
    """Fetch and parse one provider API response, preserving all candidates."""
    url = provider_api_request_url(api_url, region, duration, num=num)
    close_client = False
    if session is None:
        client = requests.Session()
        client.trust_env = False
        close_client = True
    else:
        client = session
    try:
        response = client.get(url, timeout=PAY_LONG_LINK_TIMEOUT)
    finally:
        if close_client:
            client.close()
    text = str(getattr(response, "text", "") or "")
    if int(getattr(response, "status_code", 0) or 0) >= 400:
        raise RuntimeError(f"代理API请求失败: HTTP {response.status_code} {text[:200]}")
    payload = None
    try:
        payload = response.json()
    except Exception:
        payload = text
    proxies = parse_provider_api_proxies(payload)
    if not proxies:
        raise RuntimeError(f"代理API未返回可用 ip:port: {text[:200]}")
    return proxies


def fetch_provider_api_proxy(api_url: str, region: str, duration: int, session=None) -> str:
    return fetch_provider_api_proxies(api_url, region, duration, num=1, session=session)[0]


@dataclasses.dataclass(frozen=True)
class ProxyProviderConfig:
    enabled: bool = False
    username: str = ""
    password: str = ""
    endpoint: str = ""
    duration: int = 5
    regions_text: str = "JP"
    api_url: str = ""

    @property
    def regions(self) -> tuple[str, ...]:
        return parse_provider_regions(self.regions_text)

    def validated(self) -> "ProxyProviderConfig":
        if not self.enabled:
            return self
        api_url = str(self.api_url or "").strip()
        duration = int(self.duration)
        if duration < 1 or duration > 120:
            raise ValueError("t 必须在 1–120 之间")
        self.regions
        if api_url:
            parsed_api = urlsplit(api_url)
            if parsed_api.scheme not in {"http", "https"} or not parsed_api.netloc:
                raise ValueError("API链接必须是 http(s) URL")
            return self
        username = str(self.username or "").strip()
        password = str(self.password or "")
        endpoint = str(self.endpoint or "").strip()
        if not username:
            raise ValueError("用户名不能为空")
        if not password:
            raise ValueError("密码不能为空")
        parsed = urlsplit(endpoint if "://" in endpoint else f"http://{endpoint}")
        if not parsed.hostname or parsed.port is None:
            raise ValueError("主机端口格式应为 hostname:port")
        if parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise ValueError("主机端口不能包含凭据、路径或参数")
        return self

    def build_proxy_url(self, region: str, sid: str | None = None) -> str:
        self.validated()
        region = str(region or "").strip().upper()
        if region not in self.regions:
            raise ValueError(f"region 未配置: {region}")
        if str(self.api_url or "").strip():
            return fetch_provider_api_proxy(self.api_url, region, int(self.duration))
        sid = str(sid or random_provider_sid())
        if not re.fullmatch(r"[A-Za-z0-9]{8}", sid):
            raise ValueError("sid 必须是 8 位字母或数字")
        endpoint_text = str(self.endpoint or "").strip()
        explicit_scheme = "socks5h" if "://" not in endpoint_text else urlsplit(endpoint_text).scheme
        parsed = urlsplit(endpoint_text if "://" in endpoint_text else f"socks5h://{endpoint_text}")
        host = parsed.hostname or ""
        host_text = f"[{host}]" if ":" in host and not host.startswith("[") else host
        username = quote(str(self.username).strip(), safe="")
        password = quote(str(self.password), safe="")
        scheme = explicit_scheme or "socks5h"
        return f"{scheme}://{username}-region-{region}-sid-{sid}-t-{int(self.duration)}:{password}@{host_text}:{parsed.port}"

    def state_dict(self) -> dict:
        return {
            "enabled": bool(self.enabled),
            "username": self.username,
            "password": self.password,
            "endpoint": self.endpoint,
            "duration": int(self.duration),
            "regions": self.regions_text,
            "api_url": self.api_url,
        }

    @classmethod
    def from_state(cls, value) -> "ProxyProviderConfig":
        data = value if isinstance(value, dict) else {}
        try:
            duration = int(data.get("duration") or 5)
        except Exception:
            duration = 5
        endpoint = str(data.get("endpoint") or "").strip()
        endpoint = CLIPROXY_LEGACY_PORT_ENDPOINTS.get(endpoint, endpoint)
        return cls(
            enabled=bool(data.get("enabled")),
            username=str(data.get("username") or ""),
            password=str(data.get("password") or ""),
            endpoint=endpoint,
            duration=min(120, max(1, duration)),
            regions_text=str(data.get("regions") or "JP"),
            api_url=str(data.get("api_url") or ""),
        )


from adapters.proxy_chain_server import ProxyChainServer, ProxyChainStageError  # noqa: E402,F401
