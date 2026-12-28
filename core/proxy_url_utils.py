from __future__ import annotations

"""proxy_core 的纯代理工具函数（无网络、无状态）。
从 proxy_core.py 拆出以减小体积；proxy_core 通过 re-export 保持向后兼容，所有现有调用方无需改动。"""

import re
import secrets
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit


def parse_provider_regions(value: str) -> tuple[str, ...]:
    regions = []
    seen = set()
    for raw in re.split(r"[\s,，;；]+", str(value or "").strip()):
        if not raw:
            continue
        region = raw.upper()
        if not re.fullmatch(r"[A-Z]{2}", region):
            raise ValueError(f"国家代码必须是两位字母: {raw}")
        if region not in seen:
            seen.add(region)
            regions.append(region)
    if not regions:
        raise ValueError("至少填写一个 region 国家代码")
    return tuple(regions)


def provider_api_request_url(api_url: str, region: str, duration: int, num: int = 1) -> str:
    original = str(api_url or "").strip()
    if not original:
        raise ValueError("API链接不能为空")
    region = str(region or "").strip().upper()
    duration = min(120, max(1, int(duration or 1)))
    num = max(1, int(num or 1))
    text = (
        original
        .replace("{region}", region)
        .replace("{REGION}", region)
        .replace("{time}", str(duration))
        .replace("{duration}", str(duration))
        .replace("{num}", str(num))
    )
    parsed = urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("API链接必须是 http(s) URL")

    items = parse_qsl(parsed.query, keep_blank_values=True)

    def set_query_param(name: str, value: str) -> None:
        lowered = name.lower()
        for index, (key, _old_value) in enumerate(items):
            if key.lower() == lowered:
                items[index] = (key, value)
                return
        items.append((name, value))

    set_query_param("region", region)
    set_query_param("num", str(num))
    set_query_param("time", str(duration))
    if any(key.lower() == "format" for key, _value in items):
        set_query_param("format", "n")
    if any(key.lower() == "type" for key, _value in items):
        set_query_param("type", "txt")
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(items), parsed.fragment))


def _provider_api_strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        result = []
        for item in value:
            result.extend(_provider_api_strings(item))
        return result
    if isinstance(value, dict):
        result = []
        for item in value.values():
            result.extend(_provider_api_strings(item))
        return result
    return []


def parse_provider_api_proxies(value) -> list[str]:
    strings = _provider_api_strings(value)
    proxies = []
    seen = set()
    for text in strings:
        for raw in re.split(r"[\s,，;；]+", str(text or "")):
            candidate = raw.strip().strip("\"'")
            if not candidate or ":" not in candidate:
                continue
            proxy_url = normalize_proxy_url(candidate)
            parsed = urlsplit(proxy_url)
            if not parsed.hostname or parsed.port is None:
                continue
            if proxy_url not in seen:
                seen.add(proxy_url)
                proxies.append(proxy_url)
    return proxies


def random_provider_sid() -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def proxy_region_selector(value: str) -> str:
    """Return the two-letter country selected in a provider username."""
    proxy_url = normalize_proxy_url(value)
    if not proxy_url:
        return ""
    username = unquote(urlsplit(proxy_url).username or "")
    match = re.search(r"(?:^|-)region-([A-Za-z]{2})(?:-|$)", username, re.IGNORECASE)
    return match.group(1).upper() if match else ""


