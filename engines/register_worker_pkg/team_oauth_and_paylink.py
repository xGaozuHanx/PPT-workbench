"""RT 浏览器授权、设备码浏览器授权、Team SSO 与 Session 提取。"""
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


class TeamOAuthAndPaylinkMixin:

    def authorize_rt_from_saved_session(self, storage_state_json):
        try:
            state = json.loads(storage_state_json)
        except Exception as exc:
            raise RuntimeError("保存的 Session 浏览器状态不是有效 JSON") from exc
        if not isinstance(state, dict) or not state.get("cookies"):
            raise RuntimeError("保存的 Session 浏览器状态缺少 cookies")
        with _rw().sync_playwright() as p:
            self._prepare_fingerprint_for_proxy(self.register_proxy, "RT 授权浏览器代理", check_stripe=False)
            browser, context = self._new_browser_context(p, self.register_proxy, state)
            try:
                page = context.new_page()
                self._log_browser_proxy_status(page, self.register_proxy, "RT 授权")
                try:
                    page.goto(_rw().CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=90000)
                except Exception as exc:
                    ignore_best_effort_error(exc, "authorize_rt_from_saved_session.page.goto", getattr(self, "log", None))
                if not self._has_chatgpt_session(page):
                    raise RuntimeError("保存的 Session 已失效，请重新获取 Session")
                safe_call(self.log, "已加载 Free 账号 Session，开始 OAuth 获取 RT", context="authorize_rt_from_saved_session.self.log")
                return self._authorize_rt_from_browser(context, page)
            finally:
                self._close_browser(context, browser)

    def _authorize_rt_from_browser(self, context, page):
        safe_call(self.log, "在当前 Session 标签页发起 OAuth 授权获取 RT", context="authorize_rt_from_browser.self.log")
        oauth_url = self._prepare_browser_oauth_url()
        safe_call(getattr(page, "goto", None), oauth_url, wait_until="domcontentloaded", timeout=90000, context="authorize_rt_from_browser.page.goto", log_fn=getattr(self, "log", None))
        deadline = time.time() + 180
        code = ""
        last_click_at = 0.0
        while time.time() < deadline:
            self._ensure_flow_alive(page)
            url = ""
            try:
                url = str(page.url or "")
            except Exception as exc:
                ignore_best_effort_error(exc, "authorize_rt_from_browser.str", getattr(self, "log", None))
            extracted = self._extract_oauth_callback_from_url(url)
            if extracted:
                code = extracted
                break
            if "add-phone" in url or "phone-verification" in url:
                raise AccountFatalError("OAuth 要求手机验证，但未找到可自动处理的电话验证页面")
            if time.time() - last_click_at > 3:
                try:
                    if self._click_codex_consent_if_visible(page):
                        safe_call(self.log, "OAuth 批准登录后跳转", context="authorize_rt_from_browser.self.log")
                        last_click_at = time.time()
                except Exception as exc:
                    ignore_best_effort_error(exc, "authorize_rt_from_browser.self._click_codex_consent_if_visible", getattr(self, "log", None))
                try:
                    if self._click_continue(page):
                        safe_call(self.log, "OAuth 授权确认后跳转", context="authorize_rt_from_browser.self.log")
                        last_click_at = time.time()
                except Exception as exc:
                    ignore_best_effort_error(exc, "authorize_rt_from_browser.self._click_continue", getattr(self, "log", None))
            remaining = int(deadline - time.time())
            if remaining % 15 == 0:
                try:
                    self.log(f"OAuth 等待 callback 中，剩余约 {remaining}s，当前 URL: {url[:100]}")
                except Exception as exc:
                    ignore_best_effort_error(exc, "authorize_rt_from_browser.self.log")
            time.sleep(2)
        if not code:
            raise RuntimeError(f"OAuth 授权 180 秒内未到 callback，当前 URL: {url}")
        safe_call(self.log, "已获取 OAuth 授权 code，交换 refresh_token", context="authorize_rt_from_browser.self.log")
        return self._exchange_browser_code_for_token(context, code)

    def authorize_device_code_from_saved_session(
        self,
        storage_state_json,
        user_code,
        *,
        client="codex",
    ):
        from core.device_auth_utils import (
            CODEX_DEVICE_URL,
            OFFICE_DEVICE_URL,
            detect_device_client,
            format_deviceauth_error,
            normalize_device_user_code,
        )

        resolved_client = detect_device_client(user_code, client)
        dashed_code, compact_code = normalize_device_user_code(user_code)
        entry_url = OFFICE_DEVICE_URL if resolved_client == "basispoints" else CODEX_DEVICE_URL

        try:
            state = json.loads(storage_state_json) if isinstance(storage_state_json, str) else storage_state_json
        except Exception as exc:
            raise RuntimeError("保存的 Session 浏览器状态不是有效 JSON") from exc
        if not isinstance(state, dict) or not state.get("cookies"):
            raise RuntimeError("保存的 Session 浏览器状态缺少 cookies，请先执行协议登录")

        with _rw().sync_playwright() as p:
            self._prepare_fingerprint_for_proxy(self.register_proxy, "设备码授权浏览器代理", check_stripe=False)
            browser, context = self._new_browser_context(p, self.register_proxy, state)
            prev_device_auth_flow = getattr(self, "_device_auth_flow", False)
            self._device_auth_flow = True
            try:
                page = context.new_page()
                self._log_browser_proxy_status(page, self.register_proxy, "设备码授权")

                auth_events = []

                def _on_response(resp):
                    try:
                        rurl = str(resp.url or "")
                        if "/api/accounts/deviceauth/authorize_code" not in rurl:
                            return
                        st = int(resp.status or 0)
                        txt = ""
                        body = {}
                        try:
                            txt = resp.text()
                        except Exception:
                            txt = ""
                        try:
                            body = json.loads(txt) if txt else {}
                        except Exception:
                            body = {}
                        auth_events.append({"status": st, "body": body, "text": txt})
                    except Exception as exc:
                        ignore_best_effort_error(exc, "on_response.str")

                page.on("response", _on_response)

                self.log(f"[设备码授权] 浏览器打开设备授权页 ({entry_url} · 设备码 {dashed_code})")
                safe_call(getattr(page, "goto", None), entry_url, wait_until="domcontentloaded", timeout=90000, context="authorize_device_code_from_saved_session.page.goto", log_fn=getattr(self, "log", None))

                deadline = time.time() + 180
                code_submitted = False
                submit_at = 0.0
                last_click_at = 0.0
                last_mfa_at = 0.0
                last_log_at = 0.0
                last_email_at = 0.0
                last_pwd_at = 0.0
                last_otp_at = 0.0
                last_reenter_at = 0.0
                reenter_count = 0
                otp_min_ts = time.time() - 5.0

                while time.time() < deadline:
                    self._ensure_flow_alive(page)

                    if auth_events:
                        ev = auth_events[-1]
                        st = int(ev.get("status") or 0)
                        if 200 <= st < 300:
                            self.log(f"[设备码授权] 浏览器确认设备码 {dashed_code} 成功 (HTTP {st})")
                            new_ss = json.dumps(context.storage_state(), ensure_ascii=False)
                            return {
                                "status": "authorized",
                                "mode": "browser",
                                "user_code": dashed_code,
                                "client": resolved_client,
                                "storage_state_json": new_ss,
                            }
                        msg, _ = format_deviceauth_error(st, ev.get("body"), str(ev.get("text") or ""))
                        raise RuntimeError(msg)

                    url = ""
                    try:
                        url = str(page.url or "")
                    except Exception:
                        url = ""
                    low_url = url.lower()
                    body_text = ""
                    try:
                        body_text = str(self._security_page_text(page) or "")
                    except Exception:
                        body_text = ""
                    low_text = body_text.lower()

                    if any(
                        ok_hint in low_text
                        for ok_hint in (
                            "signed in to codex",
                            "sign in successful",
                            "signed in to chatgpt for office",
                            "you may now close this page",
                        )
                    ):
                        self.log(f"[设备码授权] 浏览器页面显示授权成功 ({dashed_code})")
                        new_ss = json.dumps(context.storage_state(), ensure_ascii=False)
                        return {
                            "status": "authorized",
                            "mode": "browser",
                            "user_code": dashed_code,
                            "client": resolved_client,
                            "storage_state_json": new_ss,
                        }

                    if "add-phone" in low_url or "phone-verification" in low_url:
                        raise AccountFatalError("OpenAI 要求手机验证，无法自动完成设备码授权")

                    if any(
                        hint in low_text
                        for hint in (
                            "enable device code sign-in",
                            "enable device code authorization",
                            "enable device code authentication",
                            "contact your workspace admin to enable device code",
                            "デバイスコードによるサインインを有効",
                            "デバイスコード認証を有効",
                            "设备码登录",
                            "启用设备代码",
                        )
                    ):
                        raise RuntimeError(
                            "该账号尚未在 ChatGPT 安全设置中开启「Codex 设备码登录」(Settings -> Security)，请开启后重试"
                        )

                    if ("/log-in" in low_url or "/create-account" in low_url or "/email-verification" in low_url):
                        acct_email = str(getattr(self.account, "email", "") or "").strip()
                        acct_pwd = str(getattr(self.account, "openai_password", "") or "").strip()
                        handled_login_step = False

                        # 1) Email verification page: prefer switching to password or auto-reading email OTP
                        if "/email-verification" in low_url and time.time() - last_otp_at >= 20:
                            try:
                                if acct_pwd and hasattr(self, "_switch_to_saved_password_login_if_visible"):
                                    if self._switch_to_saved_password_login_if_visible(page):
                                        self.log("[设备码授权] 邮箱验证页已自动切换为密码登录")
                                        last_otp_at = time.time()
                                        handled_login_step = True
                                if not handled_login_step and hasattr(self, "_submit_email_code"):
                                    self.log("[设备码授权] 浏览器遇到邮箱验证码页，尝试自动读取邮箱验证码…")
                                    prev_login_only = getattr(self, "login_only", False)
                                    self.login_only = True
                                    try:
                                        if self._submit_email_code(page, otp_min_ts):
                                            last_otp_at = time.time()
                                            handled_login_step = True
                                    finally:
                                        self.login_only = prev_login_only
                            except Exception as exc:
                                self.log(f"[设备码授权] 浏览器自动处理邮箱验证异常: {exc}")

                        # 2) Password input visible -> fill saved password & submit
                        if not handled_login_step and acct_pwd and time.time() - last_pwd_at >= 12:
                            try:
                                pwd_loc = page.locator('input[type="password"], input[name="password"]')
                                if pwd_loc.count() > 0 and pwd_loc.first.is_visible():
                                    self.log("[设备码授权] 浏览器检测到登录密码页，自动填入密码…")
                                    if self._fill_password_locator(pwd_loc.first, acct_pwd):
                                        otp_min_ts = time.time() - 2.0
                                        self._wait(0.3)
                                        self._click_continue(page)
                                        last_pwd_at = time.time()
                                        handled_login_step = True
                            except Exception as exc:
                                self.log(f"[设备码授权] 浏览器自动填写密码异常: {exc}")

                        # 3) Email input visible on /log-in -> fill email & submit
                        if not handled_login_step and acct_email and "/email-verification" not in low_url and time.time() - last_email_at >= 12:
                            try:
                                em_loc = page.locator('input[type="email"], input[name="email"], input[name="username"], input#email-input')
                                if em_loc.count() > 0 and em_loc.first.is_visible():
                                    self.log("[设备码授权] 浏览器检测到登录页（Session 已过期），自动填入邮箱登录…")
                                    em_loc.first.click()
                                    em_loc.first.fill(acct_email)
                                    otp_min_ts = time.time() - 2.0
                                    self._wait(0.3)
                                    self._click_continue(page)
                                    last_email_at = time.time()
                                    handled_login_step = True
                            except Exception as exc:
                                self.log(f"[设备码授权] 浏览器自动填写邮箱异常: {exc}")

                        if handled_login_step:
                            self._wait(1.5)
                            continue

                        if not acct_email and self.headless:
                            raise RuntimeError(
                                f"浏览器设备码授权停在登录页（{url[:90]}），请先执行纯 HTTP 协议登录刷新 Session"
                            )
                        if time.time() - last_log_at >= 12:
                            self.log(
                                "[设备码授权] 浏览器正在自动登录推进中…"
                                if self.headless
                                else "[设备码授权] 等待在可见浏览器中完成登录…"
                            )
                            last_log_at = time.time()
                        self._wait(1.5)
                        continue

                    if "/mfa-challenge" in low_url and time.time() - last_mfa_at >= 20:
                        try:
                            if self._submit_saved_totp_login_if_visible(page):
                                last_mfa_at = time.time()
                                self._wait(1.5)
                                continue
                        except Exception as exc:
                            raise RuntimeError(f"设备码授权 2FA 提交失败: {exc}") from exc

                    # If browser login landed on chatgpt.com homepage, enable device code auth setting
                    # using the fresh logged-in browser session and navigate back to entry_url.
                    if (
                        "://chatgpt.com" in low_url
                        and "/auth/" not in low_url
                        and not code_submitted
                        and reenter_count < 3
                        and time.time() - last_reenter_at >= 8
                    ):
                        reenter_count += 1
                        last_reenter_at = time.time()
                        try:
                            enable_res = page.evaluate(
                                """async (enableSetting) => {
                                    try {
                                        const sr = await fetch('/api/auth/session', { credentials: 'include' });
                                        if (!sr.ok) return { ok: false, stage: 'session', status: sr.status };
                                        const sj = await sr.json();
                                        const at = (sj && (sj.accessToken || sj.access_token)) || '';
                                        if (!at) return { ok: false, stage: 'no_at', status: sr.status };
                                        let setStatus = 0;
                                        if (enableSetting) {
                                            const pr = await fetch('/backend-api/settings/account_user_setting?feature=enable_device_code_auth&value=true', {
                                                method: 'PATCH',
                                                credentials: 'include',
                                                headers: { 'Authorization': 'Bearer ' + at, 'Accept': 'application/json' },
                                            });
                                            setStatus = pr.status;
                                        }
                                        return { ok: true, has_at: true, set_status: setStatus };
                                    } catch (e) {
                                        return { ok: false, stage: 'err', error: String(e) };
                                    }
                                }""",
                                resolved_client != "basispoints",
                            )
                            if isinstance(enable_res, dict) and enable_res.get("ok"):
                                st_code = enable_res.get("set_status") or 0
                                if st_code:
                                    self.log(
                                        f"[设备码授权] 浏览器登录已进入 ChatGPT，自动开启 enable_device_code_auth (HTTP {st_code})，正在返回设备码授权页…"
                                    )
                                else:
                                    self.log("[设备码授权] 浏览器登录已进入 ChatGPT，正在返回设备码授权页…")
                            else:
                                self.log("[设备码授权] 检测到已跳转至 ChatGPT，正在重新进入设备码授权页…")
                        except Exception:
                            self.log("[设备码授权] 检测到已跳转至 ChatGPT，正在重新进入设备码授权页…")
                        safe_call(getattr(page, "goto", None), entry_url, wait_until="domcontentloaded", timeout=60000, context="authorize_device_code_from_saved_session.page.goto", log_fn=getattr(self, "log", None))
                        self._wait(1.5)
                        continue

                    # On /deviceauth/callback: fill 9-char code boxes and click visible grant button
                    if "/deviceauth/callback" in low_url and not code_submitted:
                        try:
                            first_box = page.locator('input[name="character_1"]')
                            if first_box.count() > 0 and first_box.first.is_visible():
                                self.log(f"[设备码授权] 检测到设备码输入框，开始填入 {dashed_code}…")
                                for idx, ch in enumerate(compact_code, start=1):
                                    box = page.locator(f'input[name="character_{idx}"]')
                                    if box.count() > 0:
                                        box.first.click()
                                        box.first.fill(ch)
                                self._wait(0.35)
                                clicked = page.evaluate(
                                    """() => {
                                        const visible = el => {
                                            if (!el) return false;
                                            const r = el.getBoundingClientRect();
                                            const s = getComputedStyle(el);
                                            return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                                        };
                                        const btns = Array.from(document.querySelectorAll('button[name="decision"][value="grant"]'));
                                        const target = btns.find(el => visible(el) && !el.disabled);
                                        if (!target) return false;
                                        target.scrollIntoView({ block: 'center', inline: 'center' });
                                        target.click();
                                        return true;
                                    }"""
                                )
                                if not clicked:
                                    clicked = self._click_codex_consent_if_visible(page) or self._click_continue(page)
                                if clicked:
                                    code_submitted = True
                                    submit_at = time.time()
                                    self.log(f"[设备码授权] 已点击确认授权按钮，等待 OpenAI 响应…")
                                    self._wait(1.0)
                                    continue
                        except Exception as exc:
                            self.log(f"[设备码授权] 填写设备码重试中: {exc}")

                    if code_submitted and time.time() - submit_at >= 25:
                        alert_text = ""
                        try:
                            al = page.locator('[role="alert"]')
                            if al.count() > 0:
                                alert_text = str(al.first.inner_text() or "").strip()
                        except Exception:
                            alert_text = ""
                        raise RuntimeError(
                            f"提交设备码后 25 秒未收到成功响应"
                            + (f"（页面提示: {alert_text[:160]}）" if alert_text else "")
                        )

                    if not code_submitted and time.time() - last_click_at >= 3:
                        if "/choose-an-account" in low_url:
                            try:
                                email_hint = str(getattr(self.account, "email", "") or "").strip().lower()
                                picked = page.evaluate(
                                    """(emailHint) => {
                                        const visible = el => {
                                            if (!el) return false;
                                            const r = el.getBoundingClientRect();
                                            const s = getComputedStyle(el);
                                            return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                                        };
                                        const btns = Array.from(document.querySelectorAll('button, [role="button"]')).filter(el => visible(el) && !el.disabled);
                                        let target = emailHint ? btns.find(el => (el.textContent || '').toLowerCase().includes(emailHint)) : null;
                                        if (!target) {
                                            target = btns.find(el => /@/.test(el.textContent || ''));
                                        }
                                        if (!target) return false;
                                        target.click();
                                        return true;
                                    }""",
                                    email_hint,
                                )
                                if picked:
                                    self.log("[设备码授权] 已在账号选择页选择当前账号")
                                    last_click_at = time.time()
                                    self._wait(1.0)
                                    continue
                            except Exception as exc:
                                ignore_best_effort_error(exc, "authorize_device_code_from_saved_session.lower", getattr(self, "log", None))
                        elif "/deviceauth/callback" not in low_url:
                            try:
                                if self._click_codex_consent_if_visible(page) or self._click_continue(page):
                                    last_click_at = time.time()
                                    self._wait(1.0)
                                    continue
                            except Exception as exc:
                                ignore_best_effort_error(exc, "authorize_device_code_from_saved_session.self._click_codex_consent_if_visible", getattr(self, "log", None))

                    if time.time() - last_log_at >= 15:
                        snippet = " ".join(body_text.split())[:120]
                        self.log(
                            f"[设备码授权] 等待页面推进，当前 URL: {url[:100]}"
                            + (f" · 页面内容: {snippet}" if snippet else "")
                        )
                        last_log_at = time.time()
                    self._wait(1.0)

                raise RuntimeError(f"浏览器设备码授权超时（180s），当前 URL: {page.url}")
            finally:
                self._device_auth_flow = prev_device_auth_flow
                otp_reader = getattr(self, "otp_reader", None)
                if otp_reader is not None:
                    safe_call(getattr(otp_reader, "close", None), context="authorize_device_code_from_saved_session.otp_reader.close", log_fn=getattr(self, "log", None))
                    self.otp_reader = None
                self._close_browser(context, browser)



    def _register_team_sso(self, page, context=None):
        try:
            self.log("[认证] 开始 Team SSO 认证: " + str(getattr(self.account, 'email', '') or ''))
        except Exception as exc:
            ignore_best_effort_error(exc, "register_team_sso.self.log")
        sso_url = str(getattr(self.account, "sso_url", "") or "")
        safe_call(getattr(page, "goto", None), sso_url, wait_until="domcontentloaded", timeout=60000, context="register_team_sso.page.goto", log_fn=getattr(self, "log", None))
        safe_call(self.log, "[认证] 已打开 Team SSO 页面，准备填写随机邮箱", context="register_team_sso.self.log")
        deadline = time.time() + 600
        route_error_retries = 0
        email_submitted = False
        workspace_selected = False
        sso_approved = False
        last_log = 0.0
        refresh_count = 0
        while time.time() < deadline:
            self._ensure_flow_alive(page)
            refresh_count = self._refresh_bad_gateway_if_visible(page, refresh_count, "Team SSO") or refresh_count
            if self._detect_route_error(page):
                route_error_retries += 1
                if route_error_retries > 3:
                    raise ProxyExitCheckError(
                        "Team SSO 页面错误，通常是代理/风控导致接口超时: " + self._auth_page_debug_summary(page)
                    )
                safe_call(self.log, f"Team SSO 页面超时，已点击重试 ({route_error_retries}/3)", context="register_team_sso.self.log")
                self._retry_route_error(page)
                try:
                    retry_url = str(page.url or "").lower()
                except Exception:
                    retry_url = ""
                if "create-account" in retry_url or "log-in" in retry_url or not retry_url:
                    email_submitted = False
                    password_submitted = False
                continue
            try:
                if self._has_chatgpt_session(page):
                    if self._team_onboarding_pending(page):
                        self._complete_team_onboarding_if_visible(page)
                        safe_call(self.log, "Team SSO 已登录，继续等待 onboarding 完成", context="register_team_sso.self.log")
                        time.sleep(2)
                        continue
                    safe_call(self.log, "[认证] Team SSO 认证完成，已获得 ChatGPT 会话", context="register_team_sso.self.log")
                    return True
            except Exception as exc:
                ignore_best_effort_error(exc, "register_team_sso.self._has_chatgpt_session", getattr(self, "log", None))
            if not email_submitted and self._fill_email_if_visible(page):
                email_submitted = True
                safe_call(self.log, "提交 Team 邮箱后跳转", context="register_team_sso.self.log")
                continue
            if not workspace_selected and self._select_team_workspace_if_visible(page):
                workspace_selected = True
                safe_call(self.log, "工作空间选择后跳转", context="register_team_sso.self.log")
                continue
            if not sso_approved and self._approve_sso_login_if_visible(page):
                sso_approved = True
                safe_call(self.log, "批准登录后跳转", context="register_team_sso.self.log")
                continue
            if self._team_onboarding_pending(page):
                self._complete_team_onboarding_if_visible(page)
                continue
            self._click_continue(page)
            if time.time() - last_log > 15:
                try:
                    summary = self._auth_page_debug_summary(page)
                    self.log(f"Team SSO 等待页面推进中: {summary[:100]}")
                except Exception as exc:
                    ignore_best_effort_error(exc, "register_team_sso.self._auth_page_debug_summary", getattr(self, "log", None))
                last_log = time.time()
            time.sleep(2)
        raise RuntimeError("Team SSO 认证流程超时；如果浏览器停在人机验证或异常页面，请手动处理后重试")

    def _wait_team_sso_progress(self, page, label, timeout):
        markers = ('批准登录', 'Approve login', 'Approve sign-in', "Verify it's you", '验证是您本人', 'sign-in-consent', 'callback')
        start_url = ""
        try:
            start_url = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "wait_team_sso_progress.str", getattr(self, "log", None))
        deadline = time.time() + float(timeout or 15)
        last_log = 0.0
        while time.time() < deadline:
            self._ensure_flow_alive(page)
            url = ""
            try:
                url = str(page.url or "")
            except Exception as exc:
                ignore_best_effort_error(exc, "wait_team_sso_progress.str", getattr(self, "log", None))
            if url != start_url:
                try:
                    self.log(f"{label}: 已跳转到 {url[:100]}")
                except Exception as exc:
                    ignore_best_effort_error(exc, "wait_team_sso_progress.self.log")
                return True
            if self._page_has_text(page, markers):
                return True
            remaining = int(deadline - time.time())
            if time.time() - last_log > 3:
                safe_call(self.log, f"{label}: 仍在等待页面响应，剩余约 {remaining}s", context="wait_team_sso_progress.self.log")
                last_log = time.time()
            time.sleep(1)
        try:
            self.log(f"{label}: 等待 {int(timeout)}s 未检测到跳转，继续轮询当前页面")
        except Exception as exc:
            ignore_best_effort_error(exc, "wait_team_sso_progress.self.log")
        return False

    def _refresh_bad_gateway_if_visible(self, page, refresh_count, label):
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
        except Exception:
            return refresh_count
        if not re.search(r"Bad gateway|Error code 502|Host\s+Error|HTTP\s*502", body, flags=re.IGNORECASE):
            return 0
        if refresh_count >= 8:
            safe_call(self.log, f"{label}: 连续检测到 Bad gateway/502，已刷新 {refresh_count} 次仍未恢复", context="refresh_bad_gateway_if_visible.self.log")
            return refresh_count
        refresh_count += 1
        safe_call(self.log, f"{label}: 检测到 Bad gateway/502，刷新页面重试 ({refresh_count}/8)", context="refresh_bad_gateway_if_visible.self.log")
        try:
            page.reload(wait_until="domcontentloaded", timeout=120000)
        except Exception as exc:
            safe_call(self.log, f"{label}: 502 页面刷新失败，继续等待: {exc}", context="refresh_bad_gateway_if_visible.self.log")
        return refresh_count

    def _page_has_text(self, page, texts):
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
        except Exception:
            return False
        return any(t in body for t in texts)

    def _select_team_workspace_if_visible(self, page):
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
        except Exception:
            return False
        if not re.search(r"采用何种方式|何种方式.*登录|工作空间|workspace|sign in", body, flags=re.IGNORECASE):
            return False
        js = r"""() => {
                    const visible = el => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const enabled = el => el && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(el => visible(el) && enabled(el));
                    const workspace = candidates.find(el => {
                        const text = `${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ').trim();
                        return /工作空间|workspace|Trantow|Team/i.test(text)
                            && !/Google|Microsoft|Apple|密码|password|电话|phone/i.test(text);
                    });
                    if (!workspace) return false;
                    workspace.scrollIntoView({ block: 'center', inline: 'center' });
                    workspace.click();
                    return true;
                }"""
        try:
            if page.evaluate(js):
                safe_call(self.log, "已选择 Team 工作空间登录选项", context="select_team_workspace_if_visible.self.log")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "select_team_workspace_if_visible.page.evaluate", getattr(self, "log", None))
        return False

    def _team_onboarding_pending(self, page):
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
        except Exception:
            return False
        return bool(re.search(
            r"What kind of work do you do|Select the option that best applies|你从事哪种工作|你从事什么工作|借助\s*Codex|更快完成工作|选择你的工作应用|启用这些应用|work apps|Maybe later|Skip|稍后再说|跳过",
            body, flags=re.IGNORECASE))

    def _complete_team_onboarding_if_visible(self, page):
        js = """() => {
                    const visible = el => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const enabled = el => el && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                    const body = document.body?.textContent || '';
                    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(el => visible(el) && enabled(el));

                    if (/What kind of work do you do|Select the option that best applies|你从事哪种工作|你从事什么工作/i.test(body)) {
                        const target = candidates.find(el => /Engineering|工程/i.test((el.textContent || '').trim())) || candidates[0];
                        if (!target) return '';
                        target.scrollIntoView({ block: 'center', inline: 'center' });
                        target.click();
                        return 'work';
                    }

                    const later = candidates.find(el => /Maybe later|Not now|稍后再说|稍後再說|以后再说|暫時不要/i.test((el.textContent || '').trim()));
                    if (later) {
                        later.scrollIntoView({ block: 'center', inline: 'center' });
                        later.click();
                        return 'later';
                    }

                    const skip = candidates.find(el => /Skip|跳过|跳過/i.test((el.textContent || '').trim()));
                    if (skip) {
                        skip.scrollIntoView({ block: 'center', inline: 'center' });
                        skip.click();
                        return 'skip';
                    }

                    return '';
                }"""
        try:
            mode = page.evaluate(js)
        except Exception:
            return False
        if not mode:
            return False
        try:
            if mode == "work":
                self.log("已选择 Team onboarding 工作类型: Engineering")
            elif mode == "later":
                self.log("已点击 Team onboarding 稍后再说")
            elif mode == "skip":
                self.log("已点击 Team onboarding 跳过")
            else:
                self.log("已处理 Team onboarding")
        except Exception as exc:
            ignore_best_effort_error(exc, "complete_team_onboarding_if_visible.self.log", getattr(self, "log", None))
        return True

    def _approve_sso_login_if_visible(self, page):
        js = r"""() => {
                    const visible = el => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const enabled = el => el && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"], input[type="submit"]')).filter(el => visible(el) && enabled(el));
                    const approve = candidates.find(el => {
                        const text = `${el.value || ''} ${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ').trim();
                        return /批准登录|批准登入|Approve\s+(login|sign[- ]?in)|Approve\s+sign[- ]?in/i.test(text)
                            && !/不认识|不認識|Not.*account|deny|cancel/i.test(text);
                    });
                    if (!approve) return false;
                    approve.scrollIntoView({ block: 'center', inline: 'center' });
                    approve.click();
                    return true;
                }"""
        try:
            if page.evaluate(js):
                safe_call(self.log, "已点击批准登录", context="approve_sso_login_if_visible.self.log")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "approve_sso_login_if_visible.page.evaluate", getattr(self, "log", None))
        return False

    def _prepare_browser_oauth_url(self, include_login_prompt: bool = False):
        import secrets as _secrets
        self._oauth_code_verifier = random_urlsafe_string(64)
        state = random_urlsafe_string(24)
        self._oauth_state = state
        challenge = pkce_code_challenge(self._oauth_code_verifier)
        params = {
            "client_id": DEFAULT_CLIENT_ID,
            "response_type": "code",
            "redirect_uri": DEFAULT_REDIRECT_URI,
            "scope": "openid email profile offline_access",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "id_token_add_organizations": "true",
            "codex_cli_simplified_flow": "true",
            "login_hint": str(getattr(self.account, "email", "") or ""),
        }
        if include_login_prompt:
            params["prompt"] = "login"
        return AUTH_BASE_URL + "/oauth/authorize?" + urlencode(params)

    def _click_codex_consent_if_visible(self, page):
        js = r"""() => {
                    const visible = el => {
                        if (!el) return false;
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    };
                    const enabled = el => el && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
                    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"], input[type="submit"]')).filter(el => visible(el) && enabled(el));
                    const target = candidates.find(el => {
                        const text = `${el.value || ''} ${el.textContent || ''} ${el.getAttribute('aria-label') || ''}`.replace(/\s+/g, ' ').trim();
                        return /Authorize|授权|允許|允许|Continue|继续|続行|続ける|許可|承認|同意|Approve/i.test(text);
                    });
                    if (!target) return false;
                    target.scrollIntoView({ block: 'center', inline: 'center' });
                    target.click();
                    return true;
                }"""
        try:
            if page.evaluate(js):
                safe_call(self.log, "已点击授权/继续按钮", context="click_codex_consent_if_visible.self.log")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "click_codex_consent_if_visible.page.evaluate", getattr(self, "log", None))
        return False

    def _extract_oauth_callback_from_url(self, callback_url):
        if not callback_url:
            return ""
        try:
            qs = urlparse(callback_url).query
            params = parse_qs(qs)
            code = (params.get("code") or [""])[0]
            if code:
                return str(code)
        except Exception as exc:
            ignore_best_effort_error(exc, "extract_oauth_callback_from_url.urlparse", getattr(self, "log", None))
        if "code=" in callback_url:
            return ""
        return ""

    def _exchange_browser_code_for_token(self, context, code, code_verifier=None):
        verifier = code_verifier or getattr(self, "_oauth_code_verifier", "") or ""
        last_err = ""
        for endpoint in AUTH_OAUTH_TOKEN_URLS:
            try:
                resp = context.request.post(
                    endpoint,
                    headers={
                        "accept": "application/json",
                        "content-type": "application/x-www-form-urlencoded",
                        "sec-fetch-dest": "empty",
                        "sec-fetch-mode": "cors",
                        "sec-fetch-site": "same-site",
                    },
                    data={
                        "grant_type": "authorization_code",
                        "client_id": DEFAULT_CLIENT_ID,
                        "code": str(code),
                        "redirect_uri": DEFAULT_REDIRECT_URI,
                        "code_verifier": str(verifier),
                    },
                    timeout=30000,
                )
                if 200 <= resp.status < 300:
                    try:
                        return resp.json()
                    except Exception as exc:
                        ignore_best_effort_error(exc, "exchange_browser_code_for_token.resp.json", getattr(self, "log", None))
                last_err = f"endpoint={endpoint} HTTP {resp.status}"
            except Exception as exc:
                last_err = f"endpoint={endpoint} {exc}"
        raise RuntimeError(f"Team Code换Token失败: {last_err[:300]}")

    def _extract_session_info(self, context, readiness=None, *, check_trial_eligibility=False):
        """从 context 提取 ChatGPT Session + AccessToken + storage_state。

        readiness 是注册阶段传下来的数据载体（可选）：若其中已带 access_token/session
        就直接采用；否则用 requests 直取（不加载 chatgpt 前端）。登录路径传 None 也能工作。

        返回值同时写入 readiness 的 registration_readiness，并带 pool_ready/stage，
        供账号池入池判定。
        """
        _ = check_trial_eligibility
        self._check_cancelled()
        readiness = readiness or {}
        access_token = str(readiness.get("access_token") or "")
        session = readiness.get("session")
        if not access_token or not isinstance(session, dict):
            access_token, session = self._acquire_chatgpt_session(context)
        if not access_token:
            raise RuntimeError("Session 已返回，但缺少 accessToken，账号尚未达到可入池状态")
        storage_state = context.storage_state()
        storage_state_json = json.dumps(storage_state, ensure_ascii=False)
        self._check_cancelled()
        result = {
            "url": "",
            "access_token": access_token,
            "session_json": json.dumps(session, ensure_ascii=False, indent=2),
            "storage_state_json": storage_state_json,
        }
        readiness_info = readiness.get("readiness") or {}
        if isinstance(readiness_info, dict):
            readiness_info = dict(readiness_info)
            readiness_info["pool_ready"] = result["pool_ready"] = True
            result["registration_readiness"] = readiness_info
            self._record_registration_stage(
                "pool_ready",
                callback_observed=bool(readiness_info.get("callback_observed")),
                sentinel_prepare_observed=bool(readiness_info.get("sentinel_prepare_observed")),
                sentinel_finalize_observed=bool(readiness_info.get("sentinel_finalize_observed")),
            )
        # 把登录后的 chatgpt 页面带到前台，方便用户看到浏览器停在 ChatGPT 上
        try:
            for page in list(context.pages):
                page.bring_to_front()
        except Exception as exc:
            ignore_best_effort_error(exc, "extract_session_info.list", getattr(self, "log", None))
        return result

    def _acquire_chatgpt_session(self, context):
        """按「探测缓存 → 浏览器页面直取 → requests 直取」顺序拿 Session。

        实测同一条代理链下用 python-requests 直取 /api/auth/session 偶发被拖到 30s
        （正好一个读超时窗口，非浏览器 TLS 指纹容易被 CDN 卡住），而浏览器页面内
        fetch 只要 ~0.4s。所以优先用真实 Chrome 的通道，requests 只作兜底。
        """
        started = time.time()
        token, payload = self._cached_session_payload(max_age=300.0)
        if token:
            self._log_session_channel("注册流程已探测结果", started)
            return token, payload
        if context is not None:
            try:
                token, payload = self._fetch_chatgpt_session_via_page(context)
                if token:
                    self._session_probe_cache = (time.monotonic(), True, payload)
                    self._log_session_channel("浏览器页面直取", started)
                    return token, payload
            except TaskCancelledError:
                raise
            except Exception as exc:
                ignore_best_effort_error(exc, "acquire_chatgpt_session.self._fetch_chatgpt_session_via_page", getattr(self, "log", None))
        token, payload = self._fetch_chatgpt_session_via_requests(context)
        self._log_session_channel("requests 兜底直取", started)
        return token, payload

    def _log_session_channel(self, channel: str, started: float) -> None:
        try:
            self.log(f"[Session] 获取通道={channel} 耗时={time.time() - started:.1f}s")
        except Exception as exc:
            ignore_best_effort_error(exc, "log_session_channel.self.log")

    def _fetch_chatgpt_session_via_requests(self, context):
        """用上下文 cookies 直接请求 /api/auth/session，避免下载几十 MB 的 ChatGPT 前端。

        返回 (access_token, session)；access_token 为空表示已取到 JSON 但没有 token。
        """
        import requests as _requests
        cookies = {}
        try:
            try:
                raw_cookies = context.cookies(["https://chatgpt.com"])
            except TypeError:
                raw_cookies = [
                    c for c in context.cookies()
                    if not str(c.get("domain") or "") or "chatgpt.com" in str(c.get("domain") or "").lower()
                ]
            for cookie in raw_cookies:
                cookies[cookie["name"]] = cookie["value"]
        except Exception:
            cookies = {}
        chain_url = str(getattr(self.register_proxy, "chain_url", "") or "")
        proxies = {"http": chain_url, "https": chain_url} if chain_url else None
        headers = openai_browser_headers({
            "accept": "application/json",
            "referer": _rw().CHATGPT_BASE_URL.rstrip("/") + "/",
        })
        resp = run_cancellable(lambda: _requests.get(
            _rw().CHATGPT_BASE_URL.rstrip("/") + "/api/auth/session",
            headers=headers,
            cookies=cookies,
            proxies=proxies,
            timeout=30,
        ), getattr(self, "stop_event", None))
        resp.raise_for_status()
        try:
            session = resp.json()
        except Exception as exc:
            raise RuntimeError(f"Session 接口返回不是有效 JSON: {resp.text[:300]}") from exc
        access_token = str(session.get("accessToken") or "")
        if not access_token:
            safe_call(self.log, "[Session] Session JSON 已获取，但未发现 accessToken", context="fetch_chatgpt_session_via_requests.self.log")
            return access_token, session
        safe_call(self.log, "[Session] Session JSON 和 Access Token 已获取（requests 直取）", context="fetch_chatgpt_session_via_requests.self.log")
        return access_token, session

    def _fetch_chatgpt_session_via_page(self, context):
        """浏览器页面内直取 /api/auth/session；requests 直取失败时的兜底。

        返回 (access_token, session)。
        """
        pages = list(context.pages)
        last_error = "上下文中没有 chatgpt.com 页面"
        for candidate in pages:
            if not str(candidate.url or "").startswith(_rw().CHATGPT_BASE_URL):
                continue
            payload = candidate.evaluate(
                "async () => {\n"
                "                        const resp = await fetch('/api/auth/session', { credentials: 'include' });\n"
                "                        if (!resp.ok) throw new Error('HTTP ' + resp.status);\n"
                "                        return await resp.json();\n"
                "                    }"
            )
            if isinstance(payload, dict) and payload.get("accessToken"):
                safe_call(self.log, "[Session] 已通过浏览器页面直取 Session JSON", context="fetch_chatgpt_session_via_page.self.log")
                return str(payload.get("accessToken") or ""), payload
            last_error = "页面 Session 响应缺少 accessToken"
        raise RuntimeError(last_error)

    def _detect_proxy_exit(self, proxy_url):
        try:
            return _rw().detect_proxy_health(chain_url=proxy_url)
        except Exception:
            return None

    def _proxy_exit_is_japan(self, proxy_exit):
        summary = ""
        try:
            summary = str(getattr(proxy_exit, "summary", "") or "")
        except Exception:
            summary = ""
        country = ""
        try:
            country = str(getattr(proxy_exit, "country", "") or "")
        except Exception:
            country = ""
        if country and country.upper() in ("JP", "JPN", "JAPAN"):
            return True
        return bool(re.search(r"(?:^|\s)JP(?:/|\s|$)", summary))

    def _detect_link_proxy_exits(self, create_proxy_url, followup_proxy_url, approve_proxy_url):
        return _detect_link_proxy_exits_concurrently(
            create_proxy_url, followup_proxy_url, approve_proxy_url
        )
