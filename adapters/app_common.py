from __future__ import annotations

"""全局常量、路径与通用小工具。"""

# ---- 导入 ----
import hashlib
import random
import re
import requests
import unicodedata
from core.app_models import ProxyExitCheckError
from core.browser_session_registry import BrowserSessionRegistry
from concurrent.futures import ThreadPoolExecutor
from core.core_utils import decode_jwt_payload, first_non_empty, get_nested_record
from datetime import datetime, timezone
from adapters.openai_auth import AUTH_OAUTH_TOKEN_URLS, DEFAULT_CLIENT_ID, openai_browser_headers
from core.paths import APP_DIR
from adapters.proxy_core import ProxyConfig, _proxy_exit_failed_text
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
# ---- 导入结束 ----


try:
    from adapters.codex_agent import CRYPTOGRAPHY_IMPORT_ERROR as CODEX_AGENT_CRYPTOGRAPHY_ERROR
    from adapters.codex_agent import create_codex_agent_identity
    CODEX_AGENT_AVAILABLE = True
    CODEX_AGENT_IMPORT_ERROR = ""
except Exception as exc:
    create_codex_agent_identity = None  # type: ignore[assignment]
    CODEX_AGENT_AVAILABLE = False
    CODEX_AGENT_IMPORT_ERROR = str(exc)
    CODEX_AGENT_CRYPTOGRAPHY_ERROR = str(exc)


from core.http_client import CurlCffiSession


try:
    from adapters.hero_sms import HERO_SMS_OPENAI_SERVICE, HeroSmsClient, HeroSmsConfig, HeroSmsPhoneProvider
    HERO_SMS_AVAILABLE = True
except ImportError:
    HERO_SMS_AVAILABLE = False


STATE_FILE = APP_DIR / "state.json"


STATE_SCHEMA_VERSION = 2


STATE_DATA_DIR = APP_DIR / "state_data"


STATE_SESSION_DIR = STATE_DATA_DIR / "sessions"


HERO_SMS_HARD_MAX_PRICE = 0.04


AUTH_NETWORK_ERROR_STATUS = "认证网络问题"


CHROMIUM_INCOGNITO_ARG = "--incognito"


MAX_PHONE_VERIFICATION_ATTEMPTS = 8


HERO_SMS_CANCEL_MAX_ATTEMPTS = 13


DEFAULT_AUTH_CONCURRENCY = 10


MAX_AUTH_CONCURRENCY = 30


DEFAULT_LINK_PROXY_PRECHECK_LIMIT = 500


DEFAULT_LINK_PROXY_PRECHECK_CONCURRENCY = 100


MAX_LINK_PROXY_PRECHECK_CONCURRENCY = 300


PROVIDER_PROXY_TAKE_TIMEOUT = 60


PROVIDER_PROXY_ROLE_LABELS = {"create": "第一步", "followup": "后续", "approve": "Approve"}


ACCOUNT_DEFAULT_GROUP = "未分组"


ACCOUNT_OUTLOOK_GROUP = "Outlook"


ACCOUNT_ICLOUD_GROUP = "iCloud"


KEPT_REGISTER_BROWSER_SESSIONS = BrowserSessionRegistry(max_size=3, ttl_seconds=300)


def _stable_secret_key(prefix: str, value: str) -> str:
    secret = str(value or "").strip()
    if not secret:
        return ""
    return f"{prefix}:{hashlib.sha256(secret.encode('utf-8')).hexdigest()}"


def hero_sms_effective_max_price(value) -> float:
    configured = float(str(value or "0").strip() or "0")
    if configured <= 0:
        return HERO_SMS_HARD_MAX_PRICE
    return min(configured, HERO_SMS_HARD_MAX_PRICE)


def random_proxy_sid(length: int = 10) -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    return "".join(random.choice(alphabet) for _ in range(length))


def randomize_proxy_sid(proxy_url: str) -> str:
    text = str(proxy_url or "").strip()
    if not text:
        return ""
    sid = random_proxy_sid()
    parsed = urlsplit(text)
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    if any(key.lower() == "sid" for key, _value in query_pairs):
        query = urlencode([(key, sid if key.lower() == "sid" else value) for key, value in query_pairs])
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, parsed.fragment))

    netloc = parsed.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        new_userinfo = re.sub(r"(?i)(sid[-_=])([^-:@;&/?]+)", lambda m: f"{m.group(1)}{sid}", userinfo, count=1)
        if new_userinfo != userinfo:
            return urlunsplit((parsed.scheme, f"{new_userinfo}@{host}", parsed.path, parsed.query, parsed.fragment))

    new_text = re.sub(r"(?i)(sid[-_=])([^-:@;&/?]+)", lambda m: f"{m.group(1)}{sid}", text, count=1)
    return new_text