def ensure_sticky_region_proxy(value: str, duration: int = 10, sid: str | None = None) -> str:
    """Turn a region-account traffic proxy into one stable per-job session.

    Explicitly sticky URLs are preserved. Non-region proxies are returned after
    ordinary normalization, so this helper is safe at the MoMo engine boundary.
    """
    proxy_url = normalize_proxy_url(value)
    if not proxy_url:
        return ""
    parsed = urlsplit(proxy_url)
    username = unquote(parsed.username or "")
    if not username or not re.search(r"(?:^|-)region-[A-Za-z]{2}(?:-|$)", username, re.IGNORECASE):
        return proxy_url
    if re.search(r"(?:^|-)sid-[A-Za-z0-9]+(?:-|$)", username, re.IGNORECASE):
        return proxy_url

    session_id = str(sid or random_provider_sid()).strip()
    if not re.fullmatch(r"[A-Za-z0-9]{8,32}", session_id):
        raise ValueError("sticky sid must contain 8-32 letters or digits")
    minutes = min(120, max(1, int(duration or 10)))
    sticky_username = f"{username}-sid-{session_id}-t-{minutes}"
    password = unquote(parsed.password or "")
    host = parsed.hostname or ""
    host_text = f"[{host}]" if ":" in host and not host.startswith("[") else host
    port_text = f":{parsed.port}" if parsed.port is not None else ""
    auth = quote(sticky_username, safe="")
    if parsed.password is not None:
        auth += f":{quote(password, safe='')}"
    netloc = f"{auth}@{host_text}{port_text}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def proxy_with_region(value: str, region: str) -> str:
    """Rewrite only the provider country/region selector and preserve sticky fields."""
    proxy_url = normalize_proxy_url(value)
    if not proxy_url:
        return ""
    target = str(region or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", target):
        raise ValueError("proxy region must be a two-letter country code")
    parsed = urlsplit(proxy_url)
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    selector = re.compile(
        r"(?i)(?P<name>country|region)(?P<separator>[-_=])(?P<value>[a-z]{2}(?:,[a-z]{2})*)"
    )
    replacements = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal replacements
        replacements += 1
        current = match.group("value")
        region_value = target if current.isupper() else target.lower()
        return f"{match.group('name')}{match.group('separator')}{region_value}"

    username = selector.sub(replace, username)
    password = selector.sub(replace, password)
    if not replacements:
        raise ValueError("proxy does not contain a country/region selector")
    host = parsed.hostname or ""
    host_text = f"[{host}]" if ":" in host and not host.startswith("[") else host
    port_text = f":{parsed.port}" if parsed.port is not None else ""
    auth = quote(username, safe="")
    if parsed.password is not None:
        auth += f":{quote(password, safe='')}"
    return urlunsplit((parsed.scheme, f"{auth}@{host_text}{port_text}", parsed.path, parsed.query, parsed.fragment))


def proxy_exit_country(proxy_exit: str) -> str:
    match = re.search(r"(?:^|\s)([A-Z]{2})(?:/|\s|$)", str(proxy_exit or "").upper())
    return match.group(1) if match else ""


def normalize_proxy_url(value: str, default_scheme: str = "http") -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" not in text:
        # 兼容常见代理商四段格式：host:port:username:password，以及
        # username:password:host:port。统一转换为 URL 标准格式，确保
        # country/region/sid 等选择器位于可解析的认证信息中。
        if text.count("@") == 1:
            # 兼容反向写法：host:port@username:password。
            left, right = text.split("@", 1)
            left_parts = left.split(":")
            right_parts = right.split(":")
            if len(left_parts) == 2 and left_parts[1].isdigit() and len(right_parts) >= 2:
                text = f"{right}@{left}"
        if "@" not in text:
            parts = text.split(":")
            if len(parts) == 4:
                first, second, third, fourth = parts
                if second.isdigit() and first and third:
                    text = f"{third}:{fourth}@{first}:{second}"
                elif fourth.isdigit() and first and third:
                    text = f"{first}:{second}@{third}:{fourth}"
        # Traffic 套餐把地区选择器编码在 username 中，官方接入协议为
        # SOCKS5。显式 scheme 始终优先；四段粘贴格式则据 region-XX
        # 选择器自动切为 socks5h，避免把 SOCKS 网关误作 HTTP CONNECT。
        auth_text = text.rsplit("@", 1)[0]
        username = auth_text.split(":", 1)[0]
        inferred_scheme = (
            "socks5h"
            if default_scheme == "http"
            and re.search(r"(?:^|-)region-[A-Za-z]{2}(?:-|$)", username, re.IGNORECASE)
            else default_scheme
        )
        text = f"{inferred_scheme}://{text}"
    return text


def format_proxy_chain_label(local_proxy: str = "", dynamic_proxy: str = "") -> str:
    local_text = _mask_proxy_label(local_proxy)
    dynamic_text = _mask_proxy_label(dynamic_proxy)
    return f"本地={local_text:<30} -> 动态={dynamic_text}"


def _mask_proxy_label(proxy_url: str) -> str:
    text = str(proxy_url or "").strip()
    if not text:
        return "直连"
    try:
        parsed = urlsplit(text if "://" in text else f"http://{text}")
        if parsed.hostname and parsed.port:
            scheme = parsed.scheme or "http"
            auth = "***:***@" if parsed.username or parsed.password else ""
            return f"{scheme}://{auth}{parsed.hostname}:{parsed.port}"
    except Exception:
        pass
    parts = text.split(":", 3)
    if len(parts) == 4 and parts[1].isdigit():
        return f"{parts[0]}:{parts[1]}:***:***"
    return text


def _proxy_exit_failed_text(proxy_exit: str) -> bool:
    return str(proxy_exit or "").strip().startswith("检测失败")
