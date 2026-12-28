"""Cookie 静默换新、TXT 账号行解析与批量协议登录模块。"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from typing import Any, Callable
from urllib.parse import urlencode

from .fingerprint_store import (
    apply_tls_override,
    bind_account_fingerprint_alias,
    email_fingerprint_key,
    extractor_profile,
    resolve_sticky_fingerprint,
)
from .http_backend import DEFAULT_BACKEND, normalize_http_client
from .login_flow import _walk_to_chatgpt, login_session
from .login_helpers import (
    CHATGPT,
    DEFAULT_LOGIN_RETRY_COUNT,
    DEFAULT_STEP_TIMEOUT,
    ProtocolLoginCancelled,
    ProtocolLoginError,
    Trace,
    _EMAIL_RE,
    _SESSION_COOKIE,
    _SPLIT_RE,
    _STALE_CF_COOKIES,
    _STRICT_SPLIT_RE,
    _api_headers,
    _effective_timeout,
    _expect,
    _get_with_retry,
    _json,
    _jwt_exp_unix,
    _lang_pair,
    _pl_attr,
    _read_session_cookies,
    _redact,
    _safe_url_tag,
    _seed_device_cookie,
    account_id_from_access_token,
    create_login_session,
    export_storage_state_json,
    extract_totp_secret,
)


def refresh_session_via_cookies(
    storage_state_json: str | dict[str, Any],
    proxy: str = "",
    *,
    email: str = "",
    fingerprint_profile: dict[str, str] | None = None,
    trace: Trace | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    session_factory: Callable[..., Any] | None = None,
    http_client: str = DEFAULT_BACKEND,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    retry_count: int = DEFAULT_LOGIN_RETRY_COUNT,
    email_otp_provider: Callable[[float], str] | None = None,
) -> dict[str, Any]:
    """用已保存的 auth.openai.com 会话 Cookie 静默 OAuth 换取全新未过期的 AccessToken（无浏览器、免密码/验证码）。"""
    del email
    chatgpt_base = _pl_attr("CHATGPT", CHATGPT)
    time_mod = _pl_attr("time", time)
    create_sess_fn = _pl_attr("create_login_session", create_login_session)
    get_retry_fn = _pl_attr("_get_with_retry", _get_with_retry)
    walk_fn = _pl_attr("_walk_to_chatgpt", _walk_to_chatgpt)
    export_state_fn = _pl_attr("export_storage_state_json", export_storage_state_json)

    say: Trace = trace or (lambda _s: None)

    def _check_cancel() -> None:
        if callable(cancel_requested) and cancel_requested():
            raise ProtocolLoginCancelled("登录已手动停止")

    _check_cancel()
    state = storage_state_json
    if isinstance(state, str):
        state = json.loads(state) if state.strip() else {}
    cookies = list((state or {}).get("cookies") or []) if isinstance(state, dict) else []
    if not cookies:
        raise ProtocolLoginError("已保存的 storage_state 中没有任何 Cookie")

    did = ""
    has_auth_usc = False
    for c in cookies:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "")
        dom = str(c.get("domain") or "").lower()
        if name == "oai-did" and str(c.get("value") or "").strip():
            did = str(c["value"]).strip()
        if ("openai.com" in dom) and (
            name.startswith("__Host-usc_")
            or name.startswith("usc_")
            or name in {"__Host-unified_session_manifest", "unified_session_manifest", "oai-sc"}
        ):
            has_auth_usc = True
    if not has_auth_usc:
        raise ProtocolLoginError("storage_state 缺少 auth.openai.com 长效会话 Cookie（无法静默换新）")

    did = did or str(uuid.uuid4())
    eff_retries = max(0, min(5, int(retry_count)))
    eff_timeout = max(5.0, min(120.0, float(step_timeout or DEFAULT_STEP_TIMEOUT)))

    if session_factory is not None:
        http = session_factory(proxy, device_id=did, fingerprint_profile=fingerprint_profile)
    else:
        http = create_sess_fn(
            proxy,
            device_id=did,
            fingerprint_profile=fingerprint_profile,
            http_client=http_client,
        )
    ua = str(getattr(http, "headers", {}).get("user-agent") or "").strip() or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    accept_lang, oai_lang = _lang_pair(fingerprint_profile)
    try:
        # 仅写入 OpenAI / ChatGPT 会话 Cookie，跳过旧 IP 绑定的 CF Cookie 与已过期的 NextAuth session-token
        for c in cookies:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "").strip()
            value = str(c.get("value") or "")
            dom = str(c.get("domain") or "").strip()
            path = str(c.get("path") or "/")
            if not name or not value:
                continue
            if name in _STALE_CF_COOKIES or name.startswith("cf_chl_"):
                continue
            if name == _SESSION_COOKIE or name.startswith(f"{_SESSION_COOKIE}."):
                continue
            if "chatgpt.com" not in dom.lower() and "openai.com" not in dom.lower():
                continue
            try:
                http.cookies.set(name, value, domain=dom, path=path)
            except Exception:
                pass
        _seed_device_cookie(http, did, include_auth_domain=True)

        _check_cancel()
        say("静默换新：获取 csrf")
        csrf_resp = get_retry_fn(
            http,
            f"{chatgpt_base}/api/auth/csrf",
            headers=_api_headers(ua, f"{chatgpt_base}/", json_body=False, lang=accept_lang, origin=chatgpt_base),
            allow_redirects=True,
            timeout=eff_timeout,
            retries=eff_retries,
        )
        _expect(csrf_resp, "静默换新获取 csrf")
        csrf = str(_json(csrf_resp).get("csrfToken") or "")
        if not csrf:
            raise ProtocolLoginError("静默换新未拿到 csrf 令牌")

        form_headers = _api_headers(ua, f"{chatgpt_base}/", json_body=False, lang=accept_lang, origin=chatgpt_base)
        form_headers["content-type"] = "application/x-www-form-urlencoded"
        # 静默 Cookie 换新不传 login_hint：传 login_hint 会让 auth.openai.com 强制进入
        # /email-verification 新登录流程，而不传时可直接复用 __Host-usc_* Cookie 走
        # /choose-an-account 或直接回跳 callback（约 2 秒完成、免邮箱验证码）。
        params: dict[str, str] = {
            "ext-oai-did": did,
            "auth_session_logging_id": str(uuid.uuid4()),
        }
        signin = http.post(
            f"{chatgpt_base}/api/auth/signin/openai?{urlencode(params)}",
            data={"csrfToken": csrf, "callbackUrl": f"{chatgpt_base}/", "json": "true"},
            headers=form_headers,
            timeout=_effective_timeout(eff_timeout),
        )
        _expect(signin, "静默换新发起 OAuth")
        auth_url = str(
            _json(signin).get("url")
            or signin.headers.get("Location")
            or signin.headers.get("location")
            or ""
        ).strip()
        if not auth_url:
            raise ProtocolLoginError("静默换新未拿到授权跳转地址")

        _check_cancel()
        say("静默换新：走 auth.openai.com 回调链路")
        otp_min_ts = time_mod.time() - 5.0
        walk_diag = walk_fn(
            ua,
            http,
            did,
            auth_url,
            say,
            lang=accept_lang,
            oai_language=oai_lang,
            step_timeout=eff_timeout,
            retry_count=eff_retries,
            email_otp_provider=email_otp_provider,
            otp_min_timestamp=otp_min_ts,
        )

        _check_cancel()
        session_headers = _api_headers(ua, chatgpt_base + "/", json_body=False, lang=accept_lang, origin=chatgpt_base)
        sess = get_retry_fn(
            http,
            f"{chatgpt_base}/api/auth/session",
            headers=session_headers,
            allow_redirects=True,
            timeout=eff_timeout,
            retries=1,
        )
        _expect(sess, "静默换新读取登录态")
        payload = _json(sess)
        access = str(payload.get("accessToken") or "").strip()
        if not access:
            tail = " -> ".join(list(walk_diag.get("hops") or [])[-4:])
            raise ProtocolLoginError(f"静默换新未能回到 ChatGPT 登录态（落点：{tail or _safe_url_tag(auth_url)}）")
        exp = _jwt_exp_unix(access)
        if exp and exp <= int(time_mod.time()) + 60:
            raise ProtocolLoginError("静默换新返回的 AccessToken 已过期，需要重新密码登录")

        session_token, session_cookie_map = _read_session_cookies(http)
        out_cookies = {**session_cookie_map, "oai-did": did}
        if session_token and _SESSION_COOKIE not in out_cookies:
            out_cookies[_SESSION_COOKIE] = session_token
        say("静默换新成功，已获取全新有效 AccessToken")
        return {
            "accessToken": access,
            "access_token": access,
            "sessionToken": session_token,
            "session_json": json.dumps(payload, ensure_ascii=False, indent=2),
            "storage_state_json": export_state_fn(http),
            "user": payload.get("user") or {},
            "account": payload.get("account") or {},
            "expires": payload.get("expires") or "",
            "authProvider": payload.get("authProvider") or "openai",
            "cookies": out_cookies,
            "oai-did": did,
            "statsigContext": {"deviceId": did, "country": ""},
        }
    finally:
        close = getattr(http, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass


def refresh_access_token_from_storage_state(
    current_access_token: str,
    storage_state_json: str | dict[str, Any],
    proxy_url: str = "",
) -> dict[str, Any]:
    """Use the saved ChatGPT cookie session to obtain the server's latest AT.

    Falls back to pure-HTTP ``refresh_session_via_cookies`` when
    ``/api/auth/session`` returns an expired JWT or rejects stale cookies.
    """
    if not str(storage_state_json or "").strip():
        raise RuntimeError("保存的浏览器 Session 为空")

    from adapters.chatgpt_http_transport import (
        _close_http_session,
        build_chatgpt_session,
        session_get_with_transport_fallback,
    )
    from adapters.proxy_core import PAY_LONG_LINK_TIMEOUT

    def _try_protocol_cookie_refresh(fallback_reason: str) -> dict[str, Any]:
        refreshed = refresh_session_via_cookies(storage_state_json, proxy_url)
        new_at = str(refreshed.get("access_token") or refreshed.get("accessToken") or "").strip()
        if not new_at:
            raise RuntimeError(fallback_reason)
        return {
            "access_token": new_at,
            "session_json": str(refreshed.get("session_json") or ""),
            "storage_state_json": str(refreshed.get("storage_state_json") or ""),
        }

    def _jwt_is_expired(token: str) -> bool:
        exp = _jwt_exp_unix(token)
        return exp > 0 and exp <= int(time.time()) + 60

    session = build_chatgpt_session(current_access_token, proxy_url, storage_state_json)
    try:
        session.headers.pop("Authorization", None)
        response = session_get_with_transport_fallback(
            session,
            "https://chatgpt.com/api/auth/session",
            headers={
                "Accept": "application/json",
                "Referer": "https://chatgpt.com/",
            },
            timeout=PAY_LONG_LINK_TIMEOUT,
        )
        if response.status_code >= 400:
            err_msg = f"Cookie Session 刷新 AT 失败: HTTP {response.status_code} {response.text[:240]}"
            try:
                return _try_protocol_cookie_refresh(err_msg)
            except Exception:
                raise RuntimeError(err_msg) from None
        try:
            payload = response.json() or {}
        except Exception as exc:
            raise RuntimeError(f"Cookie Session 返回不是有效 JSON: {response.text[:240]}") from exc
        access_token = str(payload.get("accessToken") or payload.get("access_token") or "").strip()
        if not access_token:
            err_msg = "Cookie Session 已失效，响应中没有 accessToken"
            try:
                return _try_protocol_cookie_refresh(err_msg)
            except Exception:
                raise RuntimeError(err_msg) from None
        if _jwt_is_expired(access_token):
            err_msg = "Cookie Session 返回的 accessToken 已过期"
            try:
                return _try_protocol_cookie_refresh(err_msg)
            except Exception:
                raise RuntimeError(err_msg) from None
        return {
            "access_token": access_token,
            "session_json": json.dumps(payload, ensure_ascii=False, indent=2),
        }
    finally:
        _close_http_session(session)


# --------------------------------------------------------------------------
# 批量：TXT 导入（邮箱----密码----2FA密钥）
# --------------------------------------------------------------------------
def _looks_like_continuation(line: str) -> bool:
    """本行是否像上一行被折断后的续行。

    续行的特征是「纯 Base32 片段」：只含 A-Z / a-z / 2-7（可带 = 填充），
    没有邮箱、没有分隔符、没有连字符或空格 —— 这样
    ``broken-line-without-email`` 这种带连字符的坏行不会被误吞。
    """
    t = str(line or "").strip()
    if not t or len(t) > 64:
        return False
    if _EMAIL_RE.search(t):
        return False
    return bool(re.fullmatch(r"[A-Za-z2-7]{2,}={0,6}", t))


def _join_wrapped_lines(text: str) -> list[str]:
    """把被 textarea 软换行折断的账号行重新接起来。

    真实场景：一行很长的「邮箱----密码----2FA链接」在 textarea 里视觉折行，
    复制出来就变成两行，第二行是链接尾部（如 H5Q）。
    判定：本行是纯 Base32 碎片（续行特征）+ 上一行含邮箱 → 接回上一行。
    """
    merged: list[str] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if merged and _looks_like_continuation(line) and _EMAIL_RE.search(merged[-1]):
            merged[-1] = merged[-1] + line
            continue
        merged.append(line)
    return merged


def parse_account_lines(text: str) -> list[dict[str, str]]:
    """解析 邮箱----密码----2FA（密钥或含密钥的链接）格式。

    分隔策略（关键）：先在「最后一个 ----」处切一刀 → 末段是 2FA，
    剩下部分再在「第一个 ----」处切 → 邮箱 / 密码。
    这样邮箱里的连字符（my-name@x.com）和密码里的 ! # - 都不会被误切。

    第三段可以是：
      - 裸 Base32 密钥（JBSWY3DPEHPK3PXP）
      - https://2fa.run/2fa/<SECRET>
      - otpauth://totp/<label>?secret=<SECRET>&issuer=...
    """
    rows: list[dict[str, str]] = []
    for index, line in enumerate(_join_wrapped_lines(text), start=1):
        if line.startswith("#"):
            continue

        email = ""
        password = ""
        totp_raw = ""

        strict = list(_STRICT_SPLIT_RE.finditer(line))
        if len(strict) >= 2:
            # 邮箱----密码----2FA：最后一个分隔符切 2FA，第一个切邮箱
            head = line[: strict[-1].start()]
            totp_raw = line[strict[-1].end():].strip()
            first = _STRICT_SPLIT_RE.search(head)
            if first:
                email = head[: first.start()].strip()
                password = head[first.end():].strip()
        elif len(strict) == 1:
            head = line[: strict[0].start()]
            totp_raw = line[strict[0].end():].strip()
            email_match = _EMAIL_RE.search(head)
            if email_match:
                email = email_match.group(0).strip()
                password = head[email_match.end():].strip(" -—–|,\t")
        else:
            # 退回宽松分隔符（---、|、Tab、逗号）
            email_match = _EMAIL_RE.search(line)
            if email_match:
                email = email_match.group(0).strip()
                rest = re.sub(
                    r"^(?:-{2,}|—{2,}|–{2,}|\|+|,|\t|\s)+", "",
                    line[email_match.end():].strip(),
                )
                cuts = list(_SPLIT_RE.finditer(rest))
                if cuts:
                    password = rest[: cuts[-1].start()].strip()
                    totp_raw = rest[cuts[-1].end():].strip()

        if not email:
            rows.append({"line": str(index), "ok": "false", "error": "格式应为 邮箱----密码----2FA密钥"})
            continue
        if not password or not totp_raw:
            rows.append({"line": str(index), "ok": "false", "email": email, "error": "缺少密码或 2FA"})
            continue

        totp_secret = extract_totp_secret(totp_raw)
        if not totp_secret:
            rows.append(
                {
                    "line": str(index),
                    "ok": "false",
                    "email": email,
                    "error": "2FA 段无法提取密钥（应为 Base32 或含 secret 的链接）",
                }
            )
            continue
        rows.append(
            {
                "line": str(index),
                "ok": "true",
                "email": email,
                "password": password,
                "totp_secret": totp_secret,
            }
        )
    return rows


def _mask_proxy(proxy: str) -> str:
    """把代理账号密码遮掉，只留 scheme 与 host:port，用于回传给前端做绑定展示。"""
    text = str(proxy or "").strip()
    if not text:
        return ""
    try:
        from urllib.parse import urlsplit

        parsed = urlsplit(text if "://" in text else "http://" + text)
        host = parsed.hostname or ""
        if not host:
            return "***"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme or 'http'}://***@{host}{port}"
    except Exception:  # noqa: BLE001
        return "***"


def _lock_single_login_proxy(proxy_url: str, email: str) -> str:
    raw = str(proxy_url or "").strip()
    if not raw:
        return ""
    seed_email = str(email or "").strip().lower()
    if not seed_email:
        return raw
    import hashlib
    import re

    sid = hashlib.sha256(f"login-sticky:{seed_email}".encode("utf-8")).hexdigest()[:10]
    out = raw
    # Replace common template placeholders ({session}, {sid}, {rand}, etc.)
    for placeholder in ("{session}", "{SESSION}", "{sid}", "{SID}", "{session_id}", "{SESSION_ID}"):
        if placeholder in out:
            out = out.replace(placeholder, sid)
    if out != raw:
        return out
    # Deterministically rewrite existing rotating session markers in username/query (e.g. -session-xxx / _session-xxx)
    rewritten = re.sub(
        r"([_-](?:session|sessid|sid)[_-])([A-Za-z0-9]+)",
        lambda m: f"{m.group(1)}{sid}",
        raw,
        count=1,
        flags=re.I,
    )
    if rewritten != raw:
        return rewritten
    return raw


def _build_login_fingerprint_for_account(
    email: str,
    proxy: str,
    *,
    account_id: str = "",
    proxy_country: str = "",
    proxy_timezone: str = "",
    sticky_fingerprint: bool = True,
    tls_override: str = "",
    http_client: str = DEFAULT_BACKEND,
) -> tuple[dict[str, str], str]:
    """为单个账号解析与后续测资格/提链/支付一致的指纹和 oai-did。"""
    from .register_profile import apply_proxy_timezone, proxy_region_code

    clean_country = str(proxy_country or "").strip().upper()
    clean_tz = str(proxy_timezone or "").strip()
    eff_region = clean_country or (proxy_region_code(proxy) or "") or "US"
    base_prof, device_id = _pl_attr("resolve_sticky_fingerprint", resolve_sticky_fingerprint)(
        account_id,
        email=email,
        region=eff_region,
        sticky=sticky_fingerprint,
    )
    prof_copy = copy.deepcopy(base_prof)
    apply_proxy_timezone(
        prof_copy,
        proxy,
        geo_country=clean_country or (proxy_region_code(proxy) or None) or prof_copy.region,
        geo_timezone=clean_tz or None,
    )
    adapted = _pl_attr("extractor_profile", extractor_profile)(prof_copy, device_id)
    if tls_override:
        adapted = _pl_attr("apply_tls_override", apply_tls_override)(adapted, tls_override, http_client=http_client)
    return adapted, device_id


def login_batch(
    text: str,
    proxy: str = "",
    *,
    proxy_by_email: dict[str, str] | None = None,
    proxy_meta_by_email: dict[str, dict[str, str]] | None = None,
    account_id_by_email: dict[str, str] | None = None,
    max_workers: int = 3,
    trace: Trace | None = None,
    on_account_log: Callable[[str, str, str], None] | None = None,
    on_account_done: Callable[[dict[str, Any]], None] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    login_runner: Callable[..., dict[str, Any]] | None = None,
    fingerprint_profile: dict[str, str] | None = None,
    sticky_fingerprint: bool = True,
    tls_override: str = "",
    http_client: str = DEFAULT_BACKEND,
    high_entropy_hints: bool = False,
    retry_count: int = DEFAULT_LOGIN_RETRY_COUNT,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
) -> dict[str, Any]:
    """批量协议登录：解析 TXT → 并发登录 → 汇总 accessToken。

    ``proxy_by_email`` 给每个账号指定独占代理（键为小写邮箱）。
    命中时用它，未命中才回落到 ``proxy`` 并按邮箱确定性锁定模板 SID。
    每个账号自动接入 ``fingerprint_store``（支持 ``sticky_fingerprint`` 开关），
    登录成功后将 ``email:<lower>`` 与 JWT ``account_id`` 做别名同步，确保
    登录 / 测资格 / 提链 / 支付全链路复用同一份指纹与 ``oai-did``。
    """
    time_mod = _pl_attr("time", time)
    parse_lines_fn = _pl_attr("parse_account_lines", parse_account_lines)
    default_login_fn = _pl_attr("login_session", login_session)
    lock_proxy_fn = _pl_attr("_lock_single_login_proxy", _lock_single_login_proxy)
    build_fp_fn = _pl_attr("_build_login_fingerprint_for_account", _build_login_fingerprint_for_account)
    bind_alias_fn = _pl_attr("bind_account_fingerprint_alias", bind_account_fingerprint_alias)

    parsed = parse_lines_fn(text)
    results: list[dict[str, Any]] = []
    runner = login_runner or default_login_fn
    bindings = {
        str(k or "").strip().lower(): str(v or "").strip()
        for k, v in (proxy_by_email or {}).items()
        if str(k or "").strip()
    }
    meta_map = {
        str(k or "").strip().lower(): (v if isinstance(v, dict) else {})
        for k, v in (proxy_meta_by_email or {}).items()
        if str(k or "").strip()
    }
    aid_map = {
        str(k or "").strip().lower(): str(v or "").strip()
        for k, v in (account_id_by_email or {}).items()
        if str(k or "").strip() and str(v or "").strip()
    }
    engine = normalize_http_client(http_client)

    valid = [row for row in parsed if row.get("ok") == "true"]
    for row in parsed:
        if row.get("ok") != "true":
            bad_err = row.get("error", "格式错误")
            bad_item = {
                "line": row.get("line", ""),
                "email": row.get("email", ""),
                "ok": False,
                "error": bad_err,
                "logs": [f"[{time_mod.strftime('%H:%M:%S')}] 凭据格式错误：{bad_err}"],
                "elapsed_sec": 0.0,
            }
            results.append(bad_item)
            if callable(on_account_done):
                try:
                    on_account_done(bad_item)
                except Exception:
                    pass

    if not valid:
        return {"ok": True, "total": len(results), "succeeded": 0, "failed": len(results),
                "items": results}

    from concurrent.futures import ThreadPoolExecutor

    def _one(row: dict[str, str]) -> dict[str, Any]:
        started_at = time_mod.monotonic()
        email = row["email"]
        email_lower = email.strip().lower()
        bound = bindings.get(email_lower, "")
        used_proxy = bound or lock_proxy_fn(proxy, email_lower)
        meta = meta_map.get(email_lower) or {}
        known_aid = aid_map.get(email_lower, "")
        row_logs: list[str] = []

        def _push_log(msg: str, *, stage: str = "") -> None:
            safe_msg = _redact(str(msg or ""), row["password"], row["totp_secret"], email).strip()
            if not safe_msg:
                return
            safe_msg = safe_msg[:400]
            line = f"[{time_mod.strftime('%H:%M:%S')}] {safe_msg}"
            row_logs.append(line)
            if len(row_logs) > 80:
                del row_logs[:-80]
            if callable(on_account_log):
                try:
                    on_account_log(email_lower, line, stage or safe_msg[:48])
                except Exception:
                    pass
            if callable(trace):
                try:
                    trace(safe_msg)
                except Exception:
                    pass

        row_fp = dict(fingerprint_profile) if fingerprint_profile is not None else None
        row_did = ""
        if row_fp is None:
            try:
                row_fp, row_did = build_fp_fn(
                    email_lower,
                    used_proxy,
                    account_id=known_aid,
                    proxy_country=str(meta.get("country") or ""),
                    proxy_timezone=str(meta.get("timezone") or ""),
                    sticky_fingerprint=bool(sticky_fingerprint),
                    tls_override=str(tls_override or ""),
                    http_client=engine,
                )
            except Exception:
                row_fp = None
                row_did = ""
        elif tls_override:
            row_fp = _pl_attr("apply_tls_override", apply_tls_override)(row_fp, str(tls_override), http_client=engine)

        fp_id = str((row_fp or {}).get("fingerprint_id") or "")[:16]
        tls_imp = str((row_fp or {}).get("tls_impersonate") or "")
        if callable(cancel_requested) and cancel_requested():
            _push_log("协议登录已手动停止（启动前取消）", stage="已手动停止")
            item = {
                "line": row["line"],
                "email": email,
                "ok": False,
                "canceled": True,
                "error": "登录已手动停止",
                "proxy": _mask_proxy(used_proxy),
                "proxy_bound": bool(bound),
                "fingerprint_id": fp_id,
                "tls": tls_imp,
                "elapsed_sec": 0.0,
                "logs": list(row_logs),
            }
            if callable(on_account_done):
                try:
                    on_account_done(item)
                except Exception:
                    pass
            return item

        meta_parts = [f"代理={_mask_proxy(used_proxy) or '直连'}", f"引擎={engine}"]
        if fp_id:
            meta_parts.append(f"指纹={fp_id}")
        if tls_imp:
            meta_parts.append(f"TLS={tls_imp}")
        _push_log(f"开始协议登录（{'，'.join(meta_parts)}）", stage="初始化会话")

        try:
            runner_kwargs: dict[str, Any] = {
                "device_id": row_did,
                "fingerprint_profile": row_fp,
                "trace": lambda step: _push_log(step, stage=step),
                "http_client": engine,
                "high_entropy_hints": bool(high_entropy_hints),
                "retry_count": retry_count,
                "step_timeout": step_timeout,
            }
            if runner is login_session and cancel_requested is not None:
                runner_kwargs["cancel_requested"] = cancel_requested
            session = runner(
                email,
                row["password"],
                row["totp_secret"],
                used_proxy,
                **runner_kwargs,
            )
            token = str(session.get("accessToken") or "").strip()
            if not token:
                raise ProtocolLoginError("登录成功但未返回 accessToken")
            resolved_aid = account_id_from_access_token(token) or known_aid
            final_did = str(session.get("oai-did") or row_did or "").strip()
            if sticky_fingerprint and resolved_aid:
                try:
                    bind_alias_fn(
                        email_fingerprint_key(email_lower),
                        resolved_aid,
                        device_id=final_did,
                    )
                except Exception:
                    pass
            elapsed = round(time_mod.monotonic() - started_at, 2)
            _push_log(f"协议登录成功，已获取 Access Token（耗时 {elapsed:.1f}s）", stage="登录成功")
            item = {
                "line": row["line"],
                "email": email,
                "ok": True,
                "access_token": token,
                "session_token": str(session.get("sessionToken") or ""),
                "oai_did": final_did,
                "account_id": resolved_aid,
                "expires": str(session.get("expires") or ""),
                "proxy": _mask_proxy(used_proxy),
                "proxy_bound": bool(bound),
                "fingerprint_id": fp_id,
                "tls": tls_imp,
                "elapsed_sec": elapsed,
                "logs": list(row_logs),
            }
        except ProtocolLoginCancelled:
            elapsed = round(time_mod.monotonic() - started_at, 2)
            _push_log(f"协议登录已手动停止（耗时 {elapsed:.1f}s）", stage="已手动停止")
            item = {
                "line": row["line"],
                "email": email,
                "ok": False,
                "canceled": True,
                "error": "登录已手动停止",
                "proxy": _mask_proxy(used_proxy),
                "proxy_bound": bool(bound),
                "fingerprint_id": fp_id,
                "tls": tls_imp,
                "elapsed_sec": elapsed,
                "logs": list(row_logs),
            }
        except Exception as exc:  # noqa: BLE001
            elapsed = round(time_mod.monotonic() - started_at, 2)
            safe_err = _redact(str(exc), row["password"], row["totp_secret"], email)[:300]
            _push_log(f"协议登录失败：{safe_err}（耗时 {elapsed:.1f}s）", stage="登录失败")
            item = {
                "line": row["line"],
                "email": email,
                "ok": False,
                "error": safe_err,
                "proxy": _mask_proxy(used_proxy),
                "proxy_bound": bool(bound),
                "fingerprint_id": fp_id,
                "tls": tls_imp,
                "elapsed_sec": elapsed,
                "logs": list(row_logs),
            }
        if callable(on_account_done):
            try:
                on_account_done(item)
            except Exception:
                pass
        return item

    workers = max(1, min(200, int(max_workers or 3), len(valid)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results.extend(pool.map(_one, valid))

    succeeded = sum(1 for item in results if item.get("ok"))
    return {
        "ok": True,
        "total": len(results),
        "succeeded": succeeded,
        "failed": len(results) - succeeded,
        "items": results,
    }