def mask_proxy_url(proxy_url: str) -> str:
    text = str(proxy_url or "").strip()
    if not text:
        return "直连"
    try:
        parsed = urlsplit(text if "://" in text else f"http://{text}")
        if parsed.hostname and parsed.port:
            return f"{parsed.scheme or 'http'}://***:***@{parsed.hostname}:{parsed.port}" if parsed.username or parsed.password else f"{parsed.scheme or 'http'}://{parsed.hostname}:{parsed.port}"
    except Exception:
        pass
    parts = text.split(":", 3)
    if len(parts) == 4 and parts[1].isdigit():
        return f"{parts[0]}:{parts[1]}:***:***"
    return text


def payment_proxy_display(dynamic_proxy: str, local_proxy: str = "") -> str:
    dynamic_text = str(dynamic_proxy or "").strip()
    if dynamic_text:
        return mask_proxy_url(dynamic_text)
    local_text = str(local_proxy or "").strip()
    return mask_proxy_url(local_text) if local_text else "直连"


def display_width(value: str) -> int:
    width = 0
    for char in str(value or ""):
        width += 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
    return width


def pad_display(value: str, target_width: int) -> str:
    text = str(value or "")
    return text + " " * max(0, target_width - display_width(text))


def format_named_proxy_log(label: str, proxy: ProxyConfig | str, source: str = "") -> str:
    name = str(label or "").strip()
    if source:
        name = f"{name}({source})"
    proxy_text = proxy.label if hasattr(proxy, "label") else str(proxy or "")
    return f"[代理] {pad_display(name, 32)}: {proxy_text}"


LINK_PROXY_LOG_STEPS = (
    ("create", "第一步"),
    ("followup", "后续"),
    ("approve", "Approve"),
)


LINK_PROXY_LOG_PADDING = {
    "第一步": "    ",
    "后续": "      ",
    "Approve": "   ",
}


def _format_aligned_proxy_log(label: str, proxy_label: str) -> str:
    label = str(label or "").strip()
    proxy_text = str(proxy_label or "").strip() or "直连"
    return f"代理[{label}]{LINK_PROXY_LOG_PADDING.get(label, ' ')}\t: {proxy_text}"


def _format_aligned_exit_log(label: str, proxy_exit: str) -> str:
    label = str(label or "").strip()
    exit_text = str(proxy_exit or "").strip() or "未记录"
    return f"出口[{label}]{LINK_PROXY_LOG_PADDING.get(label, ' ')}\t: {exit_text}"


def _log_link_proxy_group(log_func, create_proxy, followup_proxy, approve_proxy, action_text: str = "") -> None:
    prefix = f"{str(action_text).strip()}，" if str(action_text or "").strip() else ""
    for label, proxy in (
        ("第一步", create_proxy),
        ("后续", followup_proxy),
        ("Approve", approve_proxy),
    ):
        proxy_label = getattr(proxy, "label", str(proxy or ""))
        log_func(f"{prefix}{_format_aligned_proxy_log(label, proxy_label)}")


def _link_proxy_failure_message(label: str, proxy_exit: str) -> tuple[str, str]:
    detail = str(proxy_exit or "").strip()
    upper = detail.upper()
    if "SOCKS5_AUTH_METHOD_REJECTED" in upper:
        return (
            f"{label}代理的 SOCKS5 greeting 被上游拒绝；ClipProxy Traffic 请配置本地第一跳或检查来源 IP",
            "代理来源受限",
        )
    if "SOCKS5_AUTH_FAILED" in upper:
        return (f"{label}代理的 SOCKS5 账号或密码认证失败，请更新代理凭据后再提链", "代理认证失败")
    if "UPSTREAM_CONNECTION_REFUSED" in upper:
        return (f"{label}代理上游拒绝连接，请更换代理节点后再提链", "代理连接失败")
    if "NETWORK_PERMISSION_DENIED" in upper:
        return (f"{label}代理连接被本机网络权限拦截，请检查防火墙或运行权限", "代理连接失败")
    return (f"{label}代理出口检测失败，已放弃当前代理组: {detail}", "代理检测失败")


