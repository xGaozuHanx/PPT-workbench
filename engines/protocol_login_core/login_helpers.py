"""协议登录基础辅助模块：常量、异常、TOTP、JWT/Session 解析、HTTP 会话、Cookie 与 URL 解析。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import struct
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlparse

from .fingerprint_store import chromium_client_hint_headers
from .http_backend import (
    DEFAULT_BACKEND,
    create_protocol_session,
    is_impersonate_supported,
    normalize_http_client,
)
from .register_profile import (
    _TLS_CHROME_AVAILABLE,
    _TLS_CHROME_SPECIAL,
    _TLS_FIREFOX_AVAILABLE,
)

try:
    from curl_cffi import requests as curl_requests
except Exception:  # pragma: no cover
    curl_requests = None

AUTH = "https://auth.openai.com"
CHATGPT = "https://chatgpt.com"
TIMEOUT = 60.0
DEFAULT_STEP_TIMEOUT = 30.0
DEFAULT_LOGIN_RETRY_COUNT = 2
MAX_HOPS = 15
_LANG = "en-US,en;q=0.9"
_SESSION_COOKIE = "__Secure-next-auth.session-token"

_PASSKEY_CLIENT_CAPABILITIES = "11111"
_CC_CAPS = "login_methods"
_SESSION_ID_RE = re.compile(r"\bus_[A-Za-z0-9]{16,}\b")
_WORKSPACE_FIELD_RE = re.compile(r'"(?:workspace_id|workspaceId)"\s*:\s*"([^"\s]+)"')
_WORKSPACES_FIRST_RE = re.compile(r'"workspaces"\s*:\s*\[\s*\{[^\}]{0,600}?"id"\s*:\s*"([^"\s]+)"', re.DOTALL)
_WORKSPACES_STREAM_RE = re.compile(r'workspaces".{0,1600}?"id","([0-9a-fA-F-]{36})"', re.DOTALL)

Trace = Callable[[str], None]


def _pl_attr(name: str, default: Any) -> Any:
    """Resolve an attribute from the protocol_login facade so test monkeypatches always take effect."""
    mod = sys.modules.get("engines.protocol_login_core.protocol_login")
    if mod is not None:
        return getattr(mod, name, default)
    return default


class ProtocolLoginError(RuntimeError):
    """协议登录失败。消息可直接展示给用户，不含敏感材料。"""


class ProtocolLoginCancelled(ProtocolLoginError):
    """协议登录被用户手动停止。"""


def _redact(text: str, *secrets: str) -> str:
    """把账号材料从任意消息里抹掉，保证异常信息可以直接展示 / 落日志。"""
    out = str(text or "")
    for secret in secrets:
        value = str(secret or "")
        if not value:
            continue
        out = out.replace(value, "***")
        encoded = quote(value, safe="")
        if encoded and encoded != value:
            out = out.replace(encoded, "***")
    return out


# --------------------------------------------------------------------------
# TOTP (RFC 6238) —— 自实现，不依赖 pyotp
# --------------------------------------------------------------------------
_B32_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def _b32_decode(secret: str) -> bytes:
    # 只去掉空白 / 连字符 / 尾部填充；其余非法字符必须报错，不能静默丢弃，
    # 否则密钥被悄悄改写会生成"看起来正常"的错误验证码。
    cleaned = re.sub(r"[\s\-]", "", str(secret or "")).upper().rstrip("=")
    if not cleaned:
        raise ProtocolLoginError("2FA 密钥为空或格式不正确")
    bits = 0
    value = 0
    out = bytearray()
    for char in cleaned:
        idx = _B32_ALPHABET.find(char)
        if idx < 0:
            raise ProtocolLoginError("2FA 密钥包含非法字符（应为 Base32）")
        value = (value << 5) | idx
        bits += 5
        if bits >= 8:
            bits -= 8
            out.append((value >> bits) & 0xFF)
    if not out:
        raise ProtocolLoginError("2FA 密钥解码后为空")
    return bytes(out)


def totp_code(secret: str, *, digits: int = 6, period: int = 30, at: float | None = None) -> str:
    """按 RFC 6238 生成 TOTP 验证码。"""
    key = _b32_decode(secret)
    time_mod = _pl_attr("time", time)
    counter = int((time_mod.time() if at is None else at) // period)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10 ** digits)).zfill(digits)


def _totp_code(secret: str) -> str:
    """生成验证码；若临近过期则等待下一窗口，避免提交即失效。"""
    period = 30
    time_mod = _pl_attr("time", time)
    remaining = period - (int(time_mod.time()) % period)
    if remaining < 6:
        time_mod.sleep(remaining + 1)
    return _pl_attr("totp_code", totp_code)(secret)


# --------------------------------------------------------------------------
# 会话解析
# --------------------------------------------------------------------------
@dataclass
class SessionBundle:
    access_token: str
    session_token: str = ""
    device_id: str = ""
    cookies: dict[str, str] = field(default_factory=dict)


def _first_string(data: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def email_from_access_token(access_token: str) -> str:
    """从 AT 的 JWT 载荷里取邮箱，失败返回空串。"""
    token = (access_token or "").strip()
    parts = token.split(".")
    if len(parts) < 2:
        return ""
    payload = parts[1].replace("-", "+").replace("_", "/")
    payload += "=" * (-len(payload) % 4)
    try:
        data = json.loads(base64.b64decode(payload).decode("utf-8", "replace"))
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""

    def _ok(value: Any) -> str:
        text = str(value or "").strip()
        return text if "@" in text and "." in text.split("@")[-1] else ""

    found = _ok(data.get("email"))
    if found:
        return found
    for key in ("https://api.openai.com/profile", "https://api.openai.com/auth", "user"):
        holder = data.get(key)
        if isinstance(holder, dict):
            found = _ok(holder.get("email"))
            if found:
                return found
    return ""


def account_id_from_access_token(access_token: str) -> str:
    """从 AT 载荷取 chatgpt_account_id。"""
    parts = (access_token or "").strip().split(".")
    if len(parts) < 2:
        return ""
    payload = parts[1].replace("-", "+").replace("_", "/")
    payload += "=" * (-len(payload) % 4)
    try:
        data = json.loads(base64.b64decode(payload).decode("utf-8", "replace"))
    except Exception:
        return ""
    if not isinstance(data, dict):
        return ""
    auth = data.get("https://api.openai.com/auth")
    if isinstance(auth, dict):
        return str(auth.get("chatgpt_account_id") or "").strip()
    return ""


def parse_session_bundle(raw: str) -> SessionBundle:
    """把用户粘贴的 session 解析成 access token / session cookie / device id。"""
    text = (raw or "").strip()
    if not text:
        raise ValueError("session 为空")
    if text.lower().startswith("bearer "):
        text = text.split(None, 1)[1].strip()
    if text.startswith(f"{_SESSION_COOKIE}="):
        text = text.split("=", 1)[1].strip()

    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("session JSON 无法解析") from exc
        if isinstance(data, dict):
            token = _first_string(data, ("accessToken", "access_token", "token", "at"))
            session_token = _first_string(
                data, ("sessionToken", "session_token", _SESSION_COOKIE)
            )
            device_id = _first_string(data, ("oai-did", "oai_did", "deviceId", "device_id"))
            if not token:
                raise ValueError("JSON 中没有 accessToken")
            cookies: dict[str, str] = {}
            if session_token:
                cookies[_SESSION_COOKIE] = session_token
            if device_id:
                cookies["oai-did"] = device_id
            return SessionBundle(token, session_token, device_id, cookies)
        raise ValueError("session JSON 结构无效")

    parts = text.split(".")
    if text.startswith("eyJ") and len(parts) == 5:
        return SessionBundle(access_token="", session_token=text)
    return SessionBundle(access_token=text)


# --------------------------------------------------------------------------
# HTTP 会话
# --------------------------------------------------------------------------
def _lang_pair(fingerprint_profile: dict[str, str] | None) -> tuple[str, str]:
    """返回 (accept-language, oai-language)，与 session 里写死的值保持一致。"""
    raw = str((fingerprint_profile or {}).get("accept_language") or "").strip()
    if not raw:
        return _LANG, "en-US"
    primary = raw.split(",", 1)[0].split(";", 1)[0].strip() or "en-US"
    return raw, primary


_SUPPORTED_TLS_TARGETS: frozenset[str] = frozenset(
    [f"chrome{v}" for v in _TLS_CHROME_AVAILABLE]
    + list(_TLS_CHROME_SPECIAL.values())
    + [f"firefox{v}" for v in _TLS_FIREFOX_AVAILABLE]
    + ["edge101", "safari17_0", "safari18_0"]
)


def _select_tls_target(value: str, *, http_client: str = DEFAULT_BACKEND) -> str:
    """选择与当前协议引擎兼容的浏览器 TLS 指纹目标。"""
    candidate = str(value or "").strip().lower()
    if not candidate:
        return "chrome146"
    engine = normalize_http_client(http_client)
    is_supported = _pl_attr("is_impersonate_supported", is_impersonate_supported)
    if engine == "wreq":
        return candidate if is_supported(candidate, "wreq") else "chrome146"
    if candidate in _SUPPORTED_TLS_TARGETS or is_supported(candidate, "curl_cffi"):
        return candidate
    return "chrome146"


def create_login_session(
    proxy: str = "",
    *,
    device_id: str = "",
    fingerprint_profile: dict[str, str] | None = None,
    http_client: str = DEFAULT_BACKEND,
    high_entropy_hints: bool = False,
) -> Any:
    """创建协议登录用的 HTTP 会话（显式代理、不读环境变量，支持 curl_cffi / wreq）。"""
    del device_id
    engine = normalize_http_client(http_client)
    fp = dict(fingerprint_profile or {})
    # 必须与 team_payment.create_stripe_http_session / team_checkout 走同一个
    # TLS 目标选择器，否则同一账号在登录阶段与支付阶段的 JA3 会不一致。
    tls = _pl_attr("_select_tls_target", _select_tls_target)(
        str(fp.get("tls_impersonate") or ""), http_client=engine
    )
    if engine == "curl_cffi" and _pl_attr("curl_requests", curl_requests) is None:
        raise ProtocolLoginError("缺少 HTTP 依赖：请安装 curl_cffi")
    session = _pl_attr("create_protocol_session", create_protocol_session)(
        tls, proxy=proxy, http_client=engine
    )
    if hasattr(session, "trust_env"):
        session.trust_env = False
    if proxy:
        session.proxies = {"http": proxy, "https": proxy}

    ua = str(fp.get("ua") or "").strip() or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    headers = {
        "user-agent": ua,
        "accept-language": str(fp.get("accept_language") or _LANG),
    }
    # 2026-10 实测 HAR：chatgpt.com 与 auth.openai.com 均不发 Accept-CH，
    # 真实 Chrome 默认仅发送三个低熵 sec-ch-ua 头（高熵头默认关闭，仅受后台灰度开关控制），
    # Firefox / Safari 绝不发 sec-ch-ua*，且不在 auth.openai.com 上带 oai-device-id。
    headers.update(
        chromium_client_hint_headers(
            fp,
            tls_target=tls,
            ua=ua,
            high_entropy=bool(high_entropy_hints),
        )
    )
    session.headers.update(headers)
    return session


# --------------------------------------------------------------------------
# 传输重试与响应解析
# --------------------------------------------------------------------------
_TRANSIENT_TRANSPORT_MARKERS: tuple[str, ...] = (
    "tls connect error",
    "openssl_internal",
    "timed out",
    "timeout",
    "connection reset",
    "connection refused",
    "connection aborted",
    "failed to connect",
    "remote disconnected",
    "broken pipe",
    "unexpected eof",
    "proxy",
    "curl: (7)",
    "curl: (28)",
    "curl: (35)",
    "curl: (52)",
    "curl: (56)",
)


def _is_transient_transport_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(marker in text for marker in _TRANSIENT_TRANSPORT_MARKERS)


def _effective_timeout(step_timeout: float) -> tuple[float, float]:
    total = max(5.0, min(120.0, float(step_timeout or DEFAULT_STEP_TIMEOUT)))
    connect = min(10.0, total)
    return (connect, total)


def _get_with_retry(
    http: Any,
    url: str,
    *,
    headers: dict[str, str],
    allow_redirects: bool = True,
    timeout: float = DEFAULT_STEP_TIMEOUT,
    retries: int = DEFAULT_LOGIN_RETRY_COUNT,
) -> Any:
    """仅用于幂等 GET 导航/初始化的同 Session 短退避重试（绝不用于密码/2FA 提交）。"""
    max_attempts = 1 + max(0, min(5, int(retries)))
    eff_timeout = _effective_timeout(timeout)
    time_mod = _pl_attr("time", time)
    last_exc: Exception | None = None
    last_resp: Any = None
    for attempt in range(1, max_attempts + 1):
        req_headers = dict(headers)
        if attempt > 1:
            # 丢弃半开 keep-alive 连接但完整保留当前 Session Cookie Jar
            req_headers["connection"] = "close"
        try:
            resp = http.get(
                url,
                headers=req_headers,
                allow_redirects=allow_redirects,
                timeout=eff_timeout,
            )
            status = int(getattr(resp, "status_code", 0) or 0)
            if status in (0, 502, 503, 504) and attempt < max_attempts:
                last_resp = resp
                time_mod.sleep(min(2.5, 0.6 * (2 ** (attempt - 1))))
                continue
            return resp
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if not _is_transient_transport_error(exc) or attempt >= max_attempts:
                raise
            time_mod.sleep(min(2.5, 0.6 * (2 ** (attempt - 1))))
    if last_resp is not None:
        return last_resp
    assert last_exc is not None
    raise last_exc


def _json(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _page(data: dict[str, Any]) -> tuple[str, str]:
    page = data.get("page") if isinstance(data.get("page"), dict) else {}
    payload = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    kind = str(page.get("type") or "").strip().lower()
    raw_url = str(data.get("continue_url") or payload.get("url") or "").strip()
    auth_base = _pl_attr("AUTH", AUTH)
    if raw_url and not raw_url.startswith(("http://", "https://")):
        raw_url = urljoin(auth_base + "/", raw_url)
    return kind, raw_url


def _expect(resp: Any, step: str) -> None:
    status = int(getattr(resp, "status_code", 0) or 0)
    if status <= 0:
        raise ProtocolLoginError(f"{step} 失败：代理返回空响应 (HTTP 0)，连接被中断，请重试或换节点")
    if status >= 400:
        code = ""
        err = _json(resp).get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or "")
        elif isinstance(err, str):
            code = err
        suffix = f"（{code[:60]}）" if code else ""
        raise ProtocolLoginError(f"{step} 失败 HTTP {status}{suffix}")


def _api_headers(
    ua: str,
    referer: str,
    device_id: str = "",
    *,
    json_body: bool = True,
    lang: str = _LANG,
    origin: str = AUTH,
    target_path: str = "",
) -> dict[str, str]:
    del device_id
    # 实测 HAR 确认 auth.openai.com/api/accounts/* 与 NextAuth /api/auth/*
    # 不带 oai-device-id / oai-language（仅 chatgpt.com/backend-api/* 携带）。
    headers = {
        "accept": "application/json",
        "accept-language": lang or _LANG,
        "referer": referer,
        "origin": origin or AUTH,
        "user-agent": ua,
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
    }
    if target_path:
        headers["x-openai-target-path"] = target_path
        headers["x-openai-target-route"] = target_path
    if json_body:
        headers["content-type"] = "application/json"
    return headers


def _nav_headers(ua: str, referer: str, site: str, *, lang: str = _LANG) -> dict[str, str]:
    return {
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "accept-language": lang or _LANG,
        "referer": referer,
        "user-agent": ua,
        "sec-fetch-dest": "document",
        "sec-fetch-mode": "navigate",
        "sec-fetch-site": site,
        "sec-fetch-user": "?1",
        "upgrade-insecure-requests": "1",
    }


# --------------------------------------------------------------------------
# Cookie、Storage State 与 URL / Workspace 解析
# --------------------------------------------------------------------------
def _cookie(http: Any, name: str, *, domain_suffix: str = "") -> str:
    """读取指定 cookie，避免跨域名同名 cookie（如 oai-did）触发 CookieConflict 后错拿旧值。"""
    suffix = domain_suffix.strip().lower().lstrip(".")
    jar = getattr(http.cookies, "jar", None)
    if jar is not None:
        matched = ""
        fallback = ""
        for item in jar:
            if getattr(item, "name", "") != name:
                continue
            val = str(getattr(item, "value", "") or "")
            if not val:
                continue
            fallback = val
            if suffix:
                dom = str(getattr(item, "domain", "") or "").strip().lower().lstrip(".")
                if dom == suffix or dom.endswith("." + suffix):
                    matched = val
        if suffix:
            return matched
        if fallback:
            return fallback
    if suffix:
        return ""
    try:
        value = http.cookies.get(name, "")
        if value:
            return str(value)
    except Exception:
        pass
    return ""


def _read_session_cookies(http: Any) -> tuple[str, dict[str, str]]:
    """读取 chatgpt.com 的 NextAuth 会话 cookie，完整兼容单段与 .0/.1/... 分片 cookie。"""
    direct = (
        _cookie(http, _SESSION_COOKIE, domain_suffix="chatgpt.com")
        or _cookie(http, _SESSION_COOKIE)
    )
    if direct:
        return direct, {_SESSION_COOKIE: direct}

    chunks: list[tuple[int, str, str]] = []
    jar = getattr(http.cookies, "jar", None)
    if jar is not None:
        by_idx: dict[int, tuple[str, str, bool]] = {}
        prefix = f"{_SESSION_COOKIE}."
        for item in jar:
            cname = str(getattr(item, "name", "") or "")
            if not cname.startswith(prefix):
                continue
            idx_raw = cname[len(prefix) :]
            if not idx_raw.isdigit():
                continue
            val = str(getattr(item, "value", "") or "")
            if not val:
                continue
            dom = str(getattr(item, "domain", "") or "").strip().lower().lstrip(".")
            is_chatgpt = dom == "chatgpt.com" or dom.endswith(".chatgpt.com")
            idx = int(idx_raw)
            prev = by_idx.get(idx)
            if prev is None or (is_chatgpt and not prev[2]) or (is_chatgpt == prev[2]):
                by_idx[idx] = (cname, val, is_chatgpt)
        for idx in sorted(by_idx):
            cname, val, _ = by_idx[idx]
            chunks.append((idx, cname, val))
    else:
        for idx in range(16):
            cname = f"{_SESSION_COOKIE}.{idx}"
            val = _cookie(http, cname, domain_suffix="chatgpt.com") or _cookie(http, cname)
            if not val:
                break
            chunks.append((idx, cname, val))

    if not chunks:
        return "", {}
    assembled = "".join(val for _idx, _cname, val in chunks)
    cookie_map = {cname: val for _idx, cname, val in chunks}
    return assembled, cookie_map


def _has_session_cookie(http: Any) -> bool:
    """检查是否已拿到 chatgpt.com 的 NextAuth 会话 cookie（兼容分片 .0/.1/...）。"""
    token, _ = _read_session_cookies(http)
    return bool(token)


def _seed_device_cookie(http: Any, device_id: str, *, include_auth_domain: bool = True) -> None:
    """把 oai-did 写进 chatgpt.com 与 auth.openai.com cookie jar，保持跨域名设备一致。"""
    if not device_id:
        return
    jar = getattr(http, "cookies", None)
    setter = getattr(jar, "set", None) if jar is not None else None
    if not callable(setter):
        return
    domains = ("chatgpt.com", "auth.openai.com") if include_auth_domain else ("chatgpt.com",)
    for dom in domains:
        try:
            setter("oai-did", str(device_id), domain=dom)
        except TypeError:
            try:
                setter("oai-did", str(device_id), domain=dom, path="/")
            except Exception:
                pass
        except Exception:
            pass


def _extract_auth_page(url: str) -> str:
    """从 auth.openai.com URL 查询串中提取 auth_page 参数。"""
    try:
        vals = parse_qs(urlparse(str(url or "").strip()).query).get("auth_page") or []
        return str(vals[0] or "").strip() if vals else ""
    except Exception:
        return ""


_EXPLICIT_MFA_ID_KEYS: tuple[str, ...] = ("challenge_id", "challengeId", "factor_id", "mfa_id")


def _is_mfa_challenge(kind: str, url: str, data: dict[str, Any] | None = None) -> bool:
    """严格判定是否进入 2FA 挑战阶段，绝不因普通 JSON 含顶层 'id' 误触发。"""
    if "mfa" in str(kind or "").strip().lower():
        return True
    if "/mfa-challenge/" in str(url or "").lower():
        return True
    if not isinstance(data, dict):
        return False
    auth_sess = data.get("oai-client-auth-session")
    if isinstance(auth_sess, dict):
        for key in ("mfa_challenge_factors",):
            vals = auth_sess.get(key)
            if isinstance(vals, list) and any(isinstance(it, dict) and it.get("id") for it in vals):
                return True
    page = data.get("page") if isinstance(data.get("page"), dict) else {}
    payload = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    for holder in (payload, data):
        for key in _EXPLICIT_MFA_ID_KEYS:
            val = holder.get(key)
            if isinstance(val, str) and val.strip():
                return True
    return False


def _mfa_challenge(url: str, data: dict[str, Any]) -> str:
    """取 2FA TOTP factor/challenge 编号：优先 oai-client-auth-session.mfa_challenge_factors，次选明确 MFA 键名，再兜底 /mfa-challenge/<id>。"""
    if isinstance(data, dict):
        auth_sess = data.get("oai-client-auth-session")
        if isinstance(auth_sess, dict):
            factors: list[dict[str, Any]] = []
            for key in ("mfa_challenge_factors", "mfa_factors"):
                vals = auth_sess.get(key)
                if isinstance(vals, list):
                    factors.extend(item for item in vals if isinstance(item, dict))
            for factor in factors:
                if str(factor.get("factor_type") or "").strip().lower() == "totp":
                    fid = str(factor.get("id") or "").strip()
                    if fid:
                        return fid
        page = data.get("page") if isinstance(data.get("page"), dict) else {}
        payload = page.get("payload") if isinstance(page.get("payload"), dict) else {}
        for holder in (payload, data):
            for key in _EXPLICIT_MFA_ID_KEYS:
                value = holder.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    marker = "/mfa-challenge/"
    lower_url = str(url or "")
    idx = lower_url.lower().find(marker)
    if idx >= 0:
        tail = lower_url[idx + len(marker):].split("?", 1)[0].split("/", 1)[0].strip()
        if tail:
            return tail
    return ""


def _safe_url_tag(url: str) -> str:
    """把 URL 脱敏为 host + path（仅保留无敏感信息的 error 查询参数），绝不输出 token/code/state。"""
    parts = urlparse(str(url or "").strip())
    host = parts.netloc or ""
    path = parts.path or "/"
    qs = parse_qs(parts.query or "", keep_blank_values=False)
    err_vals = qs.get("error") or qs.get("error_code") or []
    err_hint = ""
    if err_vals:
        clean_err = re.sub(r"[^A-Za-z0-9_.\-]", "", str(err_vals[0]))[:48]
        if clean_err:
            err_hint = f"[error={clean_err}]"
    return f"{host}{path}{err_hint}"


def _ensure_authorize_context(
    url: str,
    did: str,
    session_logging_id: str,
    login_hint: str,
    *,
    screen_hint: str = "login",
    prompt: str = "login",
) -> str:
    """补齐 auth.openai.com 授权链接上下文参数，不覆盖服务端已带参数。"""
    parsed = urlparse(str(url or "").strip())
    if not (parsed.netloc or "").lower().endswith("auth.openai.com"):
        return str(url or "").strip()
    values = parse_qs(parsed.query, keep_blank_values=True)
    required = {
        "device_id": did,
        "ext-oai-did": did,
        "auth_session_logging_id": session_logging_id,
        "ext-passkey-client-capabilities": _PASSKEY_CLIENT_CAPABILITIES,
        "ccaps": _CC_CAPS,
        "login_hint": login_hint,
        "screen_hint": screen_hint,
        "prompt": prompt,
    }
    for key, value in required.items():
        if value and not values.get(key):
            values[key] = [str(value)]
    return parsed._replace(query=urlencode(values, doseq=True)).geturl()


def _is_chatgpt_auth_login_landing(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").rstrip("/").lower()
    return host.endswith("chatgpt.com") and path in {"/auth/login", "/auth/log-in"}


def _is_about_you_step(url: str, data: dict[str, Any] | None = None) -> bool:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").rstrip("/").lower()
    if host.endswith("auth.openai.com") and "about-you" in path:
        return True
    if isinstance(data, dict):
        page = data.get("page") if isinstance(data.get("page"), dict) else {}
        ptype = str(page.get("type") or "").strip().lower()
        if ptype in {"about_you", "about-you"}:
            return True
    return False


def _next_url_from_step_response(resp: Any, referer: str) -> str:
    auth_base = _pl_attr("AUTH", AUTH)
    loc = str(getattr(resp, "headers", {}).get("Location") or getattr(resp, "headers", {}).get("location") or "").strip()
    if loc:
        return urljoin(referer or auth_base + "/", loc)
    data = _json(resp)
    if not isinstance(data, dict):
        return ""
    page = data.get("page") if isinstance(data.get("page"), dict) else {}
    payload = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    for source in (data, page, payload):
        for key in ("continue_url", "external_url", "url"):
            candidate = str(source.get(key) or "").strip()
            if candidate:
                return urljoin(auth_base + "/", candidate)
    return ""


def _workspace_id_from_dict(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    if data.get("workspace_id"):
        return str(data["workspace_id"]).strip()
    page = data.get("page") if isinstance(data.get("page"), dict) else {}
    payload = page.get("payload") if isinstance(page.get("payload"), dict) else {}
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    client_sess = data.get("oai-client-auth-session") if isinstance(data.get("oai-client-auth-session"), dict) else {}
    for holder in (data, payload, page, inner, client_sess):
        if holder.get("workspace_id"):
            return str(holder["workspace_id"]).strip()
        workspaces = [w for w in (holder.get("workspaces") or []) if isinstance(w, dict) and w.get("id")]
        if workspaces:
            personal = next(
                (
                    w
                    for w in workspaces
                    if w.get("is_personal")
                    or str(w.get("structure") or "").lower() == "personal"
                    or "personal" in str(w.get("title") or w.get("name") or w.get("kind") or "").lower()
                ),
                workspaces[0],
            )
            return str(personal["id"]).strip()
    return ""


def _workspace_id(http: Any, html: str = "", current_url: str = "", step_data: dict[str, Any] | None = None) -> str:
    """从步骤 JSON、oai-client-auth-session cookie、查询参数或 SSR HTML 中提取 workspace_id（优先个人空间）。"""
    from_step = _workspace_id_from_dict(step_data)
    if from_step:
        return from_step
    raw = _cookie(http, "oai-client-auth-session", domain_suffix="openai.com") or _cookie(
        http, "oai-client-auth-session"
    )
    if raw:
        cleaned = unquote(raw).strip().strip('"')
        for segment in cleaned.split(".")[:2]:
            try:
                data = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
            except Exception:
                continue
            found = _workspace_id_from_dict(data)
            if found:
                return found
    if current_url:
        parsed = urlparse(current_url)
        if parsed.path.rstrip("/").startswith("/workspace"):
            query = parse_qs(parsed.query)
            for key in ("workspace_id", "id"):
                vals = query.get(key)
                if vals and vals[0]:
                    return str(vals[0]).strip()
    if html:
        clean = str(html).replace('\\"', '"')
        for pattern in (_WORKSPACE_FIELD_RE, _WORKSPACES_FIRST_RE, _WORKSPACES_STREAM_RE):
            match = pattern.search(clean)
            if match:
                return match.group(1).strip()
    return ""


def _decode_jwt_dict(raw: str) -> dict[str, Any]:
    cleaned = unquote(str(raw or "")).strip().strip('"')
    parts = cleaned.split(".")
    if len(parts) < 2:
        return {}
    try:
        seg = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(seg.encode("ascii")))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _unified_session_ids_from_cookie(http: Any) -> list[str]:
    """从 unified_session_manifest / usc_* Cookie (v1 & v2 JWT) 中提取 unified_session_id (us_...)。"""
    out: list[str] = []
    # 1) Legacy v1 / v2 manifest cookie (__Host-unified_session_manifest or unified_session_manifest)
    manifest_raw = (
        _cookie(http, "__Host-unified_session_manifest", domain_suffix="openai.com")
        or _cookie(http, "unified_session_manifest", domain_suffix="openai.com")
        or _cookie(http, "__Host-unified_session_manifest")
        or _cookie(http, "unified_session_manifest")
    )
    usc_names: list[str] = []
    if manifest_raw:
        payload = _decode_jwt_dict(manifest_raw)
        for item in payload.get("sessions") or []:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("unified_session_id") or item.get("session_id") or "").strip()
            if uid and uid not in out:
                out.append(uid)
        for cname in payload.get("names") or []:
            cn = str(cname or "").strip()
            if cn and cn not in usc_names:
                usc_names.append(cn)
    if out:
        return out

    # 2) New v2 usc_* cookies (e.g. .auth.openai.com usc_<id> or __Host-usc_<id>)
    for cname in usc_names:
        raw_usc = _cookie(http, cname, domain_suffix="openai.com") or _cookie(http, cname)
        if not raw_usc:
            continue
        p = _decode_jwt_dict(raw_usc)
        uid = str(p.get("encrypted_authenticated_data") or p.get("unified_session_id") or p.get("session_id") or "").strip()
        if uid.startswith("us_") and uid not in out:
            out.append(uid)
    if out:
        return out

    jar = getattr(getattr(http, "cookies", None), "jar", None)
    if jar is not None:
        for c in jar:
            name = str(getattr(c, "name", "") or "").strip()
            dom = str(getattr(c, "domain", "") or "").lower()
            if "openai.com" not in dom:
                continue
            if not (name.startswith("usc_") or name.startswith("__Host-usc_")):
                continue
            p = _decode_jwt_dict(str(getattr(c, "value", "") or ""))
            uid = str(p.get("encrypted_authenticated_data") or p.get("unified_session_id") or p.get("session_id") or "").strip()
            if uid.startswith("us_") and uid not in out:
                out.append(uid)
    return out


def _infer_cookie_domain(name: str, domain: str) -> str:
    dom = str(domain or "").strip()
    low_name = str(name or "").lower()
    is_auth_cookie = any(
        tok in low_name
        for tok in ("unified_session_manifest", "usc_", "oai-initial-email", "oai-client-auth", "login_session")
    )
    if not dom:
        dom = "auth.openai.com" if is_auth_cookie else ("chatgpt.com" if name.startswith("__Host-") else ".chatgpt.com")
    if name.startswith("__Host-"):
        dom = dom.lstrip(".")
        if is_auth_cookie and dom.lower() == "chatgpt.com":
            dom = "auth.openai.com"
    return dom


def export_storage_state_json(http: Any) -> str:
    """将 HTTP 会话的 Cookie Jar 序列化为 Playwright 兼容的 storage_state JSON。"""
    cookies_out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    raw_jar = getattr(http, "cookies", None)
    inner_jar = getattr(raw_jar, "jar", None)
    iterable = inner_jar if inner_jar is not None else raw_jar
    if iterable is not None:
        try:
            for item in iterable:
                name = str(getattr(item, "name", "") or "").strip()
                value = str(getattr(item, "value", "") or "")
                domain = _infer_cookie_domain(name, str(getattr(item, "domain", "") or ""))
                path = str(getattr(item, "path", "/") or "/")
                if not path.startswith("/"):
                    path = "/" + path.lstrip("/")
                if not name or not value or not domain:
                    continue
                if any(ch in name for ch in "\r\n\t "):
                    continue
                if name.startswith("__Host-"):
                    domain = domain.lstrip(".")
                    path = "/"
                key = (domain.lower(), path, name)
                if key in seen:
                    continue
                seen.add(key)
                expires = getattr(item, "expires", None)
                try:
                    exp_num = float(expires) if isinstance(expires, (int, float)) else -1.0
                    exp_val = exp_num if (exp_num > 0 and exp_num < 1e12) else -1
                except Exception:
                    exp_val = -1
                rest = getattr(item, "_rest", None) or {}
                http_only = any(str(rk).lower() == "httponly" for rk in rest) if isinstance(rest, dict) else False
                secure = bool(getattr(item, "secure", True))
                if name.startswith(("__Host-", "__Secure-")):
                    secure = True
                cookies_out.append(
                    {
                        "name": name,
                        "value": value,
                        "domain": domain,
                        "path": path,
                        "expires": exp_val,
                        "httpOnly": http_only,
                        "secure": secure,
                        "sameSite": "Lax",
                    }
                )
        except Exception:
            pass
    return json.dumps({"cookies": cookies_out, "origins": []}, ensure_ascii=False)


def _jwt_exp_unix(token: str) -> int:
    """从 JWT AccessToken 读取 exp 时间戳（解析失败返回 0）。"""
    parts = str(token or "").split(".")
    if len(parts) < 2:
        return 0
    try:
        raw = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(raw.encode("ascii")))
        return int(claims.get("exp") or 0) if isinstance(claims, dict) else 0
    except Exception:
        return 0


def _sleep_cancellable(
    seconds: float,
    cancel_requested: Callable[[], bool] | None = None,
    stop_event: Any = None,
) -> None:
    """Sleep up to ``seconds`` while waking promptly on cancellation."""
    wait_sec = max(0.0, float(seconds or 0.0))
    if wait_sec <= 0.0:
        return
    time_mod = _pl_attr("time", time)
    deadline = time_mod.monotonic() + wait_sec
    while True:
        if (callable(cancel_requested) and cancel_requested()) or (
            stop_event is not None and callable(getattr(stop_event, "is_set", None)) and stop_event.is_set()
        ):
            raise ProtocolLoginCancelled("登录已手动停止")
        remaining = deadline - time_mod.monotonic()
        if remaining <= 0.0:
            break
        step = min(0.25, max(0.05, remaining))
        if stop_event is not None and callable(getattr(stop_event, "wait", None)):
            if stop_event.wait(step):
                raise ProtocolLoginCancelled("登录已手动停止")
        else:
            time_mod.sleep(step)


_CHATGPT_HOSTS = frozenset({"chatgpt.com", "www.chatgpt.com", "chat.openai.com"})
_STALE_CF_COOKIES = frozenset({"cf_clearance", "__cf_bm", "_cfuvid", "__cflb"})


def _is_workspace_interstitial_path(path: str) -> bool:
    p = str(path or "").rstrip("/")
    return (
        p in {"/workspace", "/consent", "/organization"}
        or p.startswith(("/workspace/", "/consent/", "/organization/", "/sign-in-with-chatgpt/"))
    )


# --------------------------------------------------------------------------
# 2FA 密钥提取
# --------------------------------------------------------------------------
_EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+]+(?:-[A-Za-z0-9._%+]+)*@[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*(?:\.[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*)*\.[A-Za-z]{2,}"
)
_SPLIT_RE = re.compile(r"\s*(?:-{2,}|—{2,}|–{2,}|\|+|,|\t)\s*")
# 前端仅按 4 个以上连字符切分，密码里出现 -- / | / 逗号也不会被切坏。
_STRICT_SPLIT_RE = re.compile(r"\s*-{4,}\s*")

# 第三段常见是「包含 2FA 的链接」而不是裸 Base32 密钥，需要从中提取。
#   https://2fa.run/2fa/<SECRET>
#   otpauth://totp/<label>?secret=<SECRET>&issuer=...
#   https://<任意域名>/...?secret=<SECRET>
_SECRET_PARAM_RE = re.compile(r"[?&#]secret=([A-Za-z2-7]{8,}={0,6})", re.I)
_SECRET_PATH_RE = re.compile(r"/(?:2fa|totp|otp)/([A-Za-z2-7]{8,}={0,6})/?$", re.I)
_BARE_SECRET_RE = re.compile(r"^[A-Za-z2-7\s\-]{8,}={0,6}$")
# 链接末尾的 Base32 段（标准字母表 A-Z + 2-7，大小写均可，允许标准 = 填充）
_TAIL_B32_RE = re.compile(r"^[A-Za-z2-7]{8,}={0,6}$")


def _normalize_b32(value: str) -> str:
    """去掉空格与连字符并转大写，保留末尾 = 由调用方处理。"""
    return re.sub(r"[\s\-]", "", str(value or "")).upper().rstrip("=")


def extract_totp_secret(value: str) -> str:
    """从 2FA 链接或裸密钥中提取 Base32 密钥；无法提取返回空串。

    支持：
      - 裸 Base32 密钥（JBSWY3DPEHPK3PXP，可含空格/连字符分组）
      - https://2fa.run/2fa/<SECRET>
      - otpauth://totp/<label>?secret=<SECRET>&issuer=...
      - 任意带 ?secret= 的链接
    """
    raw = str(value or "").strip()
    if not raw:
        return ""

    # 1) otpauth:// 或任意链接里的 ?secret= 参数（优先级最高，最明确）
    match = _SECRET_PARAM_RE.search(raw)
    if match:
        return _normalize_b32(match.group(1))

    # 2) 链接：/2fa/<SECRET> 或末段即密钥
    if "://" in raw:
        path = raw.split("?", 1)[0].split("#", 1)[0].rstrip("/")
        match = _SECRET_PATH_RE.search(path)
        if match:
            return _normalize_b32(match.group(1))
        tail = path.rsplit("/", 1)[-1]
        if _TAIL_B32_RE.match(tail):
            return _normalize_b32(tail)
        return ""

    # 3) 裸 Base32（允许空格 / 连字符分组）
    if _BARE_SECRET_RE.match(raw):
        return _normalize_b32(raw)
    return ""
