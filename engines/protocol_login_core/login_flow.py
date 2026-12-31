"""协议登录主状态机模块：授权回调跳转追踪（_walk_to_chatgpt）与完整登录流程（login_session）。"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

from .http_backend import DEFAULT_BACKEND
from .login_challenges import (
    _complete_email_otp_challenge,
    _complete_totp_challenge,
    _select_callback_account,
    _select_workspace,
)
from .login_helpers import (
    AUTH,
    CHATGPT,
    DEFAULT_LOGIN_RETRY_COUNT,
    DEFAULT_STEP_TIMEOUT,
    MAX_HOPS,
    ProtocolLoginCancelled,
    ProtocolLoginError,
    Trace,
    _CHATGPT_HOSTS,
    _LANG,
    _SESSION_COOKIE,
    _api_headers,
    _cookie,
    _effective_timeout,
    _ensure_authorize_context,
    _expect,
    _extract_auth_page,
    _get_with_retry,
    _has_session_cookie,
    _is_about_you_step,
    _is_chatgpt_auth_login_landing,
    _is_mfa_challenge,
    _is_workspace_interstitial_path,
    _json,
    _lang_pair,
    _mfa_challenge,
    _nav_headers,
    _next_url_from_step_response,
    _page,
    _pl_attr,
    _read_session_cookies,
    _redact,
    _safe_url_tag,
    _seed_device_cookie,
    _workspace_id,
    create_login_session,
    export_storage_state_json,
)


def _walk_to_chatgpt(
    ua: str,
    http: Any,
    device_id: str,
    start: str,
    trace: Trace,
    *,
    lang: str = _LANG,
    oai_language: str = "",
    totp_secret: str = "",
    email_otp_provider: Callable[[float], str] | None = None,
    otp_min_timestamp: float = 0.0,
    initial_step_data: dict[str, Any] | None = None,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    retry_count: int = DEFAULT_LOGIN_RETRY_COUNT,
    avoid_totp_steps: set[int] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    auth_base = _pl_attr("AUTH", AUTH)
    max_hops = _pl_attr("MAX_HOPS", MAX_HOPS)
    time_mod = _pl_attr("time", time)
    get_retry_fn = _pl_attr("_get_with_retry", _get_with_retry)
    complete_email_otp_fn = _pl_attr("_complete_email_otp_challenge", _complete_email_otp_challenge)
    complete_totp_fn = _pl_attr("_complete_totp_challenge", _complete_totp_challenge)
    select_account_fn = _pl_attr("_select_callback_account", _select_callback_account)
    select_workspace_fn = _pl_attr("_select_workspace", _select_workspace)

    url = str(start or "").strip()
    if url.startswith("/"):
        url = urljoin(auth_base + "/", url)
    visited_interstitials: set[str] = set()
    mfa_resolved = False
    email_otp_resolved = False
    prev_host = urlparse(auth_base).netloc
    referer = auth_base + "/"
    hops: list[str] = []
    last_url = url
    last_status = 0

    for _ in range(max_hops):
        if not url:
            return {"hops": hops, "last_url": last_url, "last_status": last_status, "mfa_resolved": mfa_resolved}
        if url.startswith("/"):
            base = f"https://{prev_host}/" if prev_host else auth_base + "/"
            url = urljoin(base, url)
        parts = urlparse(url)
        host = (parts.netloc or "").lower()
        path = parts.path or "/"
        site = "same-origin" if host == prev_host else "cross-site"

        resp = get_retry_fn(
            http,
            url,
            headers=_nav_headers(ua, referer, site, lang=lang),
            allow_redirects=False,
            timeout=step_timeout,
            retries=retry_count,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        last_url = url
        last_status = status
        hops.append(f"{_safe_url_tag(url)}:{status}")

        loc = str(resp.headers.get("Location") or resp.headers.get("location") or "").strip()
        if status in (301, 302, 303, 307, 308) and loc:
            next_url = urljoin(url, loc)
            next_parts = urlparse(next_url)
            next_qs = parse_qs(next_parts.query or "", keep_blank_values=False)
            if (next_parts.netloc or "").lower() in _CHATGPT_HOSTS and next_qs.get("error"):
                err_code = re.sub(r"[^A-Za-z0-9_.\-]", "", str(next_qs["error"][0]))[:48]
                hops.append(f"{_safe_url_tag(next_url)}:redirect")
                raise ProtocolLoginError(
                    f"授权回调被 ChatGPT 拒绝（{err_code or 'OAuthError'}，落点：{_safe_url_tag(next_url)}）"
                )
            trace(f"回调跳转 {len(hops)}：{_safe_url_tag(url)} (HTTP {status}) -> {_safe_url_tag(next_url)}")
            referer = f"{parts.scheme or 'https'}://{host}/" if host else referer
            prev_host = host or prev_host
            url = next_url
            continue

        if host in _CHATGPT_HOSTS:
            if status >= 400:
                raise ProtocolLoginError(
                    f"授权回调 ChatGPT 失败 HTTP {status}（落点：{_safe_url_tag(url)}）"
                )
            trace(f"授权回调已到达 ChatGPT（{len(hops)} 跳，HTTP {status}）")
            return {"hops": hops, "last_url": last_url, "last_status": last_status, "mfa_resolved": mfa_resolved}

        if _is_about_you_step(url):
            raise ProtocolLoginError(
                f"登录后进入注册资料页（{_safe_url_tag(url)}），该账号未完成完整注册或被路由至注册流"
            )
        if "/email-verification" in path.lower() or "email-otp" in path.lower():
            if callable(email_otp_provider) and not email_otp_resolved:
                email_otp_resolved = True
                _ek, e_next, e_data = complete_email_otp_fn(
                    ua,
                    http,
                    email_otp_provider,
                    url,
                    device_id=device_id,
                    lang=lang,
                    min_timestamp=otp_min_timestamp or (time_mod.time() - 15.0),
                    step_timeout=step_timeout,
                    trigger_send=("email-otp/send" in path.lower()),
                    say=trace,
                )
                if isinstance(e_data, dict) and e_data:
                    initial_step_data = e_data
                if e_next:
                    referer = url
                    prev_host = host or prev_host
                    url = e_next
                    continue
            raise ProtocolLoginError(
                f"登录后 OpenAI 要求邮箱验证码（{_safe_url_tag(url)}），未配置邮箱取码器或校验后未跳转"
            )

        # 中途重定向落入 /mfa-challenge/<id>：补做一次 TOTP 挑战
        if "/mfa-challenge/" in path.lower() and totp_secret and not mfa_resolved:
            fid = _mfa_challenge(url, _json(resp))
            if fid:
                mfa_resolved = True
                trace("提交 2FA 验证码")
                mfa_data: dict[str, Any] = {}
                mfa_kind, mfa_next = complete_totp_fn(
                    ua,
                    http,
                    fid,
                    totp_secret,
                    url,
                    lang=lang,
                    step_timeout=step_timeout,
                    retry_count=retry_count,
                    say=trace,
                    response_data_out=mfa_data,
                    avoid_totp_steps=avoid_totp_steps,
                    cancel_requested=cancel_requested,
                )
                if mfa_data:
                    initial_step_data = mfa_data
                if "email" in mfa_kind or "/email-verification" in mfa_next.lower() or "email-otp" in mfa_next.lower():
                    if callable(email_otp_provider) and not email_otp_resolved:
                        email_otp_resolved = True
                        trace("2FA 后触发邮箱验证码接力校验")
                        _ek, e_next, e_data = complete_email_otp_fn(
                            ua,
                            http,
                            email_otp_provider,
                            mfa_next or f"{auth_base}/email-verification",
                            device_id=device_id,
                            lang=lang,
                            min_timestamp=otp_min_timestamp or (time_mod.time() - 10.0),
                            step_timeout=step_timeout,
                            trigger_send=("email-otp/send" in mfa_next.lower()),
                            say=trace,
                        )
                        if isinstance(e_data, dict) and e_data:
                            initial_step_data = e_data
                        if e_next:
                            referer = mfa_next or url
                            prev_host = host or prev_host
                            url = e_next
                            continue
                    raise ProtocolLoginError(
                        f"2FA 通过后 OpenAI 要求邮箱验证码（页面：{mfa_kind or _safe_url_tag(mfa_next)}），未配置邮箱取码器或校验后未跳转"
                    )
                if mfa_next:
                    referer = url
                    prev_host = host or prev_host
                    url = mfa_next
                    continue

        if status == 200 and host.endswith("auth.openai.com") and url not in visited_interstitials:
            norm_path = path.rstrip("/") or "/"
            html = str(getattr(resp, "text", "") or "")
            if norm_path == "/choose-an-account":
                visited_interstitials.add(url)
                trace("选择账号会话")
                sel_data: dict[str, Any] = {}
                nxt = select_account_fn(
                    ua, http, url, html, lang=lang, step_timeout=step_timeout, response_data_out=sel_data
                )
                if sel_data:
                    initial_step_data = sel_data
                if nxt:
                    referer = url
                    prev_host = host or prev_host
                    url = nxt
                    continue
            elif _is_workspace_interstitial_path(norm_path):
                visited_interstitials.add(url)
                ws = _workspace_id(http, html=html, current_url=url, step_data=initial_step_data)
                if ws:
                    trace("选择工作区")
                    nxt = select_workspace_fn(
                        ua,
                        http,
                        device_id,
                        url,
                        lang=lang,
                        oai_language=oai_language,
                        html=html,
                        step_data=initial_step_data,
                        step_timeout=step_timeout,
                    )
                    if nxt:
                        referer = url
                        prev_host = host or prev_host
                        url = nxt
                        continue

        return {"hops": hops, "last_url": last_url, "last_status": last_status, "mfa_resolved": mfa_resolved}
    raise ProtocolLoginError(f"授权重定向次数过多，未能回到 ChatGPT（最后：{_safe_url_tag(last_url)}）")


@dataclass
class _LoginFlowContext:
    """Shared runtime parameters and monkeypatch-aware callables for one ``login_session`` call."""

    email: str
    password: str
    totp_secret: str
    proxy: str
    did: str
    session_logging_id: str
    fingerprint_profile: dict[str, str] | None
    eff_retries: int
    eff_timeout: float
    eff_post_timeout: float
    auth_base: str
    chatgpt_base: str
    time_mod: Any
    get_retry_fn: Callable[..., Any]
    complete_totp_fn: Callable[..., Any]
    complete_email_otp_fn: Callable[..., Any]
    walk_fn: Callable[..., Any]
    export_state_fn: Callable[..., Any]
    say: Trace
    cancel_requested: Callable[[], bool] | None
    email_otp_provider: Callable[[float], str] | None
    avoid_totp_steps: set[int] | None
    http: Any = None
    ua: str = ""
    accept_lang: str = _LANG
    oai_lang: str = ""

    def check_cancel(self) -> None:
        if callable(self.cancel_requested) and self.cancel_requested():
            raise ProtocolLoginCancelled("登录已手动停止")

    def auth_headers(self, referer: str, *, target: str = "") -> dict[str, str]:
        return _api_headers(
            self.ua,
            referer,
            self.did,
            lang=self.accept_lang,
            origin=self.auth_base,
            target_path=target,
        )


def _prepare_login_flow_context(
    email: str,
    password: str,
    totp_secret: str,
    proxy: str,
    *,
    device_id: str,
    fingerprint_profile: dict[str, str] | None,
    trace: Trace | None,
    cancel_requested: Callable[[], bool] | None,
    session_factory: Callable[..., Any] | None,
    http_client: str,
    high_entropy_hints: bool,
    retry_count: int,
    step_timeout: float,
    email_otp_provider: Callable[[float], str] | None,
    avoid_totp_steps: set[int] | None,
) -> _LoginFlowContext:
    """Validate inputs, resolve ``_pl_attr`` hooks, and open the HTTP client session."""
    say: Trace = trace or (lambda _step: None)
    if callable(cancel_requested) and cancel_requested():
        raise ProtocolLoginCancelled("登录已手动停止")

    clean_email = (email or "").strip()
    clean_password = str(password or "")
    clean_totp = str(totp_secret or "").strip()
    if not clean_email:
        raise ProtocolLoginError("缺少邮箱")
    if not clean_password and not callable(email_otp_provider):
        raise ProtocolLoginError("缺少密码且未提供邮箱验证码读取器")

    did = str(device_id or "").strip() or str(uuid.uuid4())
    eff_retries = max(0, min(5, int(retry_count)))
    eff_timeout = max(5.0, min(120.0, float(step_timeout or DEFAULT_STEP_TIMEOUT)))
    create_sess_fn = _pl_attr("create_login_session", create_login_session)
    if session_factory is not None:
        http = session_factory(proxy, device_id=did, fingerprint_profile=fingerprint_profile)
    else:
        http = create_sess_fn(
            proxy,
            device_id=did,
            fingerprint_profile=fingerprint_profile,
            http_client=http_client,
            high_entropy_hints=high_entropy_hints,
        )
    ua = str(getattr(http, "headers", {}).get("user-agent") or "").strip() or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36"
    )
    accept_lang, oai_lang = _lang_pair(fingerprint_profile)
    _seed_device_cookie(http, did, include_auth_domain=True)
    return _LoginFlowContext(
        email=clean_email,
        password=clean_password,
        totp_secret=clean_totp,
        proxy=proxy,
        did=did,
        session_logging_id=str(uuid.uuid4()),
        fingerprint_profile=fingerprint_profile,
        eff_retries=eff_retries,
        eff_timeout=eff_timeout,
        eff_post_timeout=_effective_timeout(eff_timeout),
        auth_base=_pl_attr("AUTH", AUTH),
        chatgpt_base=_pl_attr("CHATGPT", CHATGPT),
        time_mod=_pl_attr("time", time),
        get_retry_fn=_pl_attr("_get_with_retry", _get_with_retry),
        complete_totp_fn=_pl_attr("_complete_totp_challenge", _complete_totp_challenge),
        complete_email_otp_fn=_pl_attr("_complete_email_otp_challenge", _complete_email_otp_challenge),
        walk_fn=_pl_attr("_walk_to_chatgpt", _walk_to_chatgpt),
        export_state_fn=_pl_attr("export_storage_state_json", export_storage_state_json),
        say=say,
        cancel_requested=cancel_requested,
        email_otp_provider=email_otp_provider,
        avoid_totp_steps=avoid_totp_steps,
        http=http,
        ua=ua,
        accept_lang=accept_lang,
        oai_lang=oai_lang,
    )


def _fetch_openai_authorize_url(ctx: _LoginFlowContext) -> str:
    """Warm up chatgpt.com, fetch NextAuth CSRF token, and obtain the OpenAI authorize URL."""
    ctx.check_cancel()
    ctx.say("打开登录页")
    landing_resp = ctx.get_retry_fn(
        ctx.http,
        f"{ctx.chatgpt_base}/",
        headers=_nav_headers(ctx.ua, ctx.chatgpt_base + "/", "none", lang=ctx.accept_lang),
        allow_redirects=True,
        timeout=ctx.eff_timeout,
        retries=ctx.eff_retries,
    )
    ctx.say(f"登录页响应 HTTP {int(getattr(landing_resp, 'status_code', 0) or 0)}")

    ctx.check_cancel()
    ctx.say("获取授权地址")
    csrf_resp = ctx.get_retry_fn(
        ctx.http,
        f"{ctx.chatgpt_base}/api/auth/csrf",
        headers=_api_headers(
            ctx.ua,
            f"{ctx.chatgpt_base}/",
            json_body=False,
            lang=ctx.accept_lang,
            origin=ctx.chatgpt_base,
        ),
        allow_redirects=True,
        timeout=ctx.eff_timeout,
        retries=ctx.eff_retries,
    )
    _expect(csrf_resp, "获取 csrf")
    csrf = str(_json(csrf_resp).get("csrfToken") or "")
    if not csrf:
        raise ProtocolLoginError("没有拿到 csrf 令牌")

    form_headers = _api_headers(
        ctx.ua,
        f"{ctx.chatgpt_base}/",
        json_body=False,
        lang=ctx.accept_lang,
        origin=ctx.chatgpt_base,
    )
    form_headers["content-type"] = "application/x-www-form-urlencoded"
    signin_url = (
        f"{ctx.chatgpt_base}/api/auth/signin/openai?"
        + urlencode(
            {
                "prompt": "login",
                "ext-oai-did": ctx.did,
                "auth_session_logging_id": ctx.session_logging_id,
                "screen_hint": "login",
                "login_hint": ctx.email,
            }
        )
    )
    signin = ctx.http.post(
        signin_url,
        data={"csrfToken": csrf, "callbackUrl": f"{ctx.chatgpt_base}/", "json": "true"},
        headers=form_headers,
        timeout=ctx.eff_post_timeout,
    )
    _expect(signin, "获取授权地址")
    auth_url = str(
        _json(signin).get("url")
        or signin.headers.get("Location")
        or signin.headers.get("location")
        or ""
    ).strip()
    if not auth_url:
        raise ProtocolLoginError("没有拿到 OpenAI 授权地址")
    auth_url = _ensure_authorize_context(
        auth_url,
        ctx.did,
        ctx.session_logging_id,
        ctx.email,
        screen_hint="login",
        prompt="login",
    )
    ctx.say(f"授权地址已获取 -> {_safe_url_tag(auth_url)}")
    return auth_url


def _enter_openai_auth_page(ctx: _LoginFlowContext, auth_url: str) -> tuple[str, int]:
    """Navigate into auth.openai.com, guard against Cloudflare/403/NextAuth fallback, and sync ``oai-did``."""
    ctx.check_cancel()
    ctx.say("进入 OpenAI 登录")
    auth_resp = ctx.get_retry_fn(
        ctx.http,
        auth_url,
        headers=_nav_headers(ctx.ua, ctx.chatgpt_base + "/", "cross-site", lang=ctx.accept_lang),
        allow_redirects=True,
        timeout=ctx.eff_timeout,
        retries=ctx.eff_retries,
    )
    current_auth_url = str(getattr(auth_resp, "url", "") or auth_url)
    auth_status = int(getattr(auth_resp, "status_code", 0) or 0)
    ctx.say(f"授权页响应 HTTP {auth_status} -> {_safe_url_tag(current_auth_url)}")
    if auth_status <= 0:
        ctx.say("授权页返回 HTTP 0（重定向链路可能未完整返回状态码），继续尝试提交邮箱")
    elif auth_status >= 400:
        hdrs = getattr(auth_resp, "headers", None) or {}
        cf_mitigated = str(hdrs.get("cf-mitigated") or hdrs.get("CF-Mitigated") or "").strip().lower()
        body_head = str(getattr(auth_resp, "text", "") or "")[:600].lower()
        if (
            cf_mitigated
            or "just a moment" in body_head
            or "cloudflare" in body_head
            or "cf-browser-verification" in body_head
        ):
            raise ProtocolLoginError(
                f"授权页被 Cloudflare 拦截 (HTTP {auth_status})，当前出口 IP 不可用，请更换干净节点或改用浏览器导入 AT"
            )
        if auth_status == 403:
            raise ProtocolLoginError(
                f"进入 OpenAI 登录被拒 (HTTP 403，落点：{_safe_url_tag(current_auth_url)})，当前出口 IP 或指纹受限，请更换节点重试"
            )
        _expect(auth_resp, "进入 OpenAI 登录")
    if ("/email-verification" in current_auth_url.lower() or "email-otp" in current_auth_url.lower()) and ctx.password:
        ctx.say("授权页默认落点为邮箱验证页，继续尝试密码 + 2FA 流程")
    if _is_chatgpt_auth_login_landing(current_auth_url):
        raise ProtocolLoginError(
            f"授权会话未建立（NextAuth 回落至 {_safe_url_tag(current_auth_url)}），请换节点重试"
        )
    ctx.did = _cookie(ctx.http, "oai-did", domain_suffix="openai.com") or _cookie(ctx.http, "oai-did") or ctx.did
    _seed_device_cookie(ctx.http, ctx.did, include_auth_domain=True)
    return current_auth_url, auth_status


def _submit_email_and_password_steps(
    ctx: _LoginFlowContext,
    current_auth_url: str,
    auth_status: int,
) -> tuple[str, str, dict[str, Any], float, bool]:
    """Run authorize/continue (unless already bound) and password/verify."""
    ctx.check_cancel()
    cont_referer = current_auth_url if "auth.openai.com" in current_auth_url else f"{ctx.auth_base}/log-in"
    current_auth_path = (urlparse(current_auth_url).path or "").lower()
    landed_on_email_verif = "/email-verification" in current_auth_path or "/email-otp" in current_auth_path
    landed_on_password = "/log-in/password" in current_auth_path
    kind = ""
    url = ""
    cont_next = ""

    otp_min_ts = ctx.time_mod.time() - 5.0
    skip_password_for_otp = False
    need_email_otp_send = False
    if landed_on_email_verif or landed_on_password:
        if landed_on_email_verif and not ctx.password and callable(ctx.email_otp_provider):
            skip_password_for_otp = True
            need_email_otp_send = True
            kind = "email_otp_verification"
            url = current_auth_url
            ctx.say("授权页已直达邮箱验证页（无密码账号），准备触发发码并读取邮箱验证码")
        else:
            ctx.say(
                "授权页已绑定邮箱上下文，跳过 authorize/continue 直接切至密码页"
                if landed_on_email_verif
                else "授权页已直接落到密码页，跳过 authorize/continue"
            )
        auth_page_token = _extract_auth_page(current_auth_url)
        if landed_on_password:
            pw_page_url = current_auth_url
        elif auth_page_token:
            pw_page_url = f"{ctx.auth_base}/log-in/password?auth_page={quote(auth_page_token, safe='')}"
        else:
            pw_page_url = f"{ctx.auth_base}/log-in/password"
    else:
        ctx.say("提交邮箱")
        otp_min_ts = ctx.time_mod.time() - 5.0
        cont = ctx.http.post(
            f"{ctx.auth_base}/api/accounts/authorize/continue",
            data=json.dumps({"username": {"kind": "email", "value": ctx.email}, "screen_hint": "login"}),
            headers=ctx.auth_headers(cont_referer, target="/api/accounts/authorize/continue"),
            timeout=ctx.eff_post_timeout,
        )
        _expect(cont, "提交邮箱")
        kind, cont_next = _page(_json(cont))
        if not cont_next:
            cont_next = _next_url_from_step_response(cont, cont_referer)
        ctx.say(f"邮箱校验完成 HTTP {int(getattr(cont, 'status_code', 0) or 0)}（页面：{kind or 'password'}）")
        if (
            ("email" in kind or "/email-verification" in cont_next.lower() or "email-otp/send" in cont_next.lower())
            and not ctx.password
            and callable(ctx.email_otp_provider)
        ):
            skip_password_for_otp = True
            need_email_otp_send = ("email-otp/send" in cont_next.lower()) or (kind == "email_otp_send")
            url = cont_next or f"{ctx.auth_base}/email-verification"
        elif kind and kind not in ("login_password", "password", "login"):
            ctx.say(f"邮箱页返回 {kind}，继续按密码流程尝试")
        auth_page_token = _extract_auth_page(cont_next) or _extract_auth_page(current_auth_url)
        if cont_next and "/log-in/password" in cont_next.lower():
            pw_page_url = cont_next
        elif auth_page_token:
            pw_page_url = f"{ctx.auth_base}/log-in/password?auth_page={quote(auth_page_token, safe='')}"
        else:
            pw_page_url = f"{ctx.auth_base}/log-in/password?email={quote(ctx.email, safe='@')}"

    pv_data: dict[str, Any] = {}
    if not skip_password_for_otp:
        if not ctx.password:
            raise ProtocolLoginError("OpenAI 要求密码登录，但账号未配置 GPT 密码")
        ctx.check_cancel()
        ctx.say(f"预热密码页 -> {_safe_url_tag(pw_page_url)}")
        if landed_on_password:
            pw_referer = current_auth_url
            ctx.say(f"密码页就绪 HTTP {auth_status} -> {_safe_url_tag(pw_referer)}")
        else:
            pw_nav = ctx.get_retry_fn(
                ctx.http,
                pw_page_url,
                headers=_nav_headers(ctx.ua, cont_referer, "same-origin", lang=ctx.accept_lang),
                allow_redirects=True,
                timeout=ctx.eff_timeout,
                retries=ctx.eff_retries,
            )
            pw_referer = str(getattr(pw_nav, "url", "") or f"{ctx.auth_base}/log-in/password")
            ctx.say(f"密码页就绪 HTTP {int(getattr(pw_nav, 'status_code', 0) or 0)} -> {_safe_url_tag(pw_referer)}")

        ctx.check_cancel()
        ctx.say("提交密码")
        otp_min_ts = ctx.time_mod.time() - 5.0
        pv = ctx.http.post(
            f"{ctx.auth_base}/api/accounts/password/verify",
            data=json.dumps({"password": ctx.password}),
            headers=ctx.auth_headers(pw_referer, target="/api/accounts/password/verify"),
            timeout=ctx.eff_post_timeout,
        )
        pv_status = int(getattr(pv, "status_code", 0) or 0)
        pv_data = _json(pv)
        if pv_status in (401, 403):
            pv_err = pv_data.get("error") if isinstance(pv_data, dict) else None
            pv_code = (
                str(pv_err.get("code") or pv_err.get("type") or "").strip()[:60]
                if isinstance(pv_err, dict)
                else str(pv_err or "").strip()[:60]
            )
            ctx.say(f"密码校验被拒 HTTP {pv_status}" + (f"（code={pv_code}）" if pv_code else ""))
            pv_blob = (json.dumps(pv_data, ensure_ascii=False, default=str) + " " + str(getattr(pv, "text", "") or "")[:400]).lower()
            if "account_deactivated" in pv_blob or "deleted or deactivated" in pv_blob:
                raise ProtocolLoginError("账号已被 OpenAI 停用 (account_deactivated)")
            pv_code_low = pv_code.lower()
            can_fallback_email_otp = (
                callable(ctx.email_otp_provider)
                and (
                    pv_code_low in ("invalid_username_or_password", "password_reset_required", "invalid_credentials")
                    or "password_reset_required" in pv_blob
                )
            )
            if can_fallback_email_otp:
                ctx.say(
                    f"密码校验未通过（code={pv_code or pv_status}），账号支持邮箱收码，自动回退邮箱 OTP 登录…"
                )
                otp_min_ts = ctx.time_mod.time() - 5.0
                kind = "email_otp_verification"
                url = f"{ctx.auth_base}/email-verification"
                need_email_otp_send = True
                return kind, url, pv_data, otp_min_ts, need_email_otp_send
            code_hint = f" [{pv_code}]" if pv_code else ""
            raise ProtocolLoginError(f"密码错误或账号被限制（OpenAI 拒绝了密码{code_hint}）")
        _expect(pv, "提交密码")
        kind, url = _page(pv_data)
        if not url:
            url = _next_url_from_step_response(pv, pw_referer)
        ctx.say(f"密码校验通过 HTTP {pv_status}（下一步：{kind or _safe_url_tag(url) or 'callback'}）")

    return kind, url, pv_data, otp_min_ts, need_email_otp_send


def _complete_login_post_password_challenges(
    ctx: _LoginFlowContext,
    *,
    kind: str,
    url: str,
    pv_data: dict[str, Any],
    otp_min_ts: float,
    need_email_otp_send: bool,
) -> tuple[str, str, dict[str, Any] | None, bool]:
    """Handle TOTP 2FA, about-you guard, and email OTP challenges after password verification."""
    mfa_called = False
    step_payload_data: dict[str, Any] | None = pv_data if isinstance(pv_data, dict) else None
    if _is_mfa_challenge(kind, url, pv_data):
        ctx.check_cancel()
        if not ctx.totp_secret:
            raise ProtocolLoginError("账号已开启 2FA，但未提供 TOTP 密钥")
        mfa_called = True
        ctx.say("提交 2FA 验证码")
        challenge = _mfa_challenge(url, pv_data)
        if not challenge:
            raise ProtocolLoginError("没有拿到 2FA 挑战编号")
        mfa_data: dict[str, Any] = {}
        kind, url = ctx.complete_totp_fn(
            ctx.ua,
            ctx.http,
            challenge,
            ctx.totp_secret,
            url or f"{ctx.auth_base}/mfa-challenge/{challenge}",
            lang=ctx.accept_lang,
            step_timeout=ctx.eff_timeout,
            retry_count=ctx.eff_retries,
            device_id=ctx.did,
            proxy=ctx.proxy,
            fingerprint_profile=ctx.fingerprint_profile,
            say=ctx.say,
            response_data_out=mfa_data,
            avoid_totp_steps=ctx.avoid_totp_steps,
            cancel_requested=ctx.cancel_requested,
        )
        if mfa_data:
            step_payload_data = mfa_data
        ctx.say(f"2FA 校验通过（下一步：{kind or _safe_url_tag(url) or 'callback'}）")

    if _is_about_you_step(url, pv_data if not mfa_called else None):
        raise ProtocolLoginError(
            f"登录后进入注册资料页（{_safe_url_tag(url)}），该账号未完成完整注册或被路由至注册流"
        )
    if "email" in kind or "/email-verification" in url.lower() or "email-otp" in url.lower():
        if callable(ctx.email_otp_provider):
            ctx.check_cancel()
            trigger_send = need_email_otp_send or ("email-otp/send" in url.lower())
            kind, url, otp_data = ctx.complete_email_otp_fn(
                ctx.ua,
                ctx.http,
                ctx.email_otp_provider,
                url or f"{ctx.auth_base}/email-verification",
                device_id=ctx.did,
                lang=ctx.accept_lang,
                min_timestamp=otp_min_ts,
                step_timeout=ctx.eff_timeout,
                trigger_send=trigger_send,
                say=ctx.say,
            )
            if isinstance(otp_data, dict) and otp_data:
                step_payload_data = otp_data
            ctx.say(f"邮箱验证码校验通过（下一步：{kind or _safe_url_tag(url) or 'callback'}）")
            if _is_mfa_challenge(kind, url, otp_data if isinstance(otp_data, dict) else None) and not ctx.totp_secret:
                raise ProtocolLoginError("账号已在 OpenAI 开启 2FA，但本地未保存 TOTP 密钥")
        else:
            raise ProtocolLoginError(
                f"{'2FA' if mfa_called else '密码'}通过后 OpenAI 要求邮箱验证码（页面：{kind or _safe_url_tag(url)}），未配置邮箱取码器"
            )

    if not url:
        raise ProtocolLoginError(f"登录后没有下一跳地址（页面：{kind or '未知'}）")
    return kind, url, step_payload_data, mfa_called


def _fetch_and_assemble_login_session(
    ctx: _LoginFlowContext,
    *,
    kind: str,
    url: str,
    current_auth_url: str,
    mfa_called: bool,
    walk_diag: dict[str, Any],
) -> dict[str, Any]:
    """Poll ``/api/auth/session`` for ``accessToken`` and assemble the returned session dict."""
    ctx.check_cancel()
    ctx.say("读取登录态")
    session_headers = _api_headers(
        ctx.ua,
        ctx.chatgpt_base + "/",
        json_body=False,
        lang=ctx.accept_lang,
        origin=ctx.chatgpt_base,
    )
    payload: dict[str, Any] = {}
    access = ""
    max_session_attempts = 4
    for attempt in range(1, max_session_attempts + 1):
        sess = ctx.get_retry_fn(
            ctx.http,
            f"{ctx.chatgpt_base}/api/auth/session",
            headers=session_headers,
            allow_redirects=True,
            timeout=ctx.eff_timeout,
            retries=min(1, ctx.eff_retries),
        )
        _expect(sess, "读取登录态")
        payload = _json(sess)
        access = str(payload.get("accessToken") or "").strip()
        if access:
            ctx.say("已读取登录态 Access Token")
            break
        if not _has_session_cookie(ctx.http) or attempt >= max_session_attempts:
            break
        ctx.say(f"等待登录态 Cookie 同步（第 {attempt}/{max_session_attempts} 次）")
        ctx.time_mod.sleep(1.0)

    if not access:
        hop_list = list(walk_diag.get("hops") or [])
        tail_hops = " -> ".join(hop_list[-4:]) if hop_list else _safe_url_tag(url or current_auth_url)
        cookie_flag = "有" if _has_session_cookie(ctx.http) else "无"
        page_hint = f"，page={kind}" if kind else ""
        body_keys = ",".join(sorted(str(k) for k in payload.keys())[:4]) if payload else "empty"
        raise ProtocolLoginError(
            f"登录完成但没有拿到 accessToken（mfa={'是' if mfa_called else '否'}{page_hint}，session_cookie={cookie_flag}，body={body_keys}，落点：{tail_hops}）"
        )
    session_token, session_cookie_map = _read_session_cookies(ctx.http)
    out_cookies = {**session_cookie_map, "oai-did": ctx.did}
    if session_token and _SESSION_COOKIE not in out_cookies:
        out_cookies[_SESSION_COOKIE] = session_token
    storage_state_json = ctx.export_state_fn(ctx.http)
    return {
        "accessToken": access,
        "access_token": access,
        "sessionToken": session_token,
        "session_json": json.dumps(payload, ensure_ascii=False, indent=2),
        "storage_state_json": storage_state_json,
        "user": payload.get("user") or {},
        "account": payload.get("account") or {},
        "expires": payload.get("expires") or "",
        "authProvider": payload.get("authProvider") or "openai",
        "cookies": out_cookies,
        "oai-did": ctx.did,
        "statsigContext": {"deviceId": ctx.did, "country": ""},
    }


def login_session(
    email: str,
    password: str = "",
    totp_secret: str = "",
    proxy: str = "",
    *,
    device_id: str = "",
    fingerprint_profile: dict[str, str] | None = None,
    trace: Trace | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    session_factory: Callable[..., Any] | None = None,
    http_client: str = DEFAULT_BACKEND,
    high_entropy_hints: bool = False,
    retry_count: int = DEFAULT_LOGIN_RETRY_COUNT,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    email_otp_provider: Callable[[float], str] | None = None,
    avoid_totp_steps: set[int] | None = None,
) -> dict[str, Any]:
    """协议登录，返回包含 accessToken、session_json 与 storage_state_json 的 session 字典。"""
    ctx = _prepare_login_flow_context(
        email,
        password,
        totp_secret,
        proxy,
        device_id=device_id,
        fingerprint_profile=fingerprint_profile,
        trace=trace,
        cancel_requested=cancel_requested,
        session_factory=session_factory,
        http_client=http_client,
        high_entropy_hints=high_entropy_hints,
        retry_count=retry_count,
        step_timeout=step_timeout,
        email_otp_provider=email_otp_provider,
        avoid_totp_steps=avoid_totp_steps,
    )
    try:
        auth_url = _fetch_openai_authorize_url(ctx)
        current_auth_url, auth_status = _enter_openai_auth_page(ctx, auth_url)

        kind = ""
        url = ""
        mfa_called = False
        walk_diag: dict[str, Any] = {"hops": [], "last_url": current_auth_url, "last_status": 0}
        already_on_chatgpt = (urlparse(current_auth_url).netloc or "").lower() in _CHATGPT_HOSTS

        if not already_on_chatgpt:
            kind, url, pv_data, otp_min_ts, need_email_otp_send = _submit_email_and_password_steps(
                ctx, current_auth_url, auth_status
            )
            kind, url, step_payload_data, mfa_called = _complete_login_post_password_challenges(
                ctx,
                kind=kind,
                url=url,
                pv_data=pv_data,
                otp_min_ts=otp_min_ts,
                need_email_otp_send=need_email_otp_send,
            )
            ctx.check_cancel()
            ctx.say("完成授权回调")
            walk_diag = ctx.walk_fn(
                ctx.ua,
                ctx.http,
                ctx.did,
                url,
                ctx.say,
                lang=ctx.accept_lang,
                oai_language=ctx.oai_lang,
                totp_secret=ctx.totp_secret if not mfa_called else "",
                email_otp_provider=ctx.email_otp_provider,
                otp_min_timestamp=otp_min_ts,
                initial_step_data=step_payload_data,
                step_timeout=ctx.eff_timeout,
                retry_count=ctx.eff_retries,
                avoid_totp_steps=ctx.avoid_totp_steps,
                cancel_requested=ctx.cancel_requested,
            )
            if walk_diag.get("mfa_resolved"):
                mfa_called = True

        return _fetch_and_assemble_login_session(
            ctx,
            kind=kind,
            url=url,
            current_auth_url=current_auth_url,
            mfa_called=mfa_called,
            walk_diag=walk_diag,
        )
    except ProtocolLoginError as exc:
        detail = _redact(str(exc), ctx.password, ctx.totp_secret, ctx.email)
        if detail == str(exc):
            raise
        raise ProtocolLoginError(detail) from None
    except Exception as exc:  # noqa: BLE001
        detail = _redact(str(exc), ctx.password, ctx.totp_secret, ctx.email)[:300]
        raise ProtocolLoginError(f"协议登录异常：{type(exc).__name__}: {detail}") from None
    finally:
        close = getattr(ctx.http, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
