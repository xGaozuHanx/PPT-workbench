"""浏览器已注册账号登录主流程与路由错误/停用判定（聚合 Probe 与 OTP/Form Mixin）。"""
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
)

from .login_otp_and_form import LoginOtpAndFormMixin
from .login_session_probe import LoginSessionProbeMixin


class LoginAndSessionMixin(LoginSessionProbeMixin, LoginOtpAndFormMixin):

    def _login_existing_account(self, page, context=None):
        with LoginVerificationObserver(page, chatgpt_base_url=_rw().CHATGPT_BASE_URL) as verification:
            previous = getattr(self, "_login_verification", None)
            self._login_verification = verification
            try:
                return self._login_existing_account_steps(page, context, verification)
            finally:
                self._login_verification = previous

    def _login_existing_account_steps(self, page, context, verification):
        self._check_cancelled()
        self.log("开始登录已有账号: " + str(self.account.email or ""))
        interactive_web_login = bool(getattr(self, "_interactive_web_login", False))
        start_at = time.time()

        def log_step(step: str) -> None:
            self.log(f"[认证·登录] {step} (累计 {time.time() - start_at:.1f}s)")

        # 先试快速通道（/api/auth/csrf 直取 cookie，省掉落地页整页加载）；
        # 任何守卫不通过或失败都返回空串，回退常规流程：先 goto 落地页再取 CSRF。
        signin_url = self._create_login_url_fast(context)
        self._check_cancelled()
        if not signin_url:
            log_step("快速通道不可用，按常规流程先加载 ChatGPT 落地页")
            page.goto(_rw().CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=60000)
            log_step("ChatGPT 落地页加载完成")
            signin_url = self._create_login_url(context)
        else:
            log_step("已生成带会话凭证的登录 URL（跳过 ChatGPT 落地页）")
        otp_min_timestamp = time.time() - 10
        page.goto(signin_url, wait_until="domcontentloaded", timeout=90000)
        log_step("登录页已打开；如出现人机验证，请在浏览器中手动完成")

        deadline = time.time() + 600
        email_code_submitted = False
        route_error_retries = 0
        last_wait_log_at = 0.0
        password_submitted_url = ""
        password_submitted_at = 0.0
        password_fill_attempts = 0
        totp_submitted_at = None
        totp_submitted_url = ""
        totp_submitted_step = -1
        totp_attempts = 0
        totp_failure_reported = False
        totp_form_wait_started = None
        web_callback_wait_started = None
        self._password_submit_accepted = False
        page_text = ""
        page_text_at = 0.0
        while time.time() < deadline:
            self._ensure_flow_alive(page)
            url = page.url
            if interactive_web_login and verification.web_callback_confirmed and self._is_chatgpt_app_url(url):
                log_step("网页登录回调已完成，继续加载当前 ChatGPT 网页")
                return
            if interactive_web_login:
                current_url = urlparse(url)
                expected_url = urlparse(_rw().CHATGPT_BASE_URL)
                if (
                    (current_url.scheme, current_url.netloc) == (expected_url.scheme, expected_url.netloc)
                    and current_url.path == "/api/auth/callback/openai"
                ):
                    if verification.web_callback_status is not None and verification.web_callback_status >= 400:
                        raise LoginVerificationError(f"ChatGPT 网页登录回调失败（HTTP {verification.web_callback_status}），登录停止")
                    if web_callback_wait_started is None:
                        web_callback_wait_started = time.time()
                    elif time.time() - web_callback_wait_started >= LOGIN_VERIFICATION_RESPONSE_TIMEOUT:
                        raise LoginVerificationError("ChatGPT 网页登录回调超过 30 秒仍未进入应用页面，登录停止")
                    # Pump browser events during the actual redirect, rather
                    # than scanning the document that is being replaced.
                    page.wait_for_timeout(100)
                    continue
            deactivated_text = self._detect_account_deactivated(page)
            if deactivated_text:
                detail = str(deactivated_text).strip()[:200] if not isinstance(deactivated_text, bool) else "account_deactivated"
                raise AccountFatalError(
                    f"账号已删除或停用（account_deactivated），登录停止: {detail}"
                )
            error_text = self._detect_route_error(page)
            if error_text:
                if route_error_retries < 3 and self._retry_route_error(page):
                    route_error_retries += 1
                    self.log(f"OpenAI 登录页超时，已点击重试 ({route_error_retries}/3)")
                    self._wait(5)
                    page_text = ""
                    page_text_at = 0.0
                    continue
                raise ProxyExitCheckError(
                    f"OpenAI 登录页网络错误，当前认证代理不可用: {error_text}",
                    AUTH_NETWORK_ERROR_STATUS,
                )
            if interactive_web_login:
                url = page.url
                if verification.web_callback_confirmed and self._is_chatgpt_app_url(url):
                    log_step("网页登录回调已完成，继续加载当前 ChatGPT 网页")
                    return
            if urlparse(url).hostname == urlparse(_rw().CHATGPT_BASE_URL).hostname and self._has_chatgpt_session(page):
                log_step("登录完成，已获得 ChatGPT 会话")
                return
            about_you_url = urlparse(url).hostname == urlparse(AUTH_BASE_URL).hostname and "about-you" in urlparse(url).path
            if about_you_url or (not interactive_web_login and self._has_about_you_form(page)):
                self.log("[认证] 密码登录已通过，但账号尚未完成基础资料；切换到注册收尾流程")
                self._register_ui_loop(page, context)
                return
            if "add-phone" in url or "phone-verification" in url:
                raise RuntimeError("当前账号触发手机验证，重新获取长链接已停止")
            now = time.time()
            # 页面文案每秒最多抓一次，认证挑战与 OTP 判定共用同一份，慢节点上省一次全文抓取
            if not page_text or now - page_text_at > 1.0:
                page_text = self._security_page_text(page)
                page_text_at = now
            authenticator_challenge = self._looks_like_authenticator_challenge(page_text, url)
            if totp_submitted_at is not None and (authenticator_challenge or url == totp_submitted_url):
                status = verification.outcome("mfa")
                elapsed = now - totp_submitted_at
                rejected = status is not None and (status == 0 or status >= 400)
                if status is None and not verification.request_started("mfa") and elapsed >= 2:
                    rejected = self._login_verification_rejected(page_text, "mfa")
                if rejected or elapsed >= LOGIN_VERIFICATION_RESPONSE_TIMEOUT:
                    detail = verification.detail("mfa")
                    if status is not None and 200 <= status < 300 and not rejected:
                        raise LoginVerificationError("MFA 接口已返回成功状态，但页面未完成登录跳转，停止重复提交")
                    if not totp_failure_reported:
                        log_step(f"MFA 第 {totp_attempts}/2 次校验未通过（{detail}）")
                        totp_failure_reported = True
                    if totp_attempts >= LOGIN_VERIFICATION_MAX_ATTEMPTS:
                        raise LoginVerificationError(f"MFA 已尝试 2 次仍未通过（{detail}），登录停止")
                    # A rejected TOTP must not be resent in the same 30-second window.
                    if int(now // 30) <= totp_submitted_step:
                        self._wait(0.5)
                        continue
                    totp_submitted_at = None
                else:
                    self._wait(0.5)
                    continue
            elif not authenticator_challenge:
                totp_submitted_at = None
                totp_form_wait_started = None
            if authenticator_challenge and totp_submitted_at is None:
                if totp_form_wait_started is None:
                    totp_form_wait_started = now
                elif now - totp_form_wait_started >= LOGIN_VERIFICATION_RESPONSE_TIMEOUT:
                    raise LoginVerificationError("验证器 MFA 页面超过 30 秒仍未出现可提交的验证码输入框，登录停止")
            # 方法选择页（"选择验证方式"）→ 选验证器
            if self._select_saved_totp_method_if_visible(page):
                email_code_submitted = False
                password_submitted_url = ""
                password_submitted_at = 0.0
                self._wait(0.6)
                page_text = ""
                page_text_at = 0.0
                continue
            # TOTP 输入页 → 用已保存密钥填码
            if authenticator_challenge:
                if totp_attempts >= LOGIN_VERIFICATION_MAX_ATTEMPTS:
                    raise LoginVerificationError("MFA 已尝试 2 次仍未完成登录，停止重复提交")
                verification.begin("mfa")
                try:
                    submitted = self._submit_saved_totp_login_if_visible(page)
                except MFAFormSubmissionError:
                    totp_attempts += 1
                    if totp_attempts >= LOGIN_VERIFICATION_MAX_ATTEMPTS:
                        raise LoginVerificationError("MFA 表单已尝试 2 次仍未能提交，登录停止")
                    log_step(f"MFA 第 {totp_attempts}/2 次表单提交失败，稍后再试")
                    self._wait(1)
                    continue
                if not submitted:
                    # An authenticator challenge must not fall through to password/email handling.
                    self._wait(0.5)
                    continue
            else:
                submitted = False
            if submitted:
                totp_attempts += 1
                email_code_submitted = False
                password_submitted_url = ""
                password_submitted_at = 0.0
                totp_submitted_at = time.time()
                totp_submitted_url = url
                totp_submitted_step = int(totp_submitted_at // 30)
                totp_failure_reported = False
                totp_form_wait_started = None
                log_step(f"MFA 第 {totp_attempts}/2 次已发送，等待服务端校验")
                page_text = ""
                page_text_at = 0.0
                continue
            if "password" in url or self._has_visible_password(page):
                now = time.time()
                # API acceptance and a completed login are different states.
                if url == password_submitted_url:
                    status = verification.outcome("password")
                    rejected = status is not None and (status == 0 or status >= 400)
                    if status is None and not verification.request_started("password"):
                        rejected = self._login_verification_rejected(page_text, "password")
                    if rejected and password_fill_attempts >= LOGIN_VERIFICATION_MAX_ATTEMPTS:
                        raise LoginVerificationError(f"密码已尝试 2 次仍未通过（{verification.detail('password')}），登录停止")
                    if not rejected and now - password_submitted_at < LOGIN_VERIFICATION_RESPONSE_TIMEOUT:
                        self._wait(0.5)
                        continue
                    if status is not None and 200 <= status < 300 and not rejected:
                        raise LoginVerificationError("密码接口已返回成功状态，但页面未进入下一步，停止重复提交")
                if password_fill_attempts >= LOGIN_VERIFICATION_MAX_ATTEMPTS:
                    raise LoginVerificationError("密码已尝试 2 次仍未完成校验，登录停止")
                password_fill_attempts += 1
                password_submit_started_at = time.time()
                verification.begin("password")
                if self._fill_password_step(page):
                    log_step(f"密码已提交（第 {password_fill_attempts}/2 次），等待服务端校验")
                    password_submitted_url = url
                    password_submitted_at = time.time()
                    self._password_submit_accepted = self._wait_password_submit_accepted(page, timeout=2.5)
                    if not self._password_submit_accepted:
                        # 按钮没置灰时再给 3 秒看 URL 是否异步跳转（慢响应其实已受理）
                        wait_started = time.time()
                        while time.time() - wait_started < 3.0:
                            self._wait(0.3)
                            try:
                                current_url = str(page.url or "")
                            except Exception:
                                break
                            if current_url != url:
                                self._password_submit_accepted = True
                                break
                    wait_started = time.time()
                    while time.time() - wait_started < 2.0:
                        self._wait(0.25)
                        try:
                            current_url = str(page.url or "")
                        except Exception:
                            break
                        if current_url != url:
                            break
                    otp_min_timestamp = password_submit_started_at
                    self._otp_timestamp_grace_seconds = 2.0
                    email_code_submitted = False
                    page_text = ""
                    page_text_at = 0.0
                else:
                    if password_fill_attempts >= LOGIN_VERIFICATION_MAX_ATTEMPTS:
                        raise LoginVerificationError("密码表单已尝试 2 次仍未成功提交，登录停止")
                    self.log("[认证] 密码步骤填写失败，稍后重试")
                    self._password_submit_accepted = False
                    self._wait(1.0)
                continue
            if self._switch_to_saved_password_login_if_visible(page):
                email_code_submitted = False
                password_submitted_url = ""
                password_submitted_at = 0.0
                self._password_submit_accepted = False
                page_text = ""
                page_text_at = 0.0
                continue
            if "email-verification" in url or (self._has_otp_input(page) and not self._looks_like_authenticator_challenge(page_text, url)):
                if email_code_submitted:
                    self._wait(0.8)
                    continue
                self._submit_email_code(page, otp_min_timestamp)
                log_step("邮箱验证码已提交")
                email_code_submitted = True
                page_text = ""
                page_text_at = 0.0
                continue
            if self._fill_email_if_visible(page):
                log_step("邮箱已提交")
                otp_min_timestamp = time.time()
                email_code_submitted = False
                page_text = ""
                page_text_at = 0.0
                continue
            if self._click_auth_entry_if_visible(page):
                email_code_submitted = False
                page_text = ""
                page_text_at = 0.0
                continue
            now = time.time()
            if now - last_wait_log_at >= 15:
                last_wait_log_at = now
                self.log(f"[认证] 等待登录页可操作入口: {self._auth_page_debug_summary(page)}")
            self._wait(0.7)
        raise LoginVerificationError("登录流程超时，已停止；请检查浏览器中的验证或错误提示")

    @staticmethod
    def _login_verification_rejected(text, step):
        text = str(text or "").lower()
        hints = (
            ("incorrect code", "invalid code", "wrong code", "code is incorrect", "code is invalid",
             "验证码错误", "验证码无效", "驗證碼錯誤", "コードが正しく", "コードが無効", "código incorrecto")
            if step == "mfa" else
            ("incorrect password", "invalid password", "wrong password", "密码错误", "パスワードが正しく")
        )
        return any(hint in text for hint in hints)

    def _detect_route_error(self, page):
        try:
            body = page.locator("body").inner_text(timeout=700) or ""
        except Exception:
            return False
        text = re.sub(r"\s+", " ", body).lower()[:400]
        hints = (
            "糟糕，出错了", "网络问题", "网络错误", "连接出现问题", "请检查网络", "检查你的网络",
            "operation timed out", "route error", "network issue", "network problem",
            "network error", "check your connection", "there was a problem with your connection",
        )
        return any(h in text for h in hints)

    def _detect_account_deactivated(self, page):
        """检测账号已删除/停用页（account_deactivated）。命中返回页面摘要文本（真值），否则返回空串。"""
        try:
            body = page.locator("body").inner_text(timeout=700) or ""
        except Exception:
            return ""
        compact = re.sub(r"\s+", " ", body).strip()
        text = compact.lower()[:400]
        hints = (
            "アカウントは削除または無効化", "账号已被删除或停用", "帐号已被删除或停用",
            "account has been deactivated",
        )
        return compact[:240] if any(h in text for h in hints) else ""

    def _retry_route_error(self, page):
        selectors = (
            "button:has-text(\"Try again\")", "button:has-text(\"重试\")",
            "a:has-text(\"Try again\")", "a:has-text(\"重试\")",
            "[role=\"button\"]:has-text(\"Try again\")", "[role=\"button\"]:has-text(\"重试\")",
        )
        for sel in selectors:
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=800):
                    try:
                        btn.click(timeout=5000)
                    except Exception:
                        pass
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=15000)
                    except Exception:
                        pass
                    return True
            except Exception:
                continue
        try:
            page.reload(wait_until="domcontentloaded", timeout=30000)
            return True
        except Exception:
            return False

