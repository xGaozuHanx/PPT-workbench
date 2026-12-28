"""浏览器 Auth API、Sentinel、工作区选择、邮箱 OTP 与表单控件交互。"""
from __future__ import annotations

from ._common import *
from .infra import (
    ABOUT_YOU_SUBMIT_LOCKS,
    ABOUT_YOU_SUBMIT_LOCKS_GUARD,
    AUTH_CDN_CACHE_EXTS,
    AUTH_CDN_CACHE_HOST,
    AUTH_CDN_CACHE_MAX_FILE_BYTES,
    AUTH_CDN_CACHE_MAX_MEM_ENTRIES,
    AUTH_CDN_CACHE_TTL_SECONDS,
    AUTH_CDN_STATIC_CACHE,
    AccountFatalError,
    BANDWIDTH_BLOCKED_HOSTS,
    CHATGPT_FRONTEND_BLOCK_HOSTS,
    LOGIN_VERIFICATION_MAX_ATTEMPTS,
    LOGIN_VERIFICATION_RESPONSE_TIMEOUT,
    NeedsLogin,
    NeedsUIFallback,
    PageChannelProbe,
    REGISTRATION_ACCOUNT_PROBE_PATHS,
    REGISTRATION_CAPTURE_CHATGPT_PATHS,
    REGISTRATION_PAGE_ALLOWED_API_PATHS,
    RegistrationReadinessError,
    TurnstileGateError,
    _AuthCdnStaticCache,
    _AuthEndpointObserver,
    _is_cacheable_auth_cdn_asset,
    _redact_auth_diagnostic_text,
    ignore_best_effort_error,
    safe_call,
)



