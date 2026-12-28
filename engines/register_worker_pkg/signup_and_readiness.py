"""浏览器新号注册主循环、混合注册流程与 TOTP 登录挑战（聚合 Readiness/API Probe Mixin）。"""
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

from .signup_readiness_probe import SignupReadinessProbeMixin


class SignupAndReadinessMixin(SignupReadinessProbeMixin):

    def _register(self, page, context=None):
        if self._account_has_saved_session():
            self.log("[认证] 账号数据已有 Session/登录凭据，跳过注册自动改走登录: " + str(getattr(self.account, 'email', '') or ''))
            self._account_marked_existing = True
            return self._login_existing_account(page, context)
        self.log("[认证] 开始注册（免费注册）: " + str(getattr(self.account, 'email', '') or ''))
        self._record_registration_stage("mailbox_ready")
        raw_promo = str(getattr(self, "signup_promo_campaign", "") or "").strip()
        promo = "" if raw_promo.lower() in ("", "none", "off", "skip", "fast") else raw_promo
        if promo:
            promo_url = _rw().CHATGPT_BASE_URL.rstrip("/") + "/?promo_campaign=" + quote(promo) + "#pricing"
            saved_block = getattr(self, "block_chatgpt_frontend", True)
            self.block_chatgpt_frontend = False
            try:
                page.goto(promo_url, wait_until="domcontentloaded", timeout=60000)
                # 活动落地页只负责把活动 ID 写进注册上下文。旧实现固定等 networkidle，
                # 实测总是超时（前端资源一直在跑），白等 8s 以上。改成轮询活动上下文：
                # 命中就立即继续，最多也只等 promo_wait 秒（旧行为的上限）。
                promo_wait = 6.0
                try:
                    promo_wait = max(1.0, float(getattr(self, "promo_context_timeout", 6.0)))
                except Exception as exc:
                    ignore_best_effort_error(exc, "register.max", getattr(self, "log", None))
                promo_ready = False
                try:
                    promo_ready = self._wait_for_promo_context(page, context, promo_wait)
                except Exception:
                    promo_ready = False
                if not promo_ready:
                    safe_call(getattr(page, "wait_for_timeout", None), 600, context="register.page.wait_for_timeout", log_fn=getattr(self, "log", None))
                self.log(f"[认证] 已从试用活动页进入（活动 ID: {promo}），注册上下文已就绪")
            except Exception as exc:
                ignore_best_effort_error(exc, "register.page.goto", getattr(self, "log", None))
            finally:
                self.block_chatgpt_frontend = saved_block
        else:
            self.log("[认证] 极速直进模式：跳过活动落地页预热，直接获取注册授权链接")
        callback_url = getattr(self.account, "_signup_callback_url", "")
        if not callback_url and context is not None:
            callback_url = self._create_openai_signin_url(context)
            try:
                self.account._signup_callback_url = callback_url
            except Exception as exc:
                ignore_best_effort_error(exc, "register.set__signup_callback_url", getattr(self, "log", None))
        low_traffic = getattr(self, "low_traffic_api", False)
        wait_until = "commit" if low_traffic else "domcontentloaded"
        safe_call(getattr(page, "goto", None), callback_url, wait_until=wait_until, timeout=90000, context="register.page.goto", log_fn=getattr(self, "log", None))
        if low_traffic:
            self.log("[认证] 已打开 OpenAI 认证页（省流量模式）；如出现人机验证，请在浏览器中手动完成")
        else:
            self.log("[认证] 已打开 OpenAI 认证页；如出现人机验证，请在浏览器中手动完成")
        try:
            if low_traffic:
                try:
                    return self._register_hybrid(page, context)
                except NeedsUIFallback as exc:
                    return self._fallback_to_ui_flow(page, context, exc.reason)
            return self._register_ui_loop(page, context)
        except NeedsLogin as exc:
            self._account_marked_existing = True
            self.log(f"[认证] {exc}，自动改用登录流程获取 Session")
            return self._login_existing_account(page, context)

    def _fallback_to_ui_flow(self, page, context, reason):
        """低流量 API 模式遇到无 API 的环节，放开拦截、重载页面并整体切回 UI 填表流程。"""
        safe_call(self.log, f"[认证] {reason} 需要浏览器界面，切换到 UI 模式继续", context="fallback_to_ui_flow.self.log")
        self.low_traffic_api = False
        self.allow_auth_cdn = True
        self.allow_turnstile = True
        safe_call(getattr(page, "reload", None), wait_until="domcontentloaded", timeout=60000, context="fallback_to_ui_flow.page.reload", log_fn=getattr(self, "log", None))
        return self._register_ui_loop(page, context)

    def _register_ui_loop(self, page, context):
        """UI 填表注册状态机（兜底/传统模式）；低流量 API 模式遇到无 API 的环节会切到这里。"""
        started = time.time()
        deadline = started + 600
        email_lower = str(getattr(self.account, "email", "") or "").strip().lower()
        is_icloud_email = email_lower.endswith(("@icloud.com", "@me.com", "@mac.com"))
        otp_min_timestamp = time.time()
        route_error_retries = 0
        last_wait_log_at = 0.0
        last_wait_log_summary = ""
        wait_log_repeat_count = 0
        blank_page_started_at = 0.0
        blank_page_reloads = 0
        blank_page_reload_limit = 2
        blank_page_reload_after = 25.0
        password_submitted_url = ""
        password_submitted_at = 0.0
        totp_submitted_at = 0.0
        is_icloud = is_icloud_email
        email_submitted = False
        email_submitted_at = 0.0
        password_submitted = False
        otp_submitted = False
        password_wait_started = 0.0
        about_you_submit_count = 0
        while time.time() < deadline:
            check_task_cancelled(getattr(self, "stop_event", None))
            # Page possibly closed by challenge window; check & recover BEFORE _ensure_flow_alive()
            closed = False
            try:
                closed = bool(callable(getattr(page, "is_closed", None)) and page.is_closed())
            except Exception:
                closed = False
            if closed and context is not None:
                deadline2 = time.time() + 15
                confirmed = False
                while time.time() < deadline2 and not confirmed:
                    check_task_cancelled(getattr(self, "stop_event", None))
                    try:
                        pages = list(context.pages)
                    except Exception:
                        pages = []
                    for p in pages:
                        try:
                            if self._has_chatgpt_session(p):
                                confirmed = True
                                page = p
                                break
                        except Exception:
                            continue
                    if not confirmed:
                        self._wait(0.5)
                if confirmed:
                    self.log("[认证] 原认证页已关闭，已从新页面确认 ChatGPT 会话")
                    return
                raise RuntimeError("原认证页已关闭，且新页面 15 秒内未建立 ChatGPT 会话")
            self._ensure_flow_alive(page)
            try:
                if self._page_shows_user_exists(page):
                    raise NeedsLogin("该邮箱已有 OpenAI 账号")
            except NeedsLogin:
                raise
            except Exception as exc:
                ignore_best_effort_error(exc, "register_ui_loop.self._page_shows_user_exists", getattr(self, "log", None))
            try:
                if self._detect_account_deactivated(page):
                    raise AccountFatalError(
                        "账号已删除或停用（account_deactivated），注册流程停止: " + email_lower
                    )
            except AccountFatalError:
                raise
            except Exception as exc:
                ignore_best_effort_error(exc, "register_ui_loop.self._detect_account_deactivated", getattr(self, "log", None))
            if self._detect_route_error(page):
                # 刚提交邮箱 8 秒内若页面仍在过渡/加载 Sentinel，先防抖复查 1.5s 避免误判重刷浪费 15 秒
                if email_submitted and email_submitted_at > 0 and (time.time() - email_submitted_at) < 8.0:
                    self._wait(1.5)
                    if not self._detect_route_error(page):
                        continue
                route_error_retries += 1
                if route_error_retries > 3:
                    raise ProxyExitCheckError(
                        "OpenAI 页面网络错误，当前认证代理不可用: " + self._auth_page_debug_summary(page)
                    )
                safe_call(self.log, f"OpenAI 页面超时，已点击重试 ({route_error_retries}/3)", context="register_ui_loop.self.log")
                self._retry_route_error(page)
                try:
                    retry_url = str(page.url or "").lower()
                except Exception:
                    retry_url = ""
                if "create-account" in retry_url or "log-in" in retry_url or not retry_url:
                    email_submitted = False
                    email_submitted_at = 0.0
                    password_submitted = False
                continue
            try:
                if self._should_probe_session(page) and self._has_chatgpt_session(page, max_age=1.0):
                    self.log("[认证] 认证完成，已获得 ChatGPT 会话")
                    return
            except Exception as exc:
                ignore_best_effort_error(exc, "register_ui_loop.self._should_probe_session", getattr(self, "log", None))
            body_text = ""
            try:
                body_text = self._security_page_text(page)
            except Exception:
                body_text = ""
            if "アカウントを作成できませんでした" in body_text or "could not create account" in body_text.lower():
                if is_icloud:
                    raise AccountFatalError("iCloud 密码注册失败，未开始接收邮箱验证码")
            url = ""
            try:
                url = str(page.url or "")
            except Exception as exc:
                ignore_best_effort_error(exc, "register_ui_loop.str", getattr(self, "log", None))
            if is_icloud and "email-verification" in url and not password_submitted and not getattr(self, "allow_icloud_passwordless_signup", False):
                raise AccountFatalError("iCloud 注册未能进入密码设置页面，已停止验证码接收")
            if is_icloud and not password_submitted and not getattr(self, "allow_icloud_passwordless_signup", False) and self._has_visible_password(page) is False:
                # Try to switch to password mode
                if not password_wait_started:
                    if self._click_password_signup_option(page):
                        self._record_registration_stage("password_mode_selected")
                        safe_call(self.log, "[认证] iCloud邮箱：已点击'使用密码注册'，等待进入密码设置页面", context="register_ui_loop.self.log")
                        password_wait_started = time.time()
                    else:
                        elapsed = time.time() - started
                        try:
                            self.log(f"[认证] iCloud邮箱：等待'使用密码注册'入口 ({int(elapsed)}/60)")
                        except Exception as exc:
                            ignore_best_effort_error(exc, "register_ui_loop.self.log")
            if "add-phone" in url or "phone-verification" in url:
                # Attempt to handle phone step
                try:
                    handled = self._handle_phone_continue_if_visible(page)
                except Exception:
                    handled = False
                if not handled:
                    raise AccountFatalError("当前账号触发手机验证，但未找到可自动处理的电话验证页面")
                continue
            if self._looks_like_authenticator_challenge(body_text, url):
                now = time.time()
                if totp_submitted_at > 0 and now - totp_submitted_at < 20.0:
                    self._wait(0.5)
                    continue
                safe_call(self._select_saved_totp_method_if_visible, page, context="register_ui_loop.self._select_saved_totp_method_if_visible", log_fn=getattr(self, "log", None))
                if self._submit_saved_totp_login_if_visible(page):
                    totp_submitted_at = time.time()
                    self._wait(1.0)
                    continue
            if self._has_visible_password(page) and (
                "password" in url or (is_icloud and password_wait_started)
            ):
                now = time.time()
                # 同一 URL 已提交过密码：5 秒内只等页面变化，不重填
                if url == password_submitted_url and now - password_submitted_at < 5:
                    self._wait(0.25)
                    continue
                # 总时长闸：提交过密码但 60 秒还没推进 → 直接停止整个流程，避免反复重填
                if password_submitted_at > 0 and now - password_submitted_at > 60:
                    self.log("[认证] 密码步骤超过60秒未完成，停止重试")
                    raise TimeoutError("认证流程超时；如果浏览器停在人机验证或异常页面，请手动处理后重试")
                password_submit_started_at = time.time()
                try:
                    ok = self._fill_password_step(page)
                except Exception:
                    ok = False
                if ok:
                    password_submitted_url = url
                    password_submitted_at = time.time()
                    if is_icloud:
                        password_submitted = True
                        otp_min_timestamp = password_submit_started_at
                        self._otp_timestamp_grace_seconds = 2.0
                        self._record_registration_stage("password_submitted")
                        self._record_registration_stage("fresh_otp_waiting")
                        self.log("[认证] iCloud邮箱：密码设置已提交，开始等待邮箱验证码")
                else:
                    self.log("[认证] 密码步骤失败，继续等待页面变化")
                    self._wait(2)
                continue
            if "about-you" in url:
                try:
                    if not self._about_you_current_values_ok(page):
                        self._fill_about_you(page)
                        if not self._about_you_submit_done(page) and not self._about_you_current_values_ok(page):
                            self._wait(1.0)
                            continue
                        submitted = True
                    else:
                        submitted = bool(self._submit_about_you(page))
                    if submitted:
                        about_you_submit_count += 1
                        self.log(f"基础资料提交已推进，等待进入 ChatGPT ({about_you_submit_count}/4)")
                        if not self._page_on_chatgpt(page):
                            self._wait(0.5)
                        if about_you_submit_count >= 3 and "about-you" in str(getattr(page, "url", "") or "").lower():
                            try:
                                page.goto(_rw().CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=30000)
                                self.log("基础资料页已提交完毕，主动跳转 ChatGPT 检查会话")
                            except Exception as exc:
                                ignore_best_effort_error(exc, "register_ui_loop.page.goto", getattr(self, "log", None))
                        if about_you_submit_count >= 5:
                            raise RuntimeError(f"基础资料提交后仍停留在 about-you: {self._auth_page_debug_summary(page)}")
                        continue
                    about_you_submit_count += 1
                    if about_you_submit_count >= 4:
                        diag = getattr(self, "_last_about_you_submit_diagnostic", "")
                        raise RuntimeError(
                            f"基础资料连续提交 {about_you_submit_count} 次仍停留在当前页: {diag}"
                        )
                    safe_call(self.log, f"基础资料仍停留当前页，准备第 {about_you_submit_count + 1} 次提交", context="register_ui_loop.self.log")
                except RuntimeError as exc:
                    if "重渲染" in str(exc) and about_you_submit_count < 3:
                        about_you_submit_count += 1
                        self.log(f"基础资料输入框重渲染，等待后第 {about_you_submit_count} 次重试")
                        self._wait(1.5)
                        continue
                    raise
                except Exception as exc:
                    ignore_best_effort_error(exc, "register_ui_loop.self._about_you_current_values_ok", getattr(self, "log", None))
                self._wait(2.0)
                continue
            if self._has_otp_input(page):
                if is_icloud and not password_submitted and not getattr(self, "allow_icloud_passwordless_signup", False):
                    raise AccountFatalError("iCloud 注册顺序异常：密码设置尚未提交，已停止验证码接收")
                if not email_submitted:
                    safe_call(self._fill_email_if_visible, page, context="register_ui_loop.self._fill_email_if_visible", log_fn=getattr(self, "log", None))
                    email_submitted = True
                    email_submitted_at = time.time()
                    self._record_registration_stage("email_submitted")
                if not otp_submitted:
                    otp_submitted = bool(self._submit_email_code(page, otp_min_timestamp))
                    if otp_submitted:
                        self._record_registration_stage("otp_confirmed")
                self._wait(0.35)
                continue
            if not email_submitted:
                try:
                    if self._fill_email_if_visible(page):
                        email_submitted = True
                        email_submitted_at = time.time()
                        self._record_registration_stage("email_submitted")
                        continue
                except Exception as exc:
                    ignore_best_effort_error(exc, "register_ui_loop.self._fill_email_if_visible", getattr(self, "log", None))
            # 邮箱已提交但还没看到 OTP/密码框：缩短轮询间隔，加快进入下一步
            if email_submitted:
                self._wait(0.45)
                continue
            try:
                if not self._click_auth_entry_if_visible(page):
                    summary = self._auth_page_debug_summary(page)
                    now = time.time()
                    if self._is_blank_auth_shell(summary, body_text):
                        if not blank_page_started_at:
                            blank_page_started_at = now
                        blank_elapsed = now - blank_page_started_at
                        if blank_elapsed >= blank_page_reload_after:
                            if blank_page_reloads < blank_page_reload_limit:
                                blank_page_reloads += 1
                                blank_page_started_at = now
                                last_wait_log_summary = ""
                                wait_log_repeat_count = 0
                                try:
                                    self.log(
                                        f"[认证] 页面持续白屏 {int(blank_elapsed)}s（前端资源加载中断），自动重载页面 ({blank_page_reloads}/{blank_page_reload_limit})"
                                    )
                                except Exception as exc:
                                    ignore_best_effort_error(exc, "register_ui_loop.self.log")
                                try:
                                    page.reload(wait_until="domcontentloaded", timeout=30000)
                                except Exception as reload_exc:
                                    try:
                                        self.log(f"[认证] 白屏重载异常: {type(reload_exc).__name__}: {str(reload_exc)[:120]}")
                                    except Exception as exc:
                                        ignore_best_effort_error(exc, "register_ui_loop.self.log")
                                continue
                            raise ProxyExitCheckError(
                                f"认证页持续白屏（已自动重载 {blank_page_reloads} 次仍未加载可操作入口，请检查代理稳定性）: {summary}"
                            )
                    else:
                        blank_page_started_at = 0.0
                    if summary != last_wait_log_summary or now - last_wait_log_at >= 15.0:
                        suffix = (
                            f"（同状态持续 {wait_log_repeat_count + 1}s）"
                            if (summary == last_wait_log_summary and wait_log_repeat_count > 0)
                            else ""
                        )
                        safe_call(self.log, f"[认证] 等待页面可操作入口: {summary}{suffix}", context="register_ui_loop.self.log")
                        last_wait_log_summary = summary
                        last_wait_log_at = now
                        wait_log_repeat_count = 0
                    else:
                        wait_log_repeat_count += 1
                else:
                    blank_page_started_at = 0.0
            except ProxyExitCheckError:
                raise
            except TimeoutError as exc:
                ignore_best_effort_error(exc, "register_ui_loop.self._click_auth_entry_if_visible", getattr(self, "log", None))
            except Exception as exc:
                ignore_best_effort_error(exc, "register_ui_loop.self._click_auth_entry_if_visible", getattr(self, "log", None))
            self._wait(1.0)
        raise RuntimeError("认证流程超时；如果浏览器停在人机验证或异常页面，请手动处理后重试")

    @staticmethod
    def _is_blank_auth_shell(summary: str, body_text: str = "") -> bool:
        """判断认证页是否停在 JS 未加载出来的纯白/502 死页（排除 Cloudflare 人机挑战页）。"""
        text = str(summary or "")
        body = str(body_text or "").strip()
        lowered_summary = text.lower()
        lowered_body = body.lower()
        cf_markers = ("just a moment", "cloudflare", "verify you are human", "turnstile")
        if any(marker in lowered_summary or marker in lowered_body for marker in cf_markers):
            return False
        if "buttons=[]" not in text or "inputs=[]" not in text:
            return False
        if (
            "title= " in text
            or text.endswith("title=")
            or not body
            or "502 bad gateway" in lowered_body
            or "504 gateway" in lowered_body
        ):
            return True
        return False

    def _register_hybrid(self, page, context):
        """API 驱动注册状态机：authorize/continue -> 邮箱OTP -> (手机OTP) -> 会话。

        页面只保留 URL/cookies 用于判定分支；React 应用被拦截，认证全走同源 fetch。
        遇到 about-you/密码/Turnstile/未知页面等无 API 的环节，抛 NeedsUIFallback 由外层统一兜底。
        """
        started = time.time()
        deadline = started + 600
        email = str(getattr(self.account, "email", "") or "").strip().lower()
        is_icloud = email.endswith(("@icloud.com", "@me.com", "@mac.com"))
        otp_min_timestamp = time.time()
        email_submitted = False
        otp_submitted = False
        password_registered = False
        about_you_attempted = False
        while time.time() < deadline:
            self._ensure_flow_alive(page)
            try:
                if self._should_probe_session(page) and self._has_chatgpt_session(page, max_age=1.0):
                    self.log("[认证] 认证完成，已获得 ChatGPT 会话")
                    return
            except Exception as exc:
                ignore_best_effort_error(exc, "register_hybrid.self._should_probe_session", getattr(self, "log", None))
            if self._detect_route_error(page):
                raise ProxyExitCheckError(
                    "OpenAI 页面网络错误，当前认证代理不可用: " + self._auth_page_debug_summary(page)
                )
            url = ""
            try:
                url = str(page.url or "")
            except Exception as exc:
                ignore_best_effort_error(exc, "register_hybrid.str", getattr(self, "log", None))
            if "add-phone" in url or "phone-verification" in url:
                try:
                    handled = self._handle_add_phone_via_api(page)
                    if not handled:
                        raise NeedsUIFallback("手机验证")
                except NeedsUIFallback:
                    raise
                except Exception:
                    raise NeedsUIFallback("手机验证")
                continue
            if "about-you" in url:
                if not getattr(self, "_hybrid_about_you_api_attempted", False) and not about_you_attempted:
                    about_you_attempted = True
                    self._hybrid_about_you_api_attempted = True
                    try:
                        if self._submit_about_you_via_api(page):
                            self.log("基础资料已通过接口提交（create_account）")
                            continue
                    except Exception as exc:
                        ignore_best_effort_error(exc, "register_hybrid.self._submit_about_you_via_api", getattr(self, "log", None))
                raise NeedsUIFallback("about-you 表单")
            if self._looks_like_authenticator_challenge("", url):
                raise NeedsUIFallback("验证器 MFA 登录")
            if "password" in url or self._has_visible_password(page):
                if not password_registered:
                    try:
                        password_registered = bool(self._register_via_password_api(page))
                        if password_registered:
                            self._hybrid_password_registered = True
                            self.log("已通过密码模式注册（user/register），账号自带密码")
                    except TurnstileGateError as exc:
                        raise ProxyExitCheckError(f"密码注册触发 Turnstile，需更换出口重试: {exc}")
                    except Exception as exc:
                        raise ProxyExitCheckError(f"密码注册失败（不降级为无密码），需更换出口重试: {exc}")
                continue
            if "email-verification" in url or self._has_otp_input(page):
                if not otp_submitted:
                    try:
                        ok = self._submit_email_code(page, otp_min_timestamp)
                        if ok:
                            otp_submitted = True
                            self.log("已通过接口提交邮箱验证码")
                    except Exception as exc:
                        ignore_best_effort_error(exc, "register_hybrid.self._submit_email_code", getattr(self, "log", None))
                self._wait(2)
                continue
            if "consent" in url or "workspace" in url:
                raise NeedsUIFallback("consent/workspace 页面")
            if "log-in" in url or "oauth/authorize" in url or "/login" in url:
                if not email_submitted:
                    try:
                        continue_url = self._authorize_continue_via_api(page)
                        if continue_url:
                            email_submitted = True
                            self._goto_continue(page, continue_url)
                            self.log("已提交邮箱，等待跳转到验证码页")
                            continue
                    except AuthAccountStateError as exc:
                        safe_call(self.log, f"[认证] {exc}，自动改用登录流程", context="register_hybrid.self.log")
                        self._account_marked_existing = True
                        return self._login_existing_account(page, context)
                    except NeedsUIFallback as exc:
                        raise
                self._wait(1)
                continue
            try:
                summary = self._auth_page_debug_summary(page)
            except Exception:
                summary = ""
            safe_call(self.log, f"[认证] 等待跳转: {summary}", context="register_hybrid.self.log")
            self._wait(1.0)
        raise RuntimeError("认证流程超时；如果浏览器停在人机验证或异常页面，请手动处理后重试")

    def _submit_saved_totp_login_if_visible(self, page):
        self._ensure_flow_alive(page)
        if not self._looks_like_authenticator_challenge(self._security_page_text(page), page.url):
            return False
        secret = str(getattr(self.account, "openai_totp_secret", "") or "").strip()
        provider = getattr(self.account, "openai_totp_provider", None)
        if not secret and not callable(provider):
            raise LoginVerificationError("检测到验证器 MFA 登录页，但账号记录缺少已保存的 MFA 密钥")
        inputs = self._mfa_code_inputs(page)
        if not inputs:
            return False
        # 外部 TOTP 供应器优先：用于人工/远端实时取码（2fa.run 等），
        # 拿不到有效码时回退到本地密钥计算。
        code = ""
        remaining_seconds = 0
        if callable(provider):
            try:
                got = provider()
                if isinstance(got, (tuple, list)) and len(got) >= 2:
                    code, remaining_seconds = str(got[0]), int(got[1])
                elif got:
                    code = str(got)
            except Exception as exc:
                self.log(f"[认证] 外部 TOTP 获取失败: {type(exc).__name__}: {str(exc)[:80]}")
        if not code:
            if not secret:
                raise LoginVerificationError("外部 TOTP 取码失败，且账号无本地 MFA 密钥")
            try:
                code, remaining_seconds = _rw().generate_totp(secret)
            except Exception as exc:
                raise LoginVerificationError("保存的 MFA 密钥无法生成验证码，登录停止") from exc
        # 剩余时间太短（<=5s）时等下一个 30s 窗口，避免提交瞬间过期导致 OpenAI 拒绝
        # 外部供应器给的码没有可靠倒计时（remaining_seconds=0）时直接提交，不再等待。
        if remaining_seconds and remaining_seconds <= 5:
            self._wait(remaining_seconds + 1)
            if callable(provider) and not secret:
                try:
                    got = provider()
                    if isinstance(got, (tuple, list)) and len(got) >= 2:
                        code = str(got[0])
                    elif got:
                        code = str(got)
                except Exception as exc:
                    ignore_best_effort_error(exc, "submit_saved_totp_login_if_visible.provider", getattr(self, "log", None))
            else:
                try:
                    code, _ = _rw().generate_totp(secret)
                except Exception as exc:
                    raise LoginVerificationError("保存的 MFA 密钥无法生成验证码，登录停止") from exc
        self._ensure_flow_alive(page)
        # 多 box（一格一位）和单 box 两种布局：6 格分别填 1 位，否则整个 6 位填第一框
        code_str = str(code)
        if len(inputs) >= 6:
            ok_all = True
            for index, char in enumerate(code_str[:6]):
                try:
                    if not self._force_fill_locator(inputs[index], char):
                        inputs[index].fill(char)
                except Exception:
                    ok_all = False
                    break
            if not ok_all:
                raise MFAFormSubmissionError("MFA 验证码未能填入全部输入框")
        else:
            try:
                if not self._force_fill_locator(inputs[0], code_str):
                    inputs[0].fill(code_str)
            except Exception as exc:
                raise MFAFormSubmissionError("MFA 验证码未能填入输入框") from exc
        self._wait(0.4)
        # 多 box 填完后可能自动提交；如果还在 MFA 页面，再触发提交
        try:
            still = self._mfa_code_inputs(page)
        except Exception:
            still = []
        if still:
            self._ensure_flow_alive(page)
            verification = getattr(self, "_login_verification", None)
            # Segmented controls may submit as soon as the last digit is filled.
            if not (verification and verification.request_started("mfa")):
                if not self._submit_mfa_code_form(page, list(still)):
                    raise MFAFormSubmissionError("MFA 表单未能触发提交")
        safe_call(self.log, "重新登录已发送验证器 MFA 验证码，等待校验结果（敏感内容未写入日志）", context="submit_saved_totp_login_if_visible.self.log")
        return True

    @staticmethod
    def _looks_like_authenticator_challenge(text, url):
        text = str(text or "").lower()
        url = str(url or "").lower()
        text_hints = (
            "authenticator app", "authentication app", "google authenticator",
            "code from your authenticator", "認証アプリ", "id を検証する方法を選択",
            "google authenticator または同様のもの", "ワンタイム認証コード",
            "验证器应用", "身份验证器", "认证器应用",
        )
        url_hints = ("/mfa", "totp", "authenticator", "mfa/challenge")
        if any(h in text for h in text_hints):
            return True
        return any(h in url for h in url_hints)

    def _select_saved_totp_method_if_visible(self, page):
        """Advance the MFA method chooser to the authenticator-code form."""
        url = ""
        try:
            url = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "select_saved_totp_method_if_visible.str", getattr(self, "log", None))
        chooser_hints = (
            'choose a method to verify', 'choose how to verify', 'select a verification method',
            'verification method', 'id を検証する方法を選択', 'id を検証する方法', '本人確認方法を選択',
            '本人確認方法', '検証方法を選択', '验证身份的方法',
            '选择验证方式', '选择一种验证方法', 'elige un método de verificación',
        )
        body = ""
        try:
            body = (self._security_page_text(page) or "").lower()
        except Exception:
            body = ""
        is_chooser = any(h in body for h in chooser_hints)
        secret = str(getattr(self.account, "openai_totp_secret", "") or "").strip()
        if not secret:
            if is_chooser or "mfa" in url.lower() or "email-verification" in url.lower():
                email_method_texts = (
                    "Email me a code", "Email me a login code", "Email a code",
                    "Send code via email", "Send code to email", "Email",
                    "メールでコードを送信", "メールで送信", "メールを送信", "メール",
                    "通过电子邮件发送验证码", "发送到邮箱", "邮箱验证", "电子邮件",
                )
                clicked_email = False
                try:
                    clicked_email = bool(self._click_button_by_text(page, email_method_texts))
                except Exception:
                    clicked_email = False
                if not clicked_email:
                    try:
                        clicked_email = bool(self._click_visible_text_any(page, email_method_texts))
                    except Exception:
                        clicked_email = False
                if not clicked_email and hasattr(page, "evaluate"):
                    email_js = """() => {
                        const visible = el => {
                            const r = el.getBoundingClientRect();
                            const s = getComputedStyle(el);
                            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                        };
                        const nodes = Array.from(document.querySelectorAll('button, a, [role="button"], label, [role="radio"], div'))
                            .filter(visible).filter(el => !el.disabled);
                        const target = nodes.find(el => /e-?mail|メール|邮箱|郵件|correo/i.test(String(el.textContent || '')));
                        if (!target) return false;
                        target.click();
                        return true;
                    }"""
                    try:
                        clicked_email = bool(page.evaluate(email_js))
                    except Exception:
                        clicked_email = False
                if clicked_email:
                    self.log("无保存的 MFA 密钥，已自动改选邮箱验证码方式")
                    safe_call(getattr(page, "wait_for_timeout", None), 1200, context="select_saved_totp_method_if_visible.page.wait_for_timeout", log_fn=getattr(self, "log", None))
                    return True
            safe_call(self.log, "检测到验证器 MFA 方法选择页，但账号记录缺少已保存的 MFA 密钥", context="select_saved_totp_method_if_visible.self.log")
            return False
        if not is_chooser:
            return False
        # First try text click
        target_texts = (
            'Google Authenticator or similar', 'Google Authenticator or equivalent',
            'Google Authenticator または同様のもの', 'Google Authenticator', 'Authenticator app',
            'Authentication app', '验证器应用', '身份验证器应用', '认证器应用',
        )
        try:
            if self._click_visible_text_any(page, target_texts):
                self.log("重新登录已自动选择验证器 MFA 方式")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "select_saved_totp_method_if_visible.self._click_visible_text_any", getattr(self, "log", None))
        js = r"""() => {
                    const visible = el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                    };
                    const candidates = Array.from(document.querySelectorAll('button, a, [role="button"]'))
                        .filter(visible)
                        .filter(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true');
                    const target = candidates.find(el => {
                        const text = String(el.textContent || el.getAttribute('aria-label') || '')
                            .replace(/\s+/g, ' ').trim();
                        return /Google\s+Authenticator|Authenticator\s+app|Authentication\s+app|認証アプリ|验证器应用|身份验证器|认证器应用/i.test(text);
                    });
                    if (!target) return false;
                    target.scrollIntoView({block: 'center', inline: 'center'});
                    target.click();
                    return true;
                }"""
        try:
            if page.evaluate(js):
                self.log("重新登录已通过页面控件选择验证器 MFA 方式")
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "select_saved_totp_method_if_visible.page.evaluate", getattr(self, "log", None))
        return False