def _detect_link_proxy_exits_concurrently(detect_proxy_exit, log_func, create_proxy_url: str, followup_proxy_url: str, approve_proxy_url: str, require_japan: bool, proxy_exit_is_japan, cached_exits: dict[str, str] | None = None) -> dict[str, str]:
    proxy_urls = {
        "create": create_proxy_url,
        "followup": followup_proxy_url,
        "approve": approve_proxy_url,
    }
    cached_exits = cached_exits or {}
    exits: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="proxy-exit-check") as executor:
        future_by_url = {}
        futures = {}
        for key, _label in LINK_PROXY_LOG_STEPS:
            if key in cached_exits:
                continue
            proxy_url = proxy_urls.get(key, "")
            if proxy_url not in future_by_url:
                future_by_url[proxy_url] = executor.submit(detect_proxy_exit, proxy_url)
            futures[key] = future_by_url[proxy_url]
        for key, _label in LINK_PROXY_LOG_STEPS:
            if key in cached_exits:
                exits[key] = cached_exits[key]
            else:
                try:
                    exits[key] = futures[key].result()
                except Exception as exc:
                    exits[key] = f"检测失败: {exc}"

    for key, label in LINK_PROXY_LOG_STEPS:
        log_func(_format_aligned_exit_log(label, exits.get(key, "")))

    for key, label in LINK_PROXY_LOG_STEPS:
        proxy_exit = exits.get(key, "")
        if _proxy_exit_failed_text(proxy_exit):
            message, status = _link_proxy_failure_message(label, proxy_exit)
            raise ProxyExitCheckError(message, status)

    if require_japan and not proxy_exit_is_japan(exits.get("create", "")):
        raise ProxyExitCheckError(f"第一步代理出口不是日本，已放弃当前代理组: {exits.get('create', '')}", "代理非日本")
    return exits


def parse_expired_time(value: str) -> int:
    text = str(value or "").strip()
    if not text:
        return 0
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return int(datetime.fromisoformat(text).timestamp())
    except Exception:
        return 0


def resolve_organization_id(id_claims: dict, access_claims: dict) -> str:
    id_auth = get_nested_record(id_claims, "https://api.openai.com/auth")
    access_auth = get_nested_record(access_claims, "https://api.openai.com/auth")
    organizations = id_auth.get("organizations") if isinstance(id_auth.get("organizations"), list) else access_auth.get("organizations")
    if not isinstance(organizations, list) or not organizations:
        return ""
    first = organizations[0]
    return first_non_empty(first.get("id") if isinstance(first, dict) else "")


def openai_record_from_refresh_payload(email_addr: str, payload: dict) -> dict:
    access_token = str(payload.get("access_token") or "")
    if not access_token:
        raise RuntimeError("刷新 RT 后缺少 access_token")
    access_claims = decode_jwt_payload(access_token)
    access_auth = get_nested_record(access_claims, "https://api.openai.com/auth")
    account_id = first_non_empty(access_auth.get("chatgpt_account_id"), access_auth.get("account_id"))
    exp = int(access_claims.get("exp") or 0)
    refresh_token = str(payload.get("refresh_token") or "")
    if not refresh_token.startswith(("rt_", "rt.")):
        raise RuntimeError("刷新 RT 后缺少有效 refresh_token")
    if not account_id:
        raise RuntimeError(f"access_token 中缺少 account_id: {access_claims}")
    return {
        "access_token": access_token,
        "account_id": account_id,
        "email": email_addr,
        "expired": datetime.fromtimestamp(exp, timezone.utc).isoformat().replace("+00:00", "Z") if exp else "",
        "id_token": str(payload.get("id_token") or ""),
        "last_refresh": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "plan_type": first_non_empty(access_auth.get("chatgpt_plan_type")),
        "refresh_token": refresh_token,
        "type": "codex",
    }


def refresh_openai_access_token(openai_rt: str, proxy_url: str = "") -> dict:
    if not str(openai_rt or "").startswith(("rt_", "rt.")):
        raise RuntimeError("当前保存的 rt_token 不是有效 OpenAI refresh_token，请重新授权获取 RT")
    with requests.Session() as session:
        session.trust_env = False
        if proxy_url:
            session.proxies.update({"http": proxy_url, "https": proxy_url})
        last_error = ""
        for token_url in AUTH_OAUTH_TOKEN_URLS:
            try:
                response = session.post(
                    token_url,
                    headers=openai_browser_headers({"accept": "application/json", "content-type": "application/x-www-form-urlencoded"}),
                    data={"grant_type": "refresh_token", "client_id": DEFAULT_CLIENT_ID, "refresh_token": openai_rt},
                    timeout=30,
                )
            except Exception as exc:
                last_error = f"endpoint={token_url} {exc}"
                break
            if response.ok:
                payload = response.json()
                if payload.get("access_token"):
                    return payload
                last_error = f"endpoint={token_url} HTTP {response.status_code} 响应缺少 access_token"
                break
            last_error = f"endpoint={token_url} HTTP {response.status_code} {response.text[:300]}"
            if response.status_code in (404, 405):
                continue
            break
    raise RuntimeError(f"OpenAI RT 刷新 access_token 失败: {last_error}")
