"""协议登录挑战与中间页处理模块：账号选择、工作区选择、邮箱 OTP 挑战与 TOTP 2FA 挑战。"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable
from urllib.parse import urlencode, urlparse

from .login_helpers import (
    AUTH,
    DEFAULT_LOGIN_RETRY_COUNT,
    DEFAULT_STEP_TIMEOUT,
    ProtocolLoginError,
    Trace,
    _LANG,
    _SESSION_ID_RE,
    _api_headers,
    _effective_timeout,
    _expect,
    _get_with_retry,
    _json,
    _nav_headers,
    _next_url_from_step_response,
    _page,
    _pl_attr,
    _sleep_cancellable,
    _unified_session_ids_from_cookie,
    _workspace_id,
    totp_code,
)


def _select_callback_account(
    ua: str,
    http: Any,
    referer: str,
    html: str,
    *,
    lang: str = _LANG,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    response_data_out: dict[str, Any] | None = None,
) -> str:
    """处理 auth.openai.com/choose-an-account 中间页（支持从 HTML 或 __Host-unified_session_manifest 提取 us_ 会话 ID）。"""
    auth_base = _pl_attr("AUTH", AUTH)
    ids = list(set(_SESSION_ID_RE.findall(html or "")))
    if not ids:
        ids = _unified_session_ids_from_cookie(http)
    if len(ids) != 1:
        return ""
    session_id = ids[0]
    resp = http.post(
        f"{auth_base}/api/accounts/session/select",
        data=json.dumps({"session_id": session_id}),
        headers=_api_headers(
            ua,
            referer,
            lang=lang,
            origin=auth_base,
            target_path="/api/accounts/session/select",
        ),
        allow_redirects=False,
        timeout=step_timeout,
    )
    if int(getattr(resp, "status_code", 0) or 0) in (404, 405):
        form_headers = _api_headers(ua, referer, json_body=False, lang=lang, origin=auth_base)
        form_headers["accept"] = "application/json, text/html;q=0.9"
        form_headers["content-type"] = "application/x-www-form-urlencoded"
        resp = http.post(
            f"{auth_base}/choose-an-account",
            data=urlencode({"intent": "select", "session_id": session_id}),
            headers=form_headers,
            allow_redirects=False,
            timeout=step_timeout,
        )
    if int(getattr(resp, "status_code", 0) or 0) not in (200, 201, 302, 303):
        return ""
    sel_data = _json(resp)
    if isinstance(response_data_out, dict) and isinstance(sel_data, dict) and sel_data:
        response_data_out.clear()
        response_data_out.update(sel_data)
    nxt = _next_url_from_step_response(resp, referer)
    if nxt and "/choose-an-account" in urlparse(nxt).path:
        return ""
    return nxt


def _select_workspace(
    ua: str,
    http: Any,
    device_id: str,
    referer: str,
    *,
    lang: str = _LANG,
    oai_language: str = "",
    html: str = "",
    step_data: dict[str, Any] | None = None,
    workspace_id: str = "",
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
) -> str:
    del oai_language
    auth_base = _pl_attr("AUTH", AUTH)
    ws = str(workspace_id or "").strip() or _workspace_id(http, html=html, current_url=referer, step_data=step_data)
    if not ws:
        raise ProtocolLoginError("登录后没有找到工作区信息，无法继续授权")
    resp = http.post(
        f"{auth_base}/api/accounts/workspace/select",
        data=json.dumps({"workspace_id": ws}),
        headers=_api_headers(
            ua,
            referer,
            device_id,
            lang=lang,
            origin=auth_base,
            target_path="/api/accounts/workspace/select",
        ),
        timeout=step_timeout,
    )
    _expect(resp, "选择工作区")
    data = _json(resp)
    nxt = _next_url_from_step_response(resp, referer)
    if nxt and "/organization" in nxt:
        holder = data.get("data") if isinstance(data.get("data"), dict) else data
        orgs = [o for o in (holder.get("orgs") or []) if isinstance(o, dict)]
        org = next(
            (o for o in orgs if str(o.get("kind", "")).lower() == "personal"),
            orgs[0] if orgs else None,
        )
        if not org:
            raise ProtocolLoginError("工作区列表为空，无法选择组织")
        projects = org.get("projects") or []
        payload: dict[str, str] = {"org_id": str(org.get("id") or "")}
        if projects and isinstance(projects[0], dict):
            project_id = str(projects[0].get("id") or "")
            if project_id:
                payload["project_id"] = project_id
        resp2 = http.post(
            f"{auth_base}/api/accounts/organization/select",
            data=json.dumps(payload),
            headers=_api_headers(
                ua,
                nxt,
                device_id,
                lang=lang,
                origin=auth_base,
                target_path="/api/accounts/organization/select",
            ),
            timeout=step_timeout,
        )
        _expect(resp2, "选择组织")
        nxt = _next_url_from_step_response(resp2, nxt)
    return nxt


def _trigger_email_otp_send(
    ua: str,
    http: Any,
    referer: str,
    *,
    device_id: str = "",
    lang: str = _LANG,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    say: Trace | None = None,
    prefer_post: bool = False,
) -> tuple[str, float]:
    """触发 OpenAI 发送邮箱 6 位验证码（默认 GET /api/accounts/email-otp/send，重试可优先 POST，遇 405 自动互退）。"""
    auth_base = _pl_attr("AUTH", AUTH)
    time_mod = _pl_attr("time", time)
    otp_referer = referer if "auth.openai.com" in str(referer or "") else f"{auth_base}/email-verification"
    send_url = f"{auth_base}/api/accounts/email-otp/send"
    started_at = time_mod.time() - 1.0
    if callable(say):
        say("触发发送邮箱登录验证码…")

    def _do_get() -> Any:
        return http.get(
            send_url,
            headers=_api_headers(
                ua,
                otp_referer,
                device_id,
                json_body=False,
                lang=lang,
                origin=auth_base,
                target_path="/api/accounts/email-otp/send",
            ),
            timeout=_effective_timeout(step_timeout),
        )

    def _do_post() -> Any:
        return http.post(
            send_url,
            data="{}",
            headers=_api_headers(
                ua,
                otp_referer,
                device_id,
                json_body=True,
                lang=lang,
                origin=auth_base,
                target_path="/api/accounts/email-otp/send",
            ),
            timeout=_effective_timeout(step_timeout),
        )

    if prefer_post:
        resp = _do_post()
        status = int(getattr(resp, "status_code", 0) or 0)
        if status == 405:
            resp = _do_get()
            status = int(getattr(resp, "status_code", 0) or 0)
    else:
        resp = _do_get()
        status = int(getattr(resp, "status_code", 0) or 0)
        if status == 405:
            resp = _do_post()
            status = int(getattr(resp, "status_code", 0) or 0)
    data = _json(resp)
    blob = (
        json.dumps(data, ensure_ascii=False, default=str) + " " + str(getattr(resp, "text", "") or "")[:400]
    ).lower()
    if "account_deactivated" in blob or "deleted or deactivated" in blob:
        raise ProtocolLoginError("账号已被 OpenAI 停用 (account_deactivated)")
    if 200 <= status < 300:
        if callable(say):
            say(f"已触发发送邮箱登录验证码 HTTP {status}")
        _kind, nxt = _page(data)
        if nxt and "auth.openai.com" in nxt:
            return nxt, started_at
        return otp_referer, started_at
    if status == 409:
        if callable(say):
            say("邮箱验证码已处于已发送状态（HTTP 409），继续读取邮件")
        return otp_referer, 0.0
    if status == 429:
        raise ProtocolLoginError("发送邮箱验证码过于频繁（HTTP 429），请稍后重试")
    err = data.get("error")
    err_code = str(err.get("code") or err.get("message") or "") if isinstance(err, dict) else str(err or "")
    if status in (400, 401, 403):
        raise ProtocolLoginError(
            f"触发发送邮箱验证码失败（HTTP {status}{'，' + err_code[:80] if err_code else ''}）"
        )
    if callable(say):
        say(f"触发发送邮箱验证码返回 HTTP {status}{'（' + err_code[:60] + '）' if err_code else ''}，继续尝试读取邮件")
    return otp_referer, started_at


def _complete_email_otp_challenge(
    ua: str,
    http: Any,
    email_otp_provider: Callable[[float], str],
    referer: str,
    *,
    device_id: str = "",
    lang: str = _LANG,
    min_timestamp: float = 0.0,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    trigger_send: bool = False,
    say: Trace | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """纯 HTTP 提交邮箱 6 位验证码（按需先 GET /api/accounts/email-otp/send，再 POST /api/accounts/email-otp/validate）。"""
    auth_base = _pl_attr("AUTH", AUTH)
    time_mod = _pl_attr("time", time)
    trigger_send_fn = _pl_attr("_trigger_email_otp_send", _trigger_email_otp_send)

    otp_referer = referer if "auth.openai.com" in str(referer or "") else f"{auth_base}/email-verification"
    if trigger_send:
        otp_referer, send_ts = trigger_send_fn(
            ua,
            http,
            otp_referer,
            device_id=device_id,
            lang=lang,
            step_timeout=step_timeout,
            say=say,
        )
        # 仅在真正触发新发码（send_ts > 0）时推进基准时间，避免读到旧重试的失效码；
        # 409（沿用先前已发出的码）返回 send_ts=0.0，保留原 min_timestamp。
        if send_ts > 0:
            min_timestamp = max(min_timestamp, send_ts) if min_timestamp else send_ts

    tried_codes: set[str] = set()
    for otp_attempt in range(2):
        if callable(say):
            say("等待邮箱 6 位登录验证码…" if otp_attempt == 0 else "继续等待最新 6 位登录验证码…")
        code = re.sub(r"\D", "", str(email_otp_provider(min_timestamp) or ""))
        if len(code) != 6:
            raise ProtocolLoginError("未获取到有效的 6 位邮箱验证码")
        if code in tried_codes:
            raise ProtocolLoginError("邮箱验证码被拒绝（HTTP 401，wrong_email_otp_code）")
        tried_codes.add(code)
        if callable(say):
            say("已收到邮箱验证码，正在纯 HTTP 提交校验")
        resp = http.post(
            f"{auth_base}/api/accounts/email-otp/validate",
            data=json.dumps({"code": code}),
            headers=_api_headers(
                ua,
                otp_referer,
                device_id,
                lang=lang,
                origin=auth_base,
                target_path="/api/accounts/email-otp/validate",
            ),
            timeout=_effective_timeout(step_timeout),
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        data = _json(resp)
        if status in (400, 401, 403):
            blob = (json.dumps(data, ensure_ascii=False, default=str) + " " + str(getattr(resp, "text", "") or "")[:400]).lower()
            if "account_deactivated" in blob or "deleted or deactivated" in blob:
                raise ProtocolLoginError("账号已被 OpenAI 停用 (account_deactivated)")
            err = data.get("error")
            err_code = str(err.get("code") or err.get("message") or "") if isinstance(err, dict) else str(err or "")
            if status in (400, 401) and "wrong_email_otp_code" in err_code.lower() and otp_attempt == 0:
                if callable(say):
                    say("提交的邮箱验证码被拒（wrong_email_otp_code），主动重发邮箱验证码并推进时间窗口重试…")
                retry_base_ts = time_mod.time() - 1.0
                try:
                    otp_referer, send_ts = trigger_send_fn(
                        ua,
                        http,
                        otp_referer,
                        device_id=device_id,
                        lang=lang,
                        step_timeout=step_timeout,
                        say=say,
                        prefer_post=True,
                    )
                    effective_ts = send_ts if send_ts > 0 else retry_base_ts
                except ProtocolLoginError:
                    raise
                except Exception:
                    effective_ts = retry_base_ts
                min_timestamp = max(min_timestamp, effective_ts) if min_timestamp else effective_ts
                continue
            raise ProtocolLoginError(f"邮箱验证码被拒绝（HTTP {status}{'，' + err_code[:80] if err_code else ''}）")
        _expect(resp, "提交邮箱验证码")
        kind, nxt = _page(data)
        if not nxt:
            nxt = _next_url_from_step_response(resp, otp_referer)
        return kind, nxt, data

    raise ProtocolLoginError("邮箱验证码被拒绝（HTTP 401，wrong_email_otp_code）")


def _complete_totp_challenge(
    ua: str,
    http: Any,
    factor_id: str,
    totp_secret: str,
    referer: str,
    *,
    lang: str = _LANG,
    step_timeout: float = DEFAULT_STEP_TIMEOUT,
    retry_count: int = DEFAULT_LOGIN_RETRY_COUNT,
    device_id: str = "",
    proxy: str = "",
    fingerprint_profile: dict[str, str] | None = None,
    say: Trace | None = None,
    response_data_out: dict[str, Any] | None = None,
    avoid_totp_steps: set[int] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    stop_event: Any = None,
) -> tuple[str, str]:
    """执行标准 Web 2FA 流程：GET mfa-challenge（可重试）→ POST mfa/issue_challenge → POST mfa/verify（跨 30s 步长最多重试 2 步，支持取消）。"""
    del device_id, proxy, fingerprint_profile
    auth_base = _pl_attr("AUTH", AUTH)
    time_mod = _pl_attr("time", time)
    get_retry_fn = _pl_attr("_get_with_retry", _get_with_retry)
    sleep_fn = _pl_attr("_sleep_cancellable", _sleep_cancellable)
    totp_fn = _pl_attr("totp_code", totp_code)

    mfa_url = referer if "/mfa-challenge/" in str(referer or "") else f"{auth_base}/mfa-challenge/{factor_id}"
    get_retry_fn(
        http,
        mfa_url,
        headers=_nav_headers(ua, f"{auth_base}/log-in/password", "same-origin", lang=lang),
        allow_redirects=True,
        timeout=step_timeout,
        retries=retry_count,
    )
    eff_post_timeout = _effective_timeout(step_timeout)
    issue_headers = _api_headers(
        ua,
        mfa_url,
        lang=lang,
        origin=auth_base,
        target_path="/api/accounts/mfa/issue_challenge",
    )
    issue = http.post(
        f"{auth_base}/api/accounts/mfa/issue_challenge",
        data=json.dumps({"type": "totp", "id": factor_id, "force_fresh_challenge": False}),
        headers=issue_headers,
        timeout=eff_post_timeout,
    )
    issue_status = int(getattr(issue, "status_code", 0) or 0)
    if issue_status not in (200, 201, 202, 204, 404, 405):
        _expect(issue, "签发 2FA 挑战")

    verify_headers = _api_headers(
        ua,
        mfa_url,
        lang=lang,
        origin=auth_base,
        target_path="/api/accounts/mfa/verify",
    )
    used_steps: set[int] = set(avoid_totp_steps or ())
    max_totp_steps = 2

    for attempt in range(1, max_totp_steps + 1):
        now_ts = time_mod.time()
        cur_step = int(now_ts // 30)
        remaining = 30.0 - (now_ts % 30.0)
        if cur_step in used_steps or remaining < 3.0:
            wait_sec = max(0.2, remaining + 0.5)
            if callable(say):
                say(f"等待下一个 2FA 时间窗口（约 {wait_sec:.1f}s）…")
            sleep_fn(wait_sec, cancel_requested=cancel_requested, stop_event=stop_event)
            now_ts = time_mod.time()
            cur_step = int(now_ts // 30)
        used_steps.add(cur_step)

        code_val = totp_fn(totp_secret, at=now_ts)
        mv = http.post(
            f"{auth_base}/api/accounts/mfa/verify",
            data=json.dumps({"code": code_val, "type": "totp", "id": factor_id}),
            headers=verify_headers,
            timeout=eff_post_timeout,
        )
        mv_status = int(getattr(mv, "status_code", 0) or 0)
        mv_data = _json(mv)
        if mv_status in (400, 401, 403):
            blob = (json.dumps(mv_data, ensure_ascii=False, default=str) + " " + str(getattr(mv, "text", "") or "")[:400]).lower()
            if "account_deactivated" in blob or "deleted or deactivated" in blob:
                raise ProtocolLoginError("账号已被 OpenAI 停用 (account_deactivated)")
            err = mv_data.get("error")
            code = str(err.get("code") or "") if isinstance(err, dict) else str(err or "")
            non_retryable = any(
                marker in blob
                for marker in ("too_many", "rate_limit", "locked", "blocked", "challenge_expired")
            )
            if attempt < max_totp_steps and not non_retryable:
                if callable(say):
                    say(
                        f"第 {attempt}/{max_totp_steps} 次 2FA 校验被拒（HTTP {mv_status}"
                        f"{'，' + code[:60] if code else ''}），切换下一个 30s 步长重试…"
                    )
                continue
            raise ProtocolLoginError(
                f"2FA 验证码被拒绝（HTTP {mv_status}"
                f"{'，' + code[:60] if code else ''}）"
            )
        _expect(mv, "提交 2FA")
        if isinstance(response_data_out, dict) and isinstance(mv_data, dict) and mv_data:
            response_data_out.clear()
            response_data_out.update(mv_data)
        kind, nxt = _page(mv_data)
        if not nxt:
            nxt = _next_url_from_step_response(mv, mfa_url)
        return kind, nxt

    raise ProtocolLoginError("2FA 验证码被拒绝（超过 30s 步长重试上限）")
