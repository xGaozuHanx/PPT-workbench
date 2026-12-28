"""Unified protocol HTTP backend seam: ``curl_cffi`` (default) or ``wreq``.

By default every protocol stage continues to use ``curl_cffi`` with zero
behavioral drift from the production baseline.  When an operator explicitly
selects ``wreq`` in Admin System Settings (``protocol_http_client="wreq"``),
this module builds a ``requests``/``curl_cffi``-compatible ``WreqSession``
backed by ``wreq.blocking.Client`` with full header merging, write-through
cookie jar, redirect policy, form/JSON body support, and explicit proxy
routing.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from http.client import responses as http_responses
import importlib.metadata
import importlib.util
import re
from typing import Any
from urllib.parse import urlencode

try:
    from curl_cffi import requests as curl_requests
except Exception:  # pragma: no cover
    curl_requests = None

try:
    import requests as plain_requests
except Exception:  # pragma: no cover
    plain_requests = None


BACKENDS: tuple[str, ...] = ("curl_cffi", "wreq")
DEFAULT_BACKEND = "curl_cffi"

# Curated modern desktop browser presets shown in the Admin UI emergency override dropdown.
# Filtered dynamically against what is actually installed in the active backend.
_CURATED_CURL_ORDER: tuple[str, ...] = (
    "chrome146",
    "chrome145",
    "chrome142",
    "chrome136",
    "chrome131",
    "firefox147",
    "firefox144",
    "firefox135",
    "safari260",
    "safari184",
    "safari180",
    "edge101",
)

_CURATED_WREQ_ORDER: tuple[str, ...] = (
    "chrome154",
    "chrome150",
    "chrome146",
    "chrome145",
    "chrome142",
    "chrome136",
    "firefox152",
    "firefox147",
    "firefox144",
    "firefox135",
    "safari26_4",
    "safari26",
    "safari18",
    "edge148",
    "edge146",
)

_WREQ_PROFILE_MAP_CACHE: tuple[Any, dict[str, str]] = (None, {})
_CURL_BROWSER_TYPE_CACHE: tuple[Any, frozenset[str]] = (None, frozenset())


class ProtocolBackendError(RuntimeError):
    """Raised when a requested protocol HTTP backend or preset cannot serve the call."""


def normalize_http_client(value: Any) -> str:
    raw = str(value or "").strip().lower()
    return raw if raw in BACKENDS else DEFAULT_BACKEND


def curl_cffi_version() -> str:
    if curl_requests is None:
        return ""
    try:
        return str(importlib.metadata.version("curl-cffi") or "")
    except Exception:
        try:
            import curl_cffi

            return str(getattr(curl_cffi, "__version__", "") or "")
        except Exception:
            return ""


def wreq_module() -> Any:
    if importlib.util.find_spec("wreq") is None:
        return None
    try:
        import wreq

        return wreq
    except Exception:  # pragma: no cover
        return None


def wreq_version() -> str:
    if wreq_module() is None:
        return ""
    try:
        return str(importlib.metadata.version("wreq") or "")
    except Exception:
        return ""


def wreq_client_class() -> Any:
    mod = wreq_module()
    if mod is None:
        return None
    try:
        from wreq import blocking

        return getattr(blocking, "Client", None)
    except Exception:  # pragma: no cover
        return None


def installed_curl_impersonates() -> frozenset[str]:
    global _CURL_BROWSER_TYPE_CACHE
    try:
        from curl_cffi.requests.impersonate import BrowserType

        cached_enum, cached_vals = _CURL_BROWSER_TYPE_CACHE
        if cached_enum is BrowserType:
            return cached_vals
        vals = frozenset(str(item.value).strip().lower() for item in BrowserType)
        _CURL_BROWSER_TYPE_CACHE = (BrowserType, vals)
        return vals
    except Exception:
        return frozenset()


def wreq_profile_map() -> dict[str, str]:
    global _WREQ_PROFILE_MAP_CACHE
    mod = wreq_module()
    if mod is None:
        return {}
    profile_cls = getattr(mod, "Profile", None)
    if profile_cls is None:
        return {}
    cached_cls, cached_map = _WREQ_PROFILE_MAP_CACHE
    if cached_cls is profile_cls:
        return dict(cached_map)
    mapping = {
        name.lower(): name
        for name in dir(profile_cls)
        if not name.startswith("_")
    }
    _WREQ_PROFILE_MAP_CACHE = (profile_cls, mapping)
    return dict(mapping)


def _safari_wreq_candidates(token: str) -> tuple[str, ...]:
    is_ios = token.endswith("_ios")
    core = token.removesuffix("_ios") if is_ios else token
    prefix = "safariios" if is_ios else "safari"
    if "_" in core:
        major, _, minor = core.partition("_")
    elif len(core) > 2:
        major, minor = core[:2], core[2:]
    else:
        major, minor = core, ""
    if not major:
        return ()
    if minor and minor != "0":
        return (f"{prefix}{major}_{minor}",)
    if minor == "0":
        return (f"{prefix}{major}_0", f"{prefix}{major}")
    return (f"{prefix}{major}",)


def wreq_profile(impersonate: str) -> Any:
    """Resolve an impersonate string to an exact ``wreq.Profile`` member, or ``None``."""
    mod = wreq_module()
    mapping = wreq_profile_map()
    if mod is None or not mapping:
        return None
    name = str(impersonate or "").strip().lower()
    if not name:
        return None
    candidates: tuple[str, ...]
    if name.startswith("safari"):
        candidates = _safari_wreq_candidates(name.removeprefix("safari"))
    else:
        candidates = (name,)
    for cand in candidates:
        attr = mapping.get(cand)
        if attr:
            return getattr(mod.Profile, attr, None)
    return None


def installed_wreq_impersonates() -> frozenset[str]:
    return frozenset(wreq_profile_map().keys())


def supported_impersonations(backend: str = DEFAULT_BACKEND) -> frozenset[str]:
    engine = normalize_http_client(backend)
    if engine == "wreq":
        return installed_wreq_impersonates()
    return installed_curl_impersonates()


def is_impersonate_supported(impersonate: str, backend: str = DEFAULT_BACKEND) -> bool:
    name = str(impersonate or "").strip().lower()
    if not name:
        return False
    engine = normalize_http_client(backend)
    if engine == "wreq":
        return wreq_profile(name) is not None
    installed = installed_curl_impersonates()
    if installed:
        return name in installed
    return bool(re.fullmatch(r"(?:chrome|firefox|safari|edge)[0-9_]+", name))


def _format_impersonate_label(name: str) -> str:
    low = str(name or "").strip().lower()
    m = re.match(r"^(chrome|firefox|safari|edge)(\d+(?:_\d+)?)$", low)
    if not m:
        return name
    fam, ver = m.group(1), m.group(2)
    pretty = {"chrome": "Chrome", "firefox": "Firefox", "safari": "Safari", "edge": "Edge"}[fam]
    if fam == "safari" and "_" not in ver and len(ver) == 3:
        ver_display = f"{ver[:2]}.{ver[2:]}"
    else:
        ver_display = ver.replace("_", ".")
    return f"{pretty} {ver_display} ({low})"


def curated_impersonate_options(backend: str = DEFAULT_BACKEND) -> list[dict[str, str]]:
    engine = normalize_http_client(backend)
    order = _CURATED_WREQ_ORDER if engine == "wreq" else _CURATED_CURL_ORDER
    options: list[dict[str, str]] = []
    seen: set[str] = set()
    for name in order:
        if name in seen:
            continue
        if is_impersonate_supported(name, engine):
            seen.add(name)
            fam = re.match(r"^([a-z]+)", name)
            options.append(
                {
                    "value": name,
                    "label": _format_impersonate_label(name),
                    "family": fam.group(1) if fam else "other",
                }
            )
    return options


def protocol_runtime_capabilities() -> dict[str, Any]:
    """Expose installed protocol HTTP backends and supported impersonate presets for Admin UI."""
    curl_ok = curl_requests is not None
    wreq_ok = wreq_module() is not None and wreq_client_class() is not None
    return {
        "default_backend": DEFAULT_BACKEND,
        "backends": {
            "curl_cffi": {
                "installed": curl_ok,
                "version": curl_cffi_version() if curl_ok else "",
                "impersonates": curated_impersonate_options("curl_cffi") if curl_ok else [],
            },
            "wreq": {
                "installed": wreq_ok,
                "version": wreq_version() if wreq_ok else "",
                "impersonates": curated_impersonate_options("wreq") if wreq_ok else [],
            },
        },
    }


def is_chromium_impersonate(impersonate: str, ua: str = "") -> bool:
    """Return True only when both TLS target and UA indicate a Chromium-family browser."""
    tls_low = str(impersonate or "").strip().lower()
    ua_low = str(ua or "").strip().lower()
    if "firefox" in tls_low or "safari" in tls_low:
        return False
    if "firefox/" in ua_low:
        return False
    if "safari/" in ua_low and "chrome/" not in ua_low and "chromium/" not in ua_low and "edg/" not in ua_low:
        return False
    return True


def _mirror_cookie(native: Any, module: Any, cookie: Any) -> None:
    domain = str(getattr(cookie, "domain", "") or "").strip()
    if not domain:
        return
    path = str(getattr(cookie, "path", "") or "/")
    secure = bool(getattr(cookie, "secure", False))
    origin = f"{'https' if secure else 'http'}://{domain.lstrip('.')}{path}"
    try:
        native.add(
            module.Cookie(
                cookie.name,
                str(cookie.value),
                domain=domain,
                path=path,
                secure=secure,
            ),
            origin,
        )
    except Exception:
        return


class _WriteThroughJar:
    """``RequestsCookieJar`` whose ``set_cookie`` mirrors writes into ``wreq.Jar``."""

    def __new__(cls, native: Any, module: Any) -> Any:
        from requests.cookies import RequestsCookieJar

        class _Jar(RequestsCookieJar):
            def set_cookie(self, cookie: Any) -> None:  # noqa: N802
                RequestsCookieJar.set_cookie(self, cookie)
                _mirror_cookie(native, module, cookie)

        return _Jar()


class WreqCookies:
    """``session.cookies`` facade over a native ``wreq.Jar`` compatible with ``curl_cffi`` callers."""

    def __init__(self, native: Any, module: Any) -> None:
        self.native = native
        self._wreq = module

    def set(
        self,
        name: str,
        value: str,
        domain: str = "",
        path: str = "/",
        secure: bool = True,
    ) -> None:
        dom = str(domain or "").strip()
        if not dom:
            raise ValueError("wreq Cookie 必须指定 domain")
        clean_path = str(path or "/") or "/"
        origin = f"{'https' if secure else 'http'}://{dom.lstrip('.')}{clean_path}"
        self.native.add(
            self._wreq.Cookie(name, str(value), domain=dom, path=clean_path, secure=bool(secure)),
            origin,
        )

    def get(self, name: str, default: Any = None, domain: Any = None, path: Any = None) -> Any:
        return self.jar.get(name, default, domain=domain, path=path)

    def get_dict(self, domain: str | None = None, path: str | None = None) -> dict[str, str]:
        return self.jar.get_dict(domain=domain, path=path)

    @property
    def jar(self) -> Any:
        from requests.cookies import RequestsCookieJar

        # Return an isolated write-through snapshot jar per access so concurrent iteration
        # and historical resp.cookies are never clobbered by subsequent requests.
        jar = _WriteThroughJar(self.native, self._wreq)
        for item in self._snapshot():
            RequestsCookieJar.set_cookie(jar, item)
        return jar

    def __iter__(self):
        return iter(self.jar)

    def _snapshot(self) -> list[Any]:
        from requests.cookies import create_cookie

        items = []
        for cookie in self.native.get_all():
            item = create_cookie(
                cookie.name,
                cookie.value,
                domain=cookie.domain or "",
                path=cookie.path or "/",
                secure=bool(cookie.secure),
                rest={"HttpOnly": None} if getattr(cookie, "http_only", False) else {},
            )
            if not cookie.domain:
                item.domain_specified = False
            items.append(item)
        return items

    def clear(self) -> None:
        self.native.clear()


def _scheme_of(url: str) -> str:
    return url.split(":", 1)[0].lower() if "://" in url else "https"


def _wreq_method(module: Any, method: str) -> Any:
    try:
        return getattr(module.Method, str(method).upper())
    except AttributeError as exc:
        raise TypeError(f"wreq backend 不支持请求方法: {method}") from exc


def _translate_wreq_response(session: WreqSession, raw: Any) -> Any:
    from requests import Response
    from requests.structures import CaseInsensitiveDict
    from requests.utils import get_encoding_from_headers

    resp = Response()
    resp.status_code = raw.status.as_int()
    resp.reason = http_responses.get(resp.status_code, "")
    resp.url = str(raw.url)
    raw_header_pairs: list[tuple[str, str]] = [
        (bytes(k).decode("ascii", errors="replace"), bytes(v).decode("latin-1", errors="replace"))
        for k, v in raw.headers
    ]
    headers_dict: Any = CaseInsensitiveDict()
    for hk, hv in raw_header_pairs:
        if hk in headers_dict:
            headers_dict[hk] = f"{headers_dict[hk]}, {hv}"
        else:
            headers_dict[hk] = hv
    resp.headers = headers_dict
    resp._raw_headers_list = raw_header_pairs
    resp._content = bytes(raw.bytes())
    resp._content_consumed = True
    resp.encoding = get_encoding_from_headers(resp.headers)
    resp.cookies = session.cookies.jar
    resp.elapsed = timedelta(0.0)
    return resp


class WreqSession:
    """``requests``/``curl_cffi``-shaped blocking session backed by ``wreq.blocking.Client``."""

    _protocol_backend = "wreq"

    def __init__(self, *, impersonate: str = "chrome146", proxy: str = "") -> None:
        from requests.structures import CaseInsensitiveDict

        mod = wreq_module()
        client_cls = wreq_client_class()
        if mod is None or client_cls is None:
            raise ProtocolBackendError("wreq 未安装，无法启用 wreq 协议引擎")
        requested = str(impersonate or "chrome146").strip().lower() or "chrome146"
        profile = wreq_profile(requested)
        if profile is None:
            raise ProtocolBackendError(f"wreq 不支持浏览器预设：{requested}")

        self._module = mod
        self.impersonate = requested
        self._jar = mod.Jar()
        self._client: Any = client_cls(
            emulation=profile,
            cookie_provider=self._jar,
            default_headers=False,
            no_proxy=True,
        )
        self.cookies = WreqCookies(self._jar, mod)
        self.headers: Any = CaseInsensitiveDict()
        self.proxies: dict[str, str] = {"http": proxy, "https": proxy} if proxy else {}
        self.trust_env = False
        self.timeout = 30.0

    def _merge_headers(self, request_headers: Any) -> dict[str, str]:
        from requests.structures import CaseInsensitiveDict

        merged: Any = CaseInsensitiveDict()
        for k, v in dict(self.headers or {}).items():
            if v is not None:
                merged[str(k)] = str(v)
        if isinstance(request_headers, Mapping):
            for k, v in request_headers.items():
                key = str(k)
                if v is None:
                    merged.pop(key, None)
                else:
                    merged[key] = str(v)
        return {str(k): str(v) for k, v in merged.items()}

    def _build_options(self, url: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        mod = self._module
        options: dict[str, Any] = {}
        if "impersonate" in kwargs:
            req_imp = str(kwargs.pop("impersonate") or "").strip().lower()
            if req_imp and req_imp != self.impersonate.lower():
                raise ProtocolBackendError(
                    f"wreq 会话预设不一致：{req_imp} != {self.impersonate}"
                )

        merged_headers = self._merge_headers(kwargs.pop("headers", None))

        if "json" in kwargs:
            options["json"] = kwargs.pop("json")
        if "cookies" in kwargs:
            raw_cookies = kwargs.pop("cookies")
            if isinstance(raw_cookies, Mapping):
                options["cookies"] = {str(k): str(v) for k, v in raw_cookies.items()}
        if "params" in kwargs:
            raw_params = kwargs.pop("params")
            if raw_params is not None:
                options["query"] = raw_params
        if "data" in kwargs:
            data = kwargs.pop("data")
            if data is not None:
                if isinstance(data, Mapping):
                    options["form"] = [(str(k), str(v)) for k, v in data.items()]
                elif isinstance(data, (list, tuple)):
                    # Stripe payloads frequently carry repeated keys like `line_items[0][...]`
                    # as list[tuple[str, str]]; urlencoding into body preserves exact order & duplicates.
                    options["body"] = urlencode(data, doseq=True)
                    has_ct = any(k.lower() == "content-type" for k in merged_headers)
                    if not has_ct:
                        merged_headers["Content-Type"] = "application/x-www-form-urlencoded"
                else:
                    options["body"] = data

        if merged_headers:
            options["headers"] = merged_headers

        timeout = float(self.timeout)
        connect_timeout: float | None = None
        if "timeout" in kwargs:
            raw_timeout = kwargs.pop("timeout")
            if isinstance(raw_timeout, (tuple, list)) and len(raw_timeout) >= 2:
                try:
                    connect_timeout = max(1.0, float(raw_timeout[0]))
                    timeout = max(connect_timeout, float(raw_timeout[1]))
                except (TypeError, ValueError):
                    connect_timeout = None
                    timeout = float(self.timeout)
            elif raw_timeout is not None:
                try:
                    timeout = max(1.0, float(raw_timeout))
                except (TypeError, ValueError):
                    timeout = float(self.timeout)
        options["timeout"] = timedelta(seconds=timeout)
        if connect_timeout is not None and connect_timeout < timeout:
            options["read_timeout"] = timedelta(seconds=timeout)

        allow_redirects = bool(kwargs.pop("allow_redirects", True))
        options["redirect"] = (
            mod.redirect.Policy.limited(30) if allow_redirects else mod.redirect.Policy.none()
        )

        proxies = kwargs.pop("proxies", None) or self.proxies
        if isinstance(proxies, Mapping):
            proxy_url = str(proxies.get(_scheme_of(url)) or proxies.get("all") or "").strip()
            if proxy_url:
                options["proxy"] = mod.Proxy.all(proxy_url)

        if kwargs:
            raise TypeError(f"wreq backend 不支持请求参数: {', '.join(sorted(kwargs))}")
        return options

    def request(self, method: str, url: str, **kwargs: Any) -> Any:
        client = self._client
        if client is None:
            raise ProtocolBackendError("wreq 会话已关闭")
        options = self._build_options(url, dict(kwargs))
        try:
            with client.request(_wreq_method(self._module, method), url, **options) as raw:
                return _translate_wreq_response(self, raw)
        except self._module.TimeoutError as exc:
            from requests import exceptions

            raise exceptions.Timeout(str(exc)) from exc
        except (
            self._module.ProxyConnectionError,
            self._module.ConnectionError,
            self._module.ConnectionResetError,
            self._module.TlsError,
            self._module.RequestError,
        ) as exc:
            from requests import exceptions

            raise exceptions.ConnectionError(str(exc)) from exc

    def get(self, url: str, **kwargs: Any) -> Any:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Any:
        return self.request("POST", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> Any:
        return self.request("PATCH", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> Any:
        return self.request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> Any:
        return self.request("DELETE", url, **kwargs)

    def close(self) -> None:
        client, self._client = getattr(self, "_client", None), None
        if client is not None:
            try:
                client.__exit__(None, None, None)
            except Exception:
                pass


def create_protocol_session(
    impersonate: str = "chrome146",
    *,
    proxy: str = "",
    http_client: str = DEFAULT_BACKEND,
) -> Any:
    """Instantiate a protocol HTTP session on the requested engine (``curl_cffi`` or ``wreq``).

    When ``http_client="curl_cffi"`` (the default), this returns a native
    ``curl_cffi.requests.Session(impersonate=...)`` with zero wrapper overhead.
    """
    engine = normalize_http_client(http_client)
    target = str(impersonate or "chrome146").strip().lower() or "chrome146"
    if engine == "wreq":
        session = WreqSession(impersonate=target, proxy=proxy)
        return session

    if curl_requests is not None:
        try:
            session = curl_requests.Session(impersonate=target)
        except Exception:
            session = curl_requests.Session(impersonate="chrome146")
    elif plain_requests is not None:
        session = plain_requests.Session()
    else:
        raise ProtocolBackendError("缺少 HTTP 依赖：请安装 curl_cffi")

    if hasattr(session, "trust_env"):
        session.trust_env = False
    if proxy:
        session.proxies = {"http": proxy, "https": proxy}
    return session


__all__ = [
    "BACKENDS",
    "DEFAULT_BACKEND",
    "ProtocolBackendError",
    "WreqCookies",
    "WreqSession",
    "create_protocol_session",
    "curated_impersonate_options",
    "curl_cffi_version",
    "installed_curl_impersonates",
    "installed_wreq_impersonates",
    "is_chromium_impersonate",
    "is_impersonate_supported",
    "normalize_http_client",
    "protocol_runtime_capabilities",
    "supported_impersonations",
    "wreq_client_class",
    "wreq_module",
    "wreq_profile",
    "wreq_profile_map",
    "wreq_version",
]