class LoginOtpAndFormMixin:

    def _auth_api(self, page, path, method="GET", body=None, form=None, referer=None, extra_headers=None):
        """在 auth.openai.com 页面上用同源 fetch 调认证接口（不依赖渲染的 React 应用）。"""
        headers = {
            "accept": "application/json",
            "origin": AUTH_BASE_URL,
            "referer": referer or (AUTH_BASE_URL + "/"),
        }
        if body is not None:
            headers["content-type"] = "application/json"
        elif form is not None:
            headers["content-type"] = "application/x-www-form-urlencoded"
        if extra_headers:
            headers.update(extra_headers)
        js = """async ({path, method, headers, body, form}) => {
                const opts = { method, credentials: 'include', headers };
                if (body !== null) opts.body = JSON.stringify(body);
                else if (form !== null) opts.body = new URLSearchParams(form).toString();
                const resp = await fetch(path, opts);
                const text = await resp.text();
                let data = null;
                try { data = JSON.parse(text); } catch (_) {}
                return { ok: resp.ok, status: resp.status, text, data };
            }"""
        return page.evaluate(js, {"path": path, "method": method, "headers": headers, "body": body, "form": form})

    def _sentinel_req_via_page(self, page, flow):
        """用页面上下文调 sentinel/req 取证明（Python 算 PoW，不下载 sdk.js）。"""
        did = ""
        try:
            cookies = page.context.cookies(["https://chatgpt.com", "https://auth.openai.com"])
            for c in cookies:
                if c.get("name") == "oai-did":
                    did = str(c.get("value") or "")
                    break
        except Exception as exc:
            ignore_best_effort_error(exc, "sentinel_req_via_page.cookies", getattr(self, "log", None))
        if not did:
            did = str(uuid.uuid4())
        req_token = f"gAAAAAC{generate_sentinel_answer(str(random.random()), '0')}"
        js = """async (payload) => {
            const resp = await fetch('https://sentinel.openai.com/backend-api/sentinel/req', {
                method: 'POST',
                headers: { 'content-type': 'application/json' },
                body: JSON.stringify(payload),
            });
            const text = await resp.text();
            let data = null;
            try { data = JSON.parse(text); } catch (_) {}
            return { ok: resp.ok, status: resp.status, text, data };
        }"""
        try:
            result = page.evaluate(js, {"p": req_token, "id": did, "flow": flow})
        except Exception as exc:
            raise RuntimeError(f"sentinel 要求获取失败: {exc}") from exc
        if not isinstance(result, dict) or not result.get("ok"):
            text = str(result.get("text") if isinstance(result, dict) else result)[:300]
            raise RuntimeError(f"sentinel 要求获取失败: {text}")
        data = result.get("data") or {}
        turnstile = data.get("turnstile") or {}
        if turnstile.get("dx"):
            raise NeedsUIFallback("OpenAI 登录要求 Turnstile 交互验证，切换到浏览器界面")
        pow_spec = data.get("proofofwork") or {}
        proof = None
        if pow_spec.get("required") and pow_spec.get("seed") and pow_spec.get("difficulty"):
            solved = generate_sentinel_answer(str(pow_spec.get("seed") or ""), str(pow_spec.get("difficulty") or ""))
            proof = "gAAAAAB" + solved
        return json.dumps(
            {"p": proof, "t": None, "c": data.get("token"), "id": did, "flow": flow},
            separators=(",", ":"),
        )

    def _authorize_continue_via_api(self, page):
        email_addr = str(getattr(self.account, "email", "") or "")
        sentinel_token = ""
        try:
            sentinel_token = self._sentinel_req_via_page(page, "authorize_continue")
        except NeedsUIFallback:
            raise
        except Exception:
            sentinel_token = ""
        body = {"username": {"kind": "email", "value": email_addr}}
        extra_headers = {}
        if sentinel_token:
            extra_headers["openai-sentinel-token"] = sentinel_token
        resp = self._auth_api(
            page,
            AUTH_AUTHORIZE_CONTINUE_URL,
            method="POST",
            body=body,
            referer=AUTH_BASE_URL + "/log-in",
            extra_headers=extra_headers,
        )
        if not isinstance(resp, dict):
            raise RuntimeError(f"AuthorizeContinue 接口失败: {resp}")
        text = str(resp.get("text") or "")[:500]
        if not resp.get("ok"):
            if "user_already_exists" in text or "already has an account" in text:
                raise NeedsLogin("该邮箱已有 OpenAI 账号")
            raise RuntimeError(f"AuthorizeContinue 接口失败: {text}")
        data = resp.get("data") or {}
        continue_url = data.get("continue_url") or ""
        page._auth_continue_url = continue_url
        return continue_url

    def _send_email_otp_via_api(self, page):
        resp = self._auth_api(
            page,
            AUTH_EMAIL_OTP_SEND_URL,
            method="GET",
            referer=AUTH_BASE_URL + "/log-in",
        )
        if not isinstance(resp, dict):
            raise RuntimeError(f"EmailOtpSend 接口失败: {resp}")
        if not resp.get("ok"):
            text = str(resp.get("text") or "")[:300]
            raise RuntimeError(f"EmailOtpSend 接口失败: {text}")
        data = resp.get("data") or {}
        return data.get("continue_url") or ""

    def _decode_auth_session_workspace(self, page):
        try:
            cookies = page.context.cookies(["https://chatgpt.com", "https://auth.openai.com"])
        except Exception:
            return ""
        raw = ""
        for c in cookies:
            if c.get("name") == "oai-client-auth-session":
                raw = str(c.get("value") or "")
                break
        if not raw:
            return ""
        cleaned = unquote(raw).strip().strip('"')
        parts = cleaned.split(".")
        data = None
        for seg in parts[:2]:
            if not seg:
                continue
            try:
                padding = (-len(seg)) % 4
                decoded = base64.urlsafe_b64decode((seg + "=" * padding).encode("ascii"))
                parsed = json.loads(decoded.decode("utf-8"))
                if isinstance(parsed, dict):
                    data = parsed
                    break
            except Exception:
                continue
        if not isinstance(data, dict):
            return ""
        workspaces = data.get("workspaces") or []
        for ws in workspaces:
            if isinstance(ws, dict) and ws.get("kind") != "personal" and ws.get("id"):
                return str(ws.get("id") or "")
        for ws in workspaces:
            if isinstance(ws, dict) and ws.get("id"):
                return str(ws.get("id") or "")
        return ""

    def _select_workspace_via_api(self, page, consent_url):
        workspace_id = self._decode_auth_session_workspace(page)
        if not workspace_id:
            raise RuntimeError("无法从会话 cookie 解析 workspace_id")
        body = {"workspace_id": workspace_id}
        resp = self._auth_api(
            page,
            AUTH_WORKSPACE_SELECT_URL,
            method="POST",
            body=body,
            referer=AUTH_BASE_URL + "/sign-in-with-chatgpt/codex/consent",
        )
        if not isinstance(resp, dict):
            raise RuntimeError(f"WorkspaceSelect 接口失败: {resp}")
        if not resp.get("ok"):
            text = str(resp.get("text") or "")[:300]
            raise RuntimeError(f"WorkspaceSelect 接口失败: {text}")
        data = resp.get("data") or {}
        return data.get("continue_url") or ""

    def _submit_email_code(self, page, min_timestamp):
        self._ensure_flow_alive(page)
        # 1) 等 SPA 首屏渲染出文本（避免空白页直接干等 180 秒邮件）
        if hasattr(page, "inner_text"):
            render_deadline = time.time() + 25
            while time.time() < render_deadline:
                self._ensure_flow_alive(page)
                try:
                    if str(page.inner_text("body") or "").strip():
                        break
                except Exception:
                    break
                try:
                    page.wait_for_timeout(800)
                except Exception:
                    self._wait(0.8)
            # 2) 若账号保存了密码且页面提供密码登录入口，优先切密码登录
            if str(getattr(self.account, "openai_password", "") or "").strip():
                try:
                    if self._switch_to_saved_password_login_if_visible(page):
                        self.log("邮箱验证页已自动切换为密码登录")
                        return True
                except Exception as exc:
                    self.log(f"切密码登录异常: {type(exc).__name__}: {exc}")
            # 3) 仅在已有账号登录路径主动点重发；新号注册刚提交邮箱时 OpenAI 已自动发码，避免重复发码拖慢验证
            if getattr(self, "login_only", False):
                resend_texts = (
                    "Resend email", "Resend code", "Resend",
                    "メールを再送信", "再送信",
                    "重新发送邮件", "重新发送验证码", "发送验证码", "Send code",
                )
                try:
                    if self._click_button_by_text(page, resend_texts) or self._click_visible_text_any(page, resend_texts):
                        self.log("已触发重发 OpenAI 邮箱验证码")
                        safe_call(getattr(page, "wait_for_timeout", None), 1200, context="submit_email_code.page.wait_for_timeout", log_fn=getattr(self, "log", None))
                except Exception as exc:
                    ignore_best_effort_error(exc, "submit_email_code.self._click_button_by_text", getattr(self, "log", None))

        reader = self.otp_reader or self._new_otp_reader()
        self.otp_reader = reader
        self.log("等待 OpenAI 邮箱验证码")
        grace = float(getattr(self, "_otp_timestamp_grace_seconds", 30.0) or 30.0)
        if grace and grace != 30.0:
            code = reader.wait_for_code(
                float(min_timestamp or 0.0),
                timestamp_grace_seconds=grace,
            )
        else:
            code = reader.wait_for_code(float(min_timestamp or 0.0))
        self._ensure_flow_alive(page)
        code = str(code or "").strip()
        if not code:
            raise RuntimeError("等待 OpenAI 邮箱验证码超时")
        selectors = (
            'input[autocomplete="one-time-code"]', 'input[inputmode="numeric"]',
            'input[type="tel"]', 'input[name="code"]',
        )
        with _AuthEndpointObserver(page, "/api/accounts/email-otp/validate") as otp_observer, _AuthEndpointObserver(
            page,
            "/backend-api/sentinel/",
            target_host="sentinel.openai.com",
            method=None,
            prefix=True,
        ) as sentinel_observer:
            deadline = time.time() + 45
            filled = False
            while time.time() < deadline and not filled:
                self._ensure_flow_alive(page)
                targets = self._visible_inputs(page, selectors)
                if targets:
                    try:
                        filled = bool(self._fill_first_visible(page, selectors, code))
                    except Exception:
                        filled = False
                if not filled:
                    self._wait(1)
            if not filled:
                summary = self._auth_page_debug_summary(page) if hasattr(self, "_auth_page_debug_summary") else ""
                raise RuntimeError(f"页面未找到验证码输入框（已轮询等待 45 秒）URL={getattr(page, 'url', '')}；页面摘要: {summary}")
            self._ensure_flow_alive(page)
            # 若输入 6 位码后前端已自动发起 email-otp/validate，不再重复点击 Continue
            if not otp_observer.started and not otp_observer.has_success:
                self._click_continue(page)
            # 观察浏览器原生 email-otp/validate 与 Sentinel 预检：
            # 只要原生验证在途、已返回 2xx/4xx，或前端正在加载/计算 Sentinel，就绝不抢发接口验证，
            # 避免与原生提交竞态双发导致 OpenAI 返回 HTTP 409 invalid_state 污染整个注册会话。
            should_call_api = not hasattr(page, "url")
            if not should_call_api:
                wait_started = time.time()
                idle_deadline = wait_started + 12.0
                inflight_deadline = wait_started + 28.0
                while True:
                    self._ensure_flow_alive(page)
                    try:
                        cur_u = str(page.url or "").lower()
                    except Exception:
                        cur_u = ""
                    if cur_u and "email-verification" not in cur_u:
                        should_call_api = False
                        break
                    if otp_observer.has_success:
                        should_call_api = False
                        try:
                            self.log(f"浏览器原生邮箱验证码校验已成功 ({otp_observer.summary()})，等待页面跳转")
                        except Exception as exc:
                            ignore_best_effort_error(exc, "submit_email_code.self.log")
                        break
                    if otp_observer.has_conflict:
                        should_call_api = False
                        try:
                            self.log(f"浏览器原生邮箱验证码校验返回冲突 ({otp_observer.summary()})，不再重复提交")
                        except Exception as exc:
                            ignore_best_effort_error(exc, "submit_email_code.self.log")
                        break
                    if otp_observer.started and not otp_observer.inflight and otp_observer.statuses:
                        if otp_observer.has_client_error:
                            should_call_api = False
                            try:
                                self.log(f"浏览器原生邮箱验证码校验返回客户端错误 ({otp_observer.summary()})，跳过接口重复提交")
                            except Exception as exc:
                                ignore_best_effort_error(exc, "submit_email_code.self.log")
                        else:
                            # 仅在网络断开(status=0)或服务端 5xx 时允许走接口兜底
                            should_call_api = True
                            try:
                                self.log(f"浏览器原生邮箱验证码校验临时失败 ({otp_observer.summary()})，改用接口兜底提交")
                            except Exception as exc:
                                ignore_best_effort_error(exc, "submit_email_code.self.log")
                        break
                    now = time.time()
                    sentinel_busy = bool(sentinel_observer.inflight) or (
                        sentinel_observer.last_activity_at > 0.0
                        and (now - sentinel_observer.last_activity_at) < 5.0
                    )
                    if (otp_observer.started and otp_observer.inflight) or sentinel_busy:
                        if now >= inflight_deadline:
                            should_call_api = False
                            safe_call(self.log, "浏览器原生邮箱验证码或 Sentinel 校验仍在处理中，跳过重复提交并继续等待跳转", context="submit_email_code.self.log")
                            break
                    elif now >= idle_deadline:
                        should_call_api = True
                        break
                    try:
                        page.wait_for_timeout(400)
                    except Exception:
                        self._wait(0.4)
        if should_call_api:
            try:
                self._validate_email_code_api(page, code)
                self.log("已通过接口提交邮箱验证码")
            except Exception as exc:
                try:
                    self.log(f"兜底接口提交邮箱验证码未通过: {_redact_auth_diagnostic_text(str(exc), limit=180)}")
                except Exception as ignored_exc:
                    ignore_best_effort_error(ignored_exc, "submit_email_code.self.log")
        # 4) 优先自然等待 OAuth 回调或新号注册后续页（如 /about-you / /deviceauth/ / /consent），避免强行 page.goto 冲掉授权流
        is_device_auth_context = bool(getattr(self, "_device_auth_flow", False))
        last_seen_url = ""
        if hasattr(page, "url"):
            try:
                last_seen_url = str(page.url or "")
            except Exception:
                last_seen_url = ""
            low_initial = last_seen_url.lower()
            if any(marker in low_initial for marker in ("/deviceauth/", "/codex/device", "/basispoints/device", "deviceauth")):
                is_device_auth_context = True
            chatgpt_host = urlparse(_rw().CHATGPT_BASE_URL).hostname or ""
            callback_deadline = time.time() + 45
            while time.time() < callback_deadline:
                self._ensure_flow_alive(page)
                try:
                    cur_url = str(page.url or "")
                except Exception:
                    cur_url = ""
                last_seen_url = cur_url or last_seen_url
                low_cur = cur_url.lower()
                if any(marker in low_cur for marker in ("/deviceauth/", "/codex/device", "/basispoints/device", "deviceauth")):
                    is_device_auth_context = True
                cur_host = urlparse(cur_url).hostname or ""
                if cur_host == chatgpt_host and self._has_chatgpt_session(page, max_age=1.0):
                    self.log("OAuth 回调已完成，已获得 ChatGPT 会话")
                    return True
                if any(
                    step in low_cur
                    for step in (
                        "/about-you",
                        "/add-phone",
                        "/phone-verification",
                        "/mfa",
                        "/create-account/password",
                        "/deviceauth/",
                        "/consent",
                        "/choose-an-account",
                        "/sign-in-with-chatgpt/",
                    )
                ):
                    self.log(f"邮箱验证已推进到下一步: {cur_url}")
                    return True
                try:
                    page.wait_for_timeout(350)
                except Exception:
                    self._wait(0.35)
        if not hasattr(page, "goto"):
            return True
        if is_device_auth_context or any(
            marker in last_seen_url.lower()
            for marker in ("/deviceauth/", "/codex/device", "/basispoints/device", "/consent", "/sign-in-with-chatgpt/")
        ):
            self.log("设备码/授权上下文内邮箱验证等待结束，保持当前页面不强跳 ChatGPT")
            return True
        if self.low_traffic_api:
            try:
                page.goto(_rw().CHATGPT_BASE_URL, wait_until="commit", timeout=90000)
                self.log("已跳到 ChatGPT 域名，采用省流量模式（不加载前端，仅建立会话）")
            except Exception as exc:
                ignore_best_effort_error(exc, "submit_email_code.page.goto", getattr(self, "log", None))
        else:
            try:
                page.goto(_rw().CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=90000)
                self.log("已跳到 ChatGPT 域名并加载前端，继续后续浏览器操作")
            except Exception as exc:
                ignore_best_effort_error(exc, "submit_email_code.page.goto", getattr(self, "log", None))
            safe_call(getattr(page, "evaluate", None), "window.stop()", context="submit_email_code.page.evaluate", log_fn=getattr(self, "log", None))
        return True

    def _validate_email_code_api(self, page, code):
        js = """async ({code}) => {
                        const resp = await fetch('/api/accounts/email-otp/validate', {
                            method: 'POST',
                            credentials: 'include',
                            headers: {
                                accept: 'application/json',
                                'content-type': 'application/json',
                                origin: 'https://auth.openai.com',
                                referer: 'https://auth.openai.com/email-verification',
                            },
                            body: JSON.stringify({ code }),
                        });
                        const text = await resp.text();
                        let data = null;
                        try { data = JSON.parse(text); } catch (_) {}
                        return { ok: resp.ok, status: resp.status, text, data };
                    }"""
        last_err = None
        for attempt in range(1, 4):
            try:
                result = page.evaluate(js, {"code": str(code)})
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if "has been closed" in msg or "Target page" in msg:
                    raise
                if "网络异常" in msg or True:
                    safe_call(self.log, f"邮箱验证码提交遇到网络错误，3 秒后重试 ({attempt}/3): {exc}", context="validate_email_code_api.self.log")
                    self._wait(3)
                    continue
                raise
            if not isinstance(result, dict):
                raise RuntimeError(f"EmailOtpValidate 接口失败: {result}")
            if result.get("ok"):
                data = result.get("data") or {}
                continue_url = data.get("continue_url") or ""
                if continue_url:
                    try:
                        page.evaluate("(payload) => { location.href = payload.url; }", {"url": continue_url})
                    except Exception:
                        safe_call(getattr(page, "goto", None), continue_url, wait_until="domcontentloaded", timeout=90000, context="validate_email_code_api.page.goto", log_fn=getattr(self, "log", None))
                return data
            status = int(result.get("status") or 0)
            text = _redact_auth_diagnostic_text(str(result.get("text") or ""), limit=240)
            last_err = f"EmailOtpValidate 接口失败: HTTP {status} {text}".strip()
            if status == 409:
                data = result.get("data") if isinstance(result.get("data"), dict) else {}
                continue_url = str(data.get("continue_url") or "").strip()
                if continue_url:
                    try:
                        page.evaluate("(payload) => { location.href = payload.url; }", {"url": continue_url})
                    except Exception:
                        safe_call(getattr(page, "goto", None), continue_url, wait_until="domcontentloaded", timeout=90000, context="validate_email_code_api.page.goto", log_fn=getattr(self, "log", None))
                    return data
                try:
                    self.log(f"EmailOtpValidate 返回 HTTP 409（验证码已消费或状态冲突），停止重试: {text[:160]}")
                except Exception as exc:
                    ignore_best_effort_error(exc, "validate_email_code_api.self.log")
                break
            if status in (400, 401, 404, 422):
                try:
                    self.log(f"EmailOtpValidate 返回不可重试状态 HTTP {status}，停止重试: {text[:160]}")
                except Exception as exc:
                    ignore_best_effort_error(exc, "validate_email_code_api.self.log")
                break
            is_cf_403 = status == 403 and (
                "just a moment" in text.lower()
                or "cf-mitigated" in text.lower()
                or self._is_cloudflare_challenge(page)
            )
            if status == 403 and not is_cf_403:
                try:
                    self.log(f"EmailOtpValidate 返回 HTTP 403（非 Cloudflare 挑战），停止重试: {text[:160]}")
                except Exception as exc:
                    ignore_best_effort_error(exc, "validate_email_code_api.self.log")
                break
            if (status == 200 and not result.get("ok")) or is_cf_403:
                # Cloudflare challenge
                safe_call(self.log, "EmailOtpValidate 触发 Cloudflare challenge，正在浏览器中打开挑战页并等待放行", context="validate_email_code_api.self.log")
                deadline = time.time() + 120
                while time.time() < deadline:
                    try:
                        if not self._is_cloudflare_challenge(page):
                            break
                    except Exception:
                        break
                    self._wait(2)
                else:
                    raise RuntimeError("EmailOtpValidate 被 Cloudflare 持续拦截。请换更干净的动态代理，或在浏览器里的 Cloudflare 页面手动等待通过后重试。")
                continue
            self._wait(2)
        raise RuntimeError(str(last_err or "EmailOtpValidate 接口失败"))

    def _wait_after_otp_submit(self, page, timeout):
        deadline = time.time() + float(timeout or 30)
        while time.time() < deadline:
            url = ""
            try:
                url = str(page.url or "")
            except Exception as exc:
                ignore_best_effort_error(exc, "wait_after_otp_submit.str", getattr(self, "log", None))
            if "about-you" in url:
                return True
            if "email-verification" not in url:
                safe_call(self.log, "邮箱验证码提交后已打开 ChatGPT 页面，继续等待 session 生效", context="wait_after_otp_submit.self.log")
                return True
            self._wait(1)
        summary = self._auth_page_debug_summary(page) if hasattr(self, "_auth_page_debug_summary") else ""
        raise RuntimeError(f"验证码提交后页面仍停留在邮箱验证页，可能验证码已过期/已使用或页面校验失败。页面内容: {summary}")

    def _has_otp_input(self, page):
        try:
            url = str(page.url or "")
        except Exception:
            url = ""
        if "about-you" in url:
            return False
        selectors = (
            'input[autocomplete="one-time-code"]', 'input[name="code"]',
            'input[aria-label*="code" i]', 'input[placeholder*="code" i]',
            'input[aria-label*="验证码" i]', 'input[placeholder*="验证码" i]',
        )
        try:
            return bool(self._visible_inputs(page, selectors))
        except Exception:
            return False

    def _click_auth_entry_if_visible(self, page):
        js = r"""() => {
                    const visible = (el) => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const enabled = (el) => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                    const labelOf = (el) => [
                        el.textContent || '',
                        el.getAttribute('aria-label') || '',
                        el.getAttribute('title') || '',
                        el.getAttribute('data-testid') || '',
                        el.getAttribute('data-dd-action-name') || '',
                        el.getAttribute('value') || '',
                        el.id || '',
                        el.name || '',
                    ].join(' ').replace(/\s+/g, ' ').trim();
                    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"], input[type="submit"], input[type="button"]'))
                        .filter(el => visible(el) && enabled(el));
                    const target = candidates.find(el => {
                        const text = labelOf(el).toLowerCase();
                        if (/sign\s*out|logout|log\s*out|cancel|back|返回|キャンセル|戻る/.test(text)) return false;
                        return /\blog\s*in\b|\bsign\s*in\b|登录|登入|ログイン|サインイン|continue\s+with\s+email|continue\s+with\s+mail|use\s+email|email\s+login|邮箱|郵箱|メール/.test(text);
                    });
                    if (!target) return null;
                    target.scrollIntoView({ block: 'center', inline: 'center' });
                    target.focus();
                    target.click();
                    return labelOf(target).slice(0, 80);
                }"""
        try:
            label = page.evaluate(js)
        except Exception as exc:
            msg = str(exc)
            if "has been closed" in msg or "Target page" in msg:
                raise
            safe_call(self.log, f"[认证] 点击登录入口失败: {exc}", context="click_auth_entry_if_visible.self.log")
            return False
        if not label:
            return False
        try:
            self.log(f"[认证] 已点击登录/邮箱入口: {str(label)[:160]}")
        except Exception as exc:
            ignore_best_effort_error(exc, "click_auth_entry_if_visible.self.log")
        # SPA 点击后 domcontentloaded 立刻 resolved；改为等 URL 变化或者出现密码/邮箱输入框，
        # 这样主循环能正确进入下一步。
        try:
            start = time.time()
            prev_url = str(page.url or "")
            while time.time() - start < 3:
                time.sleep(0.25)
                try:
                    now_url = str(page.url or "")
                except Exception:
                    break
                if now_url != prev_url:
                    break
                # 同 URL 但邮箱输入框出现了也算成功
                try:
                    has_email = page.locator('input[type="email"], input[name="email"], input[name="username"], input[autocomplete="email"]').first.is_visible(timeout=200)
                    if has_email:
                        break
                except Exception as exc:
                    ignore_best_effort_error(exc, "click_auth_entry_if_visible.is_visible", getattr(self, "log", None))
        except Exception as exc:
            ignore_best_effort_error(exc, "click_auth_entry_if_visible.time.time", getattr(self, "log", None))
        return True

    def _switch_to_saved_password_login_if_visible(self, page):
        if not getattr(self.account, "openai_password", None):
            return False
        password_texts = ['Use password', 'Continue with password', 'Log in with password', 'Sign in with password', '使用密码', '使用密码登录', '密码登录', 'パスワードを使用', 'パスワードで続行', 'パスワードでログイン', 'パスワードでサインイン', 'Password', '密码', 'パスワード', 'Use passkey']
        alt_texts = ['Try another method', 'Try another way', 'Use another method', 'Other methods', '尝试其他方法', '使用其他方式', '其他方式', '他の方法を試す', '別の方法を試す', 'その他の方法', 'Probar otro método']
        try:
            if self._click_button_by_text(page, password_texts):
                self.log("[认证] 检测到已保存 GPT 密码，已切换到密码登录")
                time.sleep(0.6)
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "switch_to_saved_password_login_if_visible.self._click_button_by_text", getattr(self, "log", None))
        url = ""
        try:
            url = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "switch_to_saved_password_login_if_visible.str", getattr(self, "log", None))
        if "email-verification" in url:
            try:
                if self._click_button_by_text(page, alt_texts):
                    time.sleep(0.4)
                    if self._click_button_by_text(page, password_texts):
                        self.log("[认证] 检测到已保存 GPT 密码，已从其他登录方式切换到密码登录")
                        return True
            except Exception as exc:
                ignore_best_effort_error(exc, "switch_to_saved_password_login_if_visible.self._click_button_by_text", getattr(self, "log", None))
        return False

    def _auth_page_debug_summary(self, page):
        js = r"""() => {
                    const visible = (el) => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const textOf = (el) => [
                        el.textContent || '',
                        el.getAttribute('aria-label') || '',
                        el.getAttribute('data-testid') || '',
                        el.getAttribute('name') || '',
                        el.getAttribute('placeholder') || '',
                    ].join(' ').replace(/\s+/g, ' ').trim();
                    const buttons = Array.from(document.querySelectorAll('button, a, [role="button"], input[type="submit"], input[type="button"]'))
                        .filter(visible)
                        .map(textOf)
                        .filter(Boolean)
                        .slice(0, 8);
                    const inputs = Array.from(document.querySelectorAll('input, textarea'))
                        .filter(visible)
                        .map(textOf)
                        .filter(Boolean)
                        .slice(0, 6);
                    return { title: document.title || '', buttons, inputs };
                }"""
        url = ""
        try:
            url = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "auth_page_debug_summary.str", getattr(self, "log", None))
        try:
            info = page.evaluate(js)
        except Exception as exc:
            return f"url={url} debug_error={exc}"
        if not isinstance(info, dict):
            return f"url={url}"
        title = str(info.get("title") or "")[:80]
        buttons = ", ".join(str(b)[:80] for b in (info.get("buttons") or [])[:8])
        inputs = ", ".join(str(i)[:80] for i in (info.get("inputs") or [])[:6])
        return f"url={url} title={title} buttons=[{buttons}] inputs=[{inputs}]"[:120]

    def _fill_email_if_visible(self, page):
        email_addr = str(getattr(self.account, "email", "") or "")
        selectors = (
            'input[type="email"]', 'input[name="email"]', 'input[name="username"]',
            'input[autocomplete="email"]',
        )
        if not email_addr:
            return False
        targets = self._visible_inputs(page, selectors)
        if not targets:
            return False
        if not self._force_fill_locator(targets[0], email_addr):
            return False
        safe_call(self.log, "[认证] 填写邮箱", context="fill_email_if_visible.self.log")
        # auth.openai.com 的 SPA 在 React onChange 后会启用"続行"按钮，
        # 先尝试 Enter 提交表单（更可靠），失败再走按钮选择器。
        try:
            targets[0].press("Enter", timeout=2000)
        except Exception as exc:
            ignore_best_effort_error(exc, "fill_email_if_visible.press", getattr(self, "log", None))
        # 给 SPA 短暂响应窗口，然后再走按钮选择器作为兜底
        try:
            page.wait_for_load_state("networkidle", timeout=1500)
        except Exception:
            time.sleep(0.5)
        try:
            current_url = str(page.url or "")
        except Exception:
            current_url = ""
        # 已离开登录页说明 Enter 成功，无需再点按钮
        if "password" in current_url or "email-verification" in current_url or "/login" not in current_url:
            return True
        self._click_continue(page)
        return True

    def _fill_password_step(self, page):
        """填写密码步骤，返回是否成功"""
        password = str(getattr(self.account, "openai_password", "") or "")
        if not password:
            password = self._generate_password()
            try:
                self.account.openai_password = password
            except Exception as exc:
                ignore_best_effort_error(exc, "fill_password_step.set_openai_password", getattr(self, "log", None))
            safe_call(self.log, "账号需要 GPT 密码步骤，已生成独立 GPT 密码（内容不写入日志）", context="fill_password_step.self.log")
        else:
            safe_call(self.log, "账号需要 GPT 密码步骤，使用已保存的 GPT 密码继续", context="fill_password_step.self.log")
        selectors = ('input[type="password"]', 'input[name="password"]')
        targets = self._visible_inputs(page, selectors)
        if not targets:
            safe_call(self.log, "[密码] 未找到密码输入框，跳过此步骤", context="fill_password_step.self.log")
            return False
        if len(password) < 12:
            password = (password + "Aa1!" * 4)[:12]
        try:
            if not self._force_fill_locator(targets[0], password):
                return False
        except Exception:
            return False
        if not self._click_continue(page):
            safe_call(self.log, "[密码] 未找到继续按钮，跳过此步骤", context="fill_password_step.self.log")
            return False
        return True

    def _has_visible_password(self, page):
        selectors = ('input[type="password"]', 'input[name="password"]')
        try:
            return bool(self._visible_inputs(page, selectors))
        except Exception:
            return False

    def _wait_password_submit_accepted(self, page, timeout):
        """提交已受理信号：提交按钮变 disabled，或密码框从 DOM 上消失。

        auth.openai.com 是 SPA，密码验证期间密码框不会消失也不会跳 URL，
        唯一即时反馈是提交按钮被置灰。用它作为"服务端已受理、别再重填"的判据。
        """
        deadline = time.time() + float(timeout or 10)
        js = """() => {
            const visible = el => el.getClientRects().length > 0 &&
                getComputedStyle(el).visibility !== 'hidden';
            const password = Array.from(document.querySelectorAll('input[type="password"]')).find(visible);
            if (!password) return true;
            const form = password.closest('form');
            if (!form) return false;
            const submit = form.querySelector('button[type="submit"], button:not([type]), input[type="submit"]');
            return Boolean(submit && (submit.disabled || submit.getAttribute('aria-disabled') === 'true' ||
                submit.getAttribute('aria-busy') === 'true'));
        }"""
        while time.time() < deadline:
            self._ensure_flow_alive(page)
            verification = getattr(self, "_login_verification", None)
            if verification and verification.request_started("password"):
                return True  # Sent to the server; only the response can establish validity.
            try:
                if page.evaluate(js):
                    return True
            except Exception as exc:
                ignore_best_effort_error(exc, "wait_password_submit_accepted.page.evaluate", getattr(self, "log", None))
            self._wait(0.2)
        return False

    def _click_password_signup_option(self, page):
        """检测并点击'使用密码注册'选项，优先使用密码而不是验证码"""
        js = r"""({passwordTexts}) => {
            const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
            };
            const enabled = el => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
            const needles = (passwordTexts || []).map(t => String(t || '').toLowerCase()).filter(Boolean);
            const nodes = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(el => visible(el) && enabled(el));
            const target = nodes.find(el => {
                const txt = `${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ').trim().toLowerCase();
                return needles.some(n => txt.includes(n));
            });
            if (!target) return false;
            target.scrollIntoView({ block: 'center', inline: 'center' });
            target.click();
            return true;
        }"""
        password_texts = [
            'Sign up with password', 'Sign up with a password', 'Continue with password',
            'Continue with a password', 'Use password', '使用密码注册', '使用密码继续',
            '用密码注册', 'パスワードで登録', 'パスワードで続行', 'パスワードで続ける',
            'パスワードを使用',
        ]
        try:
            return bool(page.evaluate(js, {"passwordTexts": password_texts}))
        except Exception:
            return False

    def _click_otp_signup_option(self, page):
        """检测并点击'使用一次性验证码注册'选项（当密码注册失败时的回退方案）"""
        js = r"""({otpTexts}) => {
            const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
            };
            const enabled = el => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
            const needles = (otpTexts || []).map(t => String(t || '').toLowerCase()).filter(Boolean);
            const nodes = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(el => visible(el) && enabled(el));
            const target = nodes.find(el => {
                const txt = `${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ').trim().toLowerCase();
                return needles.some(n => txt.includes(n));
            });
            if (!target) return false;
            target.scrollIntoView({ block: 'center', inline: 'center' });
            target.click();
            return true;
        }"""
        otp_texts = [
            'Sign up with one-time code', 'Continue with one-time code', 'Use one-time code',
            'ワンタイムコードでサインアップ', 'ワンタイムコードを使用', '一次性验证码注册',
            '使用验证码注册', '使用验证码继续', 'Código de un solo uso', 'Usar código de un solo uso',
        ]
        try:
            return bool(page.evaluate(js, {"otpTexts": otp_texts}))
        except Exception:
            return False

    def _security_page_text(self, page):
        try:
            return page.locator("body").inner_text(timeout=2000) or ""
        except Exception:
            return ""

    def _click_visible_text_any(self, page, texts):
        for raw in texts:
            for exact in (True, False):
                try:
                    loc = page.get_by_text(raw, exact=exact).first
                    try:
                        count = loc.count()
                    except Exception:
                        count = 0
                    if count <= 0:
                        continue
                    limit = min(count, 12)
                    for i in range(limit):
                        try:
                            item = loc.nth(i)
                            if not item.is_visible(timeout=700):
                                continue
                            try:
                                item.click(timeout=2000)
                            except Exception:
                                try:
                                    item.click(timeout=4000, force=True)
                                except Exception:
                                    continue
                            try:
                                self.log(f"账号安全设置页面已点击文本入口: {str(raw)[:32]}")
                            except Exception as exc:
                                ignore_best_effort_error(exc, "click_visible_text_any.self.log")
                            return True
                        except Exception:
                            continue
                except Exception:
                    continue
        return False
