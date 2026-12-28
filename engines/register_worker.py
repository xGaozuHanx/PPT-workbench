from __future__ import annotations

"""OpenAI 注册与浏览器授权的后台工作线程实现。"""

# ---- 导入 ----
import base64
import hashlib
import json
from pathlib import Path
import random
import re
import shutil
import sys
import threading
import time
import uuid
from typing import NamedTuple
from adapters.account_io import split_international_phone_for_form
from adapters.app_common import AUTH_NETWORK_ERROR_STATUS, CHROMIUM_INCOGNITO_ARG, KEPT_REGISTER_BROWSER_SESSIONS, MAX_PHONE_VERIFICATION_ATTEMPTS, _detect_link_proxy_exits_concurrently, _log_link_proxy_group
from core.fingerprint import COUNTRY_PHONE_PREFIX, currency_for_country, generate_fingerprint_for_exit, generate_register_fingerprint, generate_team_fingerprint, random_profile
from core.app_models import AmountMismatchError, AuthAccountStateError, ProxyExitCheckError
from core.core_utils import pkce_code_challenge, random_urlsafe_string
from datetime import datetime, timezone
from html import unescape
from adapters.icloud_auth_capture import install_icloud_auth_capture
from core.login_verification import LoginVerificationError, LoginVerificationObserver, MFAFormSubmissionError
from adapters.mail_core import HotmailOtpReader
from adapters.openai_auth import AUTH_ACCOUNT_DEACTIVATED_HINT, AUTH_AUTHORIZE_CONTINUE_URL, AUTH_BASE_URL, AUTH_EMAIL_OTP_SEND_URL, AUTH_EMAIL_OTP_VALIDATE_URL, AUTH_OAUTH_TOKEN_URLS, AUTH_PHONE_OTP_VALIDATE_URL, AUTH_PHONE_SEND_URL, AUTH_WORKSPACE_SELECT_URL, DEFAULT_CLIENT_ID, DEFAULT_REDIRECT_URI, generate_sentinel_answer, is_openai_account_deactivated_error, normalize_auth_continue_url, normalize_openai_auth_record, openai_browser_headers
from core.paths import APP_DIR
from playwright.sync_api import Error as PlaywrightError, sync_playwright
from core.playwright_cancellation import BrowserCancellation
from adapters.proxy_core import CHATGPT_BASE_URL, detect_proxy_health
from core.task_control import TaskCancelledError, check_task_cancelled, run_cancellable, wait_for_task
from core.totp_2fa import generate_totp, normalize_totp_secret
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlencode, urlparse
# ---- 导入结束 ----


from engines.register_worker_pkg import (
    ABOUT_YOU_SUBMIT_LOCKS,
    ABOUT_YOU_SUBMIT_LOCKS_GUARD,
    AUTH_CDN_CACHE_EXTS,
    AUTH_CDN_CACHE_HOST,
    AUTH_CDN_CACHE_MAX_FILE_BYTES,
    AUTH_CDN_CACHE_MAX_MEM_ENTRIES,
    AUTH_CDN_CACHE_TTL_SECONDS,
    AUTH_CDN_STATIC_CACHE,
    AboutYouMixin,
    AccountFatalError,
    BANDWIDTH_BLOCKED_HOSTS,
    BoundWorkerField,
    BrowserContextMixin,
    CHATGPT_FRONTEND_BLOCK_HOSTS,
    LOGIN_VERIFICATION_MAX_ATTEMPTS,
    LOGIN_VERIFICATION_RESPONSE_TIMEOUT,
    LoginAndSessionMixin,
    NeedsLogin,
    NeedsUIFallback,
    PageChannelProbe,
    PhoneVerifyMixin,
    REGISTRATION_ACCOUNT_PROBE_PATHS,
    REGISTRATION_CAPTURE_CHATGPT_PATHS,
    REGISTRATION_PAGE_ALLOWED_API_PATHS,
    RegistrationReadinessError,
    SecurityBrowserMixin,
    SignupAndReadinessMixin,
    TeamOAuthAndPaylinkMixin,
    TurnstileGateError,
    WorkerComponents,
    WorkerConfig,
    WorkerRuntimeState,
    WorkerTrafficStats,
    _AuthCdnStaticCache,
    _AuthEndpointObserver,
    _is_cacheable_auth_cdn_asset,
    _redact_auth_diagnostic_text,
    register_worker_facade,
)


class OpenAIRegisterPayLinkWorker(
    BrowserContextMixin,
    LoginAndSessionMixin,
    SignupAndReadinessMixin,
    PhoneVerifyMixin,
    AboutYouMixin,
    TeamOAuthAndPaylinkMixin,
    SecurityBrowserMixin,
):
    # Legacy configuration attribute bindings -> self.config.<field>
    account = BoundWorkerField("config", ("account",), "account")
    payment_mode = BoundWorkerField("config", ("payment_mode",), "payment_mode")
    headless = BoundWorkerField("config", ("headless",), "headless")
    register_proxy = BoundWorkerField("config", ("register_proxy",), "register_proxy")
    extract_proxy = BoundWorkerField("config", ("extract_proxy",), "extract_proxy")
    phone_provider = BoundWorkerField("config", ("phone_provider",), "phone_provider")
    bandwidth_saver = BoundWorkerField("config", ("bandwidth_saver",), "bandwidth_saver")
    block_chatgpt_frontend = BoundWorkerField(
        "config", ("block_chatgpt_frontend",), "block_chatgpt_frontend"
    )
    login_only = BoundWorkerField("config", ("login_only",), "login_only")
    stop_event = BoundWorkerField("config", ("stop_event",), "stop_event")
    low_traffic_api = BoundWorkerField("config", ("low_traffic_api",), "low_traffic_api")
    signup_promo_campaign = BoundWorkerField(
        "config", ("signup_promo_campaign",), "signup_promo_campaign"
    )
    existing_storage_state_json = BoundWorkerField(
        "config", ("existing_storage_state_json",), "existing_storage_state_json"
    )
    use_protocol_login = BoundWorkerField(
        "config", ("use_protocol_login",), "use_protocol_login"
    )

    # Legacy runtime state attribute bindings -> self.state.<field>
    active_register_phone = BoundWorkerField(
        "state", ("active_register_phone",), "active_register_phone"
    )
    otp_reader = BoundWorkerField("state", ("otp_reader",), "otp_reader")
    fingerprint = BoundWorkerField("state", ("fingerprint",), "fingerprint")
    current_proxy_health = BoundWorkerField(
        "state", ("current_proxy_health",), "current_proxy_health"
    )
    _traffic_bytes = BoundWorkerField("state", ("traffic", "bytes_map"), "_traffic_bytes")
    _traffic_detail = BoundWorkerField("state", ("traffic", "detail_map"), "_traffic_detail")
    _locally_fulfilled_counts = BoundWorkerField(
        "state", ("traffic", "locally_fulfilled_counts"), "_locally_fulfilled_counts"
    )
    _auth_cdn_cache_hits = BoundWorkerField(
        "state", ("traffic", "auth_cdn_cache_hits"), "_auth_cdn_cache_hits"
    )
    _auth_cdn_cache_saved_bytes = BoundWorkerField(
        "state", ("traffic", "auth_cdn_cache_saved_bytes"), "_auth_cdn_cache_saved_bytes"
    )
    enable_auth_cdn_cache = BoundWorkerField(
        "state", ("enable_auth_cdn_cache",), "enable_auth_cdn_cache"
    )
    cache_register_proxy_health = BoundWorkerField(
        "state", ("cache_register_proxy_health",), "cache_register_proxy_health"
    )
    allow_auth_cdn = BoundWorkerField("state", ("allow_auth_cdn",), "allow_auth_cdn")
    allow_turnstile = BoundWorkerField("state", ("allow_turnstile",), "allow_turnstile")
    _account_marked_existing = BoundWorkerField(
        "state", ("account_marked_existing",), "_account_marked_existing"
    )
    _registration_profile = BoundWorkerField(
        "state", ("registration_profile",), "_registration_profile"
    )
    _registration_stage = BoundWorkerField(
        "state", ("registration_stage",), "_registration_stage"
    )
    _registration_network_evidence = BoundWorkerField(
        "state", ("registration_network_evidence",), "_registration_network_evidence"
    )
    # 页面内 /api/auth/session 探测结果缓存：(monotonic 时间, 是否已登录, payload)
    # 长轮询循环里每轮都重新 fetch 会额外增加一整趟代理往返，复用可省掉重复探测。
    _session_probe_cache = BoundWorkerField(
        "state", ("session_probe_cache",), "_session_probe_cache"
    )
    _password_submit_accepted = BoundWorkerField(
        "state", ("password_submit_accepted",), "_password_submit_accepted"
    )
    _otp_timestamp_grace_seconds = BoundWorkerField(
        "state", ("otp_timestamp_grace_seconds",), "_otp_timestamp_grace_seconds"
    )

    def __init__(self, account, payment_mode, headless, register_proxy, extract_proxy, log, phone_provider=None, link_create_proxy=None, link_followup_proxy=None, link_approve_proxy=None, require_japan_extract_proxy: bool = False, bandwidth_saver: bool = False, block_chatgpt_frontend: bool = True, login_only: bool = False, stop_event=None, low_traffic_api: bool = False, signup_promo_campaign: str = "", existing_storage_state_json: str = "", use_protocol_login: bool = True):
        self.log = log
        self.config = WorkerConfig.from_init_args(
            account=account,
            payment_mode=payment_mode,
            headless=headless,
            register_proxy=register_proxy,
            extract_proxy=extract_proxy,
            phone_provider=phone_provider,
            link_create_proxy=link_create_proxy,
            link_followup_proxy=link_followup_proxy,
            link_approve_proxy=link_approve_proxy,
            require_japan_extract_proxy=require_japan_extract_proxy,
            bandwidth_saver=bandwidth_saver,
            block_chatgpt_frontend=block_chatgpt_frontend,
            login_only=login_only,
            stop_event=stop_event,
            low_traffic_api=low_traffic_api,
            signup_promo_campaign=signup_promo_campaign,
            existing_storage_state_json=existing_storage_state_json,
            use_protocol_login=use_protocol_login,
        )
        self.state = WorkerRuntimeState.create_default(
            fingerprint=generate_register_fingerprint(),
        )
        self.components = WorkerComponents(self)
        if self.config.is_icloud_signup:
            self.log("[初始化] iCloud邮箱检测到，将使用完整UI注册流程")
            self.log("[初始化] 程序将自动点击'使用密码注册'并填写密码，然后等待验证码")
        if self.config.has_custom_link_proxies:
            create_proxy, followup_proxy, approve_proxy = self.config.resolved_link_proxies()
            self.link_create_proxy = create_proxy
            self.link_followup_proxy = followup_proxy
            self.link_approve_proxy = approve_proxy
            self.require_japan_extract_proxy = self.config.require_japan_extract_proxy

    def _start_auth_session(self, p, label):
        """仅登录路径：代理健康检查与 IMAP 预连跑在后台线程，主线程同时启动浏览器。

        `sync_playwright()` 的 greenlet 不能跨线程切换，浏览器启动必须留在主工作线程。
        健康检查是 requests/socket 纯 io，可在线程跑；它的结果（指纹 country）必须先就绪，
        才能调用 `_new_browser_context`，因此浏览器启动自然排在健康检查之后。
        并行提速来自健康检查与 IMAP 预连同时进行。
        """
        self._check_cancelled()
        proxy = self.register_proxy
        interactive_web_login = bool(getattr(self, "_interactive_web_login", False))
        results: dict = {}

        def run_health() -> None:
            try:
                proxy_url = proxy.chain_url or proxy.local_proxy or proxy.dynamic_proxy
                cache_key = (str(proxy.dynamic_proxy or proxy.local_proxy or proxy_url or ""), False)
                use_cache = bool(getattr(self, "cache_register_proxy_health", False))
                cache_ttl = 600.0 if not str(proxy.dynamic_proxy or "").strip() else 180.0
                health = None
                if use_cache:
                    with self._PROXY_HEALTH_CACHE_LOCK:
                        cached = self._PROXY_HEALTH_CACHE.get(cache_key)
                        if cached and (time.monotonic() - cached[0]) < cache_ttl and cached[1].success:
                            health = cached[1]
                if health is None:
                    health = detect_proxy_health(proxy_url, check_stripe=False)
                    if use_cache and health.success:
                        with self._PROXY_HEALTH_CACHE_LOCK:
                            self._PROXY_HEALTH_CACHE[cache_key] = (time.monotonic(), health)
                results["health"] = (True, health)
            except Exception as exc:
                results["health"] = (False, exc)

        def run_otp() -> None:
            reader = None
            try:
                reader = self.otp_reader or self._new_otp_reader()
                reader.connect()
                self._check_cancelled()
                self.otp_reader = reader
                results["otp"] = (True, None)
            except Exception as exc:
                results["otp"] = (False, exc)
                if reader is not None:
                    reader.close()

        threads = [
            threading.Thread(target=run_health, daemon=True),
            threading.Thread(target=run_otp, daemon=True),
        ]
        for thread in threads:
            thread.start()

        # 浏览器启动留在主线程（greenlet 限制），等健康检查完成后由主线程亲自 launch。
        # IMAP 预连继续在后台跑。
        while threads[0].is_alive():
            self._wait(0.1)
        self._check_cancelled()

        health_ok, health_value = results.get("health", (False, RuntimeError("代理健康检查未返回")))
        if not health_ok:
            if isinstance(health_value, Exception):
                raise health_value
            raise ProxyExitCheckError(f"{label}代理健康检查失败: {health_value}", "代理检测失败")
        health = health_value
        if not health.success:
            detail = health.summary
            if not (proxy.chain_url or proxy.local_proxy or proxy.dynamic_proxy):
                detail += (
                    "；当前为直连检测，程序不会读取系统代理环境变量。"
                    "如本机直连 ChatGPT 超时，请在“本地代理”填写 http://127.0.0.1:端口，"
                    "或启用注册动态代理池/导入可用代理。"
                )
            raise ProxyExitCheckError(f"{label}代理健康检查失败: {detail}", "代理检测失败")

        self.current_proxy_health = health
        try:
            self.fingerprint = generate_fingerprint_for_exit(health)
        except Exception:
            country = str(getattr(health, "country", "") or "")
            self.fingerprint = generate_register_fingerprint() if not country else generate_register_fingerprint()

        browser, context = self._new_browser_context(p, proxy)
        try:
            context.clear_cookies()

            # 浏览器起来后最多再等 IMAP 预连收尾几秒
            otp_deadline = time.monotonic() + 5
            while threads[1].is_alive() and time.monotonic() < otp_deadline:
                self._wait(0.1)
            self._check_cancelled()
            otp_ok, otp_value = results.get("otp", (False, RuntimeError("邮箱预连未返回")))
            if not otp_ok:
                self.log(f"[邮箱] IMAP 预连失败，将在读取验证码时惰性重连: {str(otp_value)[:160]}")

            self.log(
                f"[代理] {label}出口检查通过: {health.ip} {health.location or health.country} "
                f"{health.timezone or 'UTC'} ChatGPT={health.chatgpt_status} "
                f"Stripe=跳过（非支付入口）"
            )
            self.log(
                f"浏览器指纹: Chrome/{self.fingerprint.chrome_major} "
                f"{self.fingerprint.viewport_width}x{self.fingerprint.viewport_height} "
                f"{self.fingerprint.locale} {self.fingerprint.timezone} "
                f"cpu={self.fingerprint.hardware_concurrency} mem={self.fingerprint.device_memory}"
            )
        except BaseException:
            self._close_browser(context, browser)
            raise
        return context, browser

    def _run_protocol_login(self, *, check_trial_eligibility: bool = True, allow_cookie_refresh: bool = True):
        """纯 HTTP 协议登录（无浏览器 / 无 Playwright），获取 Session 与 Storage State。"""
        from engines.protocol_login_core import login_account_via_protocol

        self._check_cancelled()
        proxy_url = str(
            getattr(self.register_proxy, "chain_url", "")
            or getattr(self.register_proxy, "dynamic_proxy", "")
            or getattr(self.register_proxy, "local_proxy", "")
            or ""
        )
        result = login_account_via_protocol(
            self.account,
            proxy_url,
            log=self.log,
            stop_event=getattr(self, "stop_event", None),
            existing_storage_state_json=str(getattr(self, "existing_storage_state_json", "") or ""),
            allow_cookie_refresh=allow_cookie_refresh,
        )
        self._check_cancelled()
        _ = check_trial_eligibility
        self._check_cancelled()
        self.saved_session_result = result
        return result

    def run(self):
        if self.login_only and getattr(self, "use_protocol_login", False):
            return self._run_protocol_login(check_trial_eligibility=False, allow_cookie_refresh=True)
        register_browser = None
        register_context = None
        extract_browser = None
        extract_context = None
        register_page = None
        with sync_playwright() as p:
            readiness = None
            try:
                self._check_cancelled()
                if self.login_only:
                    register_context, register_browser = self._start_auth_session(p, "认证")
                else:
                    self._prepare_fingerprint_for_proxy(self.register_proxy, "认证", check_stripe=False)
                    self._preconnect_otp_reader()
                    register_browser, register_context = self._new_browser_context(p, self.register_proxy)
                    register_context.clear_cookies()
                    fp = self.fingerprint
                    self.log(
                        f"浏览器指纹: Chrome/{fp.chrome_major} {fp.viewport_width}x{fp.viewport_height}"
                        f" {fp.locale} {fp.timezone} cpu={fp.hardware_concurrency} mem={fp.device_memory}"
                    )
                register_page = register_context.new_page()
                self._log_browser_proxy_status(register_page, self.register_proxy, "认证浏览器代理")
                if self.login_only:
                    self._login_existing_account(register_page, register_context)
                else:
                    self._register(register_page, register_context)
                    if not self._account_marked_existing:
                        readiness = self._finalize_registration_readiness(register_page, register_context)
                self._check_cancelled()
                self.log("[认证] 认证完成，当前窗口保持打开；开始读取 Session 信息")
                result = self._extract_session_info(
                    register_context,
                    readiness,
                    check_trial_eligibility=not getattr(self, "skip_post_register_trial_check", False),
                )
                self._check_cancelled()
                self.saved_session_result = result
                return result
            except (TaskCancelledError, LoginVerificationError, RegistrationReadinessError):
                raise
            except Exception:
                self._check_cancelled()
                # 页面异常但已登录成功：忽略异常、继续读 Session（浏览器已登录就还能用）
                if (
                    register_context
                    and register_browser
                    and register_page
                    and self._has_chatgpt_session(register_page)
                ):
                    self.log("[认证] 检测到浏览器已登录成功，忽略前序页面异常并读取 Session")
                    readiness = None
                    if not self.login_only and not self._account_marked_existing:
                        readiness = self._finalize_registration_readiness(register_page, register_context)
                    result = self._extract_session_info(register_context, readiness)
                    self._check_cancelled()
                    return result
                raise
            finally:
                try:
                    if self.otp_reader:
                        self.otp_reader.close()
                finally:
                    self._close_browser(register_context, register_browser)
                    self._close_browser(extract_context, extract_browser)
                    self._log_traffic_summary()

    def run_auth_only(self, *, on_authenticated=None):
        if self.login_only:
            return self._run_interactive_web_login(on_authenticated)
        browser = None
        context = None
        page = None
        with sync_playwright() as p:
            try:
                self._check_cancelled()
                if self.login_only:
                    context, browser = self._start_auth_session(p, "认证")
                else:
                    self._prepare_fingerprint_for_proxy(self.register_proxy, "认证", check_stripe=False)
                    self._preconnect_otp_reader()
                    browser, context = self._new_browser_context(p, self.register_proxy)
                    context.clear_cookies()
                page = context.new_page()
                self._log_browser_proxy_status(page, self.register_proxy, "认证浏览器代理")
                if self.login_only:
                    self._login_existing_account(page, context)
                else:
                    self._register(page, context)
                    if not self._account_marked_existing:
                        self._finalize_registration_readiness(page, context)
                self._check_cancelled()
                self.log(
                    "[认证] 登录完成，准备关闭临时浏览器会话"
                    if self.login_only
                    else "[认证] 注册完成，准备关闭临时浏览器会话"
                )
            except (TaskCancelledError, LoginVerificationError, RegistrationReadinessError):
                raise
            except Exception:
                self._check_cancelled()
                if context and browser and page and self._has_chatgpt_session(page):
                    if not self.login_only and not self._account_marked_existing:
                        self._finalize_registration_readiness(page, context)
                    self._check_cancelled()
                    self.log("[认证] 检测到浏览器已登录成功，忽略前序页面异常并完成收尾")
                else:
                    raise
            finally:
                try:
                    if self.otp_reader:
                        self.otp_reader.close()
                finally:
                    self._close_browser(context, browser)

    def _run_interactive_web_login(self, on_authenticated=None):
        # This is a user-facing web window, so every normal resource must load.
        self.headless = False
        self.bandwidth_saver = False
        self.block_chatgpt_frontend = False
        self.low_traffic_api = False
        self._interactive_web_login = True
        context = browser = None
        with sync_playwright() as p:
            try:
                self._check_cancelled()
                context, browser = self._start_auth_session(p, "网页登录")
                page = context.new_page()
                self._log_browser_proxy_status(page, self.register_proxy, "网页登录浏览器代理")
                self._login_existing_account(page, context)
                self._check_cancelled()
                page_opened_at = time.monotonic()
                self._open_web_login_page(page)
                self.log(f"[网页加载] 页面 DOM 已就绪（{time.monotonic() - page_opened_at:.1f}s），前端资源继续正常加载")
                self._log_web_login_resources(page)
                page.bring_to_front()
                self._check_cancelled()
                # Hand the window to the user; later task stops must leave it open.
                self._release_browser_cancellation(context, browser)
                if self.otp_reader:
                    self.otp_reader.close()
                    self.otp_reader = None
                if on_authenticated is not None:
                    on_authenticated()
                self.log("[认证] 网页登录完成，已启用完整页面加载；窗口保持打开，请手动关闭")
                self._keep_web_login_open(context, browser)
            except Exception:
                self._check_cancelled()
                raise
            finally:
                try:
                    if self.otp_reader:
                        self.otp_reader.close()
                finally:
                    self._close_browser(context, browser)

    @staticmethod
    def _is_chatgpt_app_url(url):
        parsed = urlparse(str(url or ""))
        expected = urlparse(CHATGPT_BASE_URL)
        path = parsed.path.rstrip("/")
        return (
            (parsed.scheme, parsed.netloc) == (expected.scheme, expected.netloc)
            and not any(path == prefix or path.startswith(prefix + "/") for prefix in ("/auth", "/api", "/backend-api"))
        )

    def _open_web_login_page(self, page):
        if self._is_chatgpt_app_url(page.url):
            # The callback is already loading the full app. Keep that document,
            # including any pending scripts, styles and client-side requests.
            page.wait_for_load_state("domcontentloaded", timeout=60000)
        else:
            page.goto(CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=60000)

    def _log_web_login_resources(self, page):
        try:
            resources = page.evaluate("""() => performance.getEntriesByType('resource')
                .filter(entry => ['script', 'link', 'css'].includes(entry.initiatorType))
                .sort((left, right) => right.duration - left.duration).slice(0, 3)
                .map(entry => ({host: new URL(entry.name).hostname,
                    type: entry.initiatorType, seconds: entry.duration / 1000}))""")
            if isinstance(resources, list) and resources:
                detail = " · ".join(f"{item['host']}/{item['type']}={float(item['seconds']):.1f}s" for item in resources)
                self.log(f"[网页加载] 已完成资源耗时前三: {detail}")
        except Exception:
            pass

    def _keep_web_login_open(self, context, browser):
        # Pump Playwright's event loop so routing and browser events keep working.
        while browser.is_connected():
            pages = [page for page in context.pages if not page.is_closed()]
            if not pages:
                return
            try:
                pages[0].wait_for_timeout(250)
            except PlaywrightError:
                if not browser.is_connected() or not context.pages:
                    return

    def login_session_snapshot(self):
        """Log in an existing account, export its Session, then close Chromium.

        Unlike ``run()``, this helper does not retain a live browser context.
        It is used by the email-rebind flow only when the server explicitly
        requires recent authentication.  The returned snapshot intentionally
        skips trial/promotion checks.
        """
        if getattr(self, "use_protocol_login", False):
            return self._run_protocol_login(check_trial_eligibility=False, allow_cookie_refresh=False)
        with sync_playwright() as p:
            self._prepare_fingerprint_for_proxy(self.register_proxy, "邮箱换绑登录确认代理", check_stripe=False)
            browser, context = self._new_browser_context(p, self.register_proxy, None)
            try:
                context.clear_cookies()
            except Exception:
                pass
            page = context.new_page()
            self._log_browser_proxy_status(page, self.register_proxy, "邮箱换绑登录确认代理")
            try:
                self._login_existing_account(page, context)
                payload = self._extract_session_info(context, check_trial_eligibility=False)
                storage_state = context.storage_state()
                payload["storage_state_json"] = json.dumps(storage_state, ensure_ascii=False)
                return payload
            finally:
                if self.otp_reader:
                    try:
                        self.otp_reader.close()
                    except Exception:
                        pass
                self._close_browser(context, browser)

    def _preconnect_otp_reader(self):
        self._check_cancelled()
        if self.otp_reader:
            return
        self.log("提前连接邮箱 IMAP，准备接收 OpenAI 验证码")
        self.otp_reader = self._new_otp_reader()
        self.otp_reader.connect()
        self._check_cancelled()

    def _new_otp_reader(self):
        fallback = None
        if self.register_proxy:
            fallback = self.register_proxy.chain_url or self.register_proxy.local_proxy or self.register_proxy.dynamic_proxy
        return HotmailOtpReader(
            self.account,
            self.log,
            "",                       # proxy_url：主代理空串，统一走 fallback_proxy_url
            fallback_proxy_url=fallback,
            stop_event=getattr(self, "stop_event", None),
        )

    def run_team(self):
        self.fingerprint = generate_team_fingerprint()
        with sync_playwright() as p:
            self._prepare_fingerprint_for_proxy(self.register_proxy, "Team 认证浏览器代理", check_stripe=False)
            browser, context = self._new_browser_context(p, self.register_proxy, None)
            try:
                context.clear_cookies()
            except Exception:
                pass
            fp = self.fingerprint
            self.log(
                f"Team 浏览器指纹: Chrome/{fp.chrome_major} {fp.viewport_width}x{fp.viewport_height}"
                f" cpu={fp.hardware_concurrency} mem={fp.device_memory}"
            )
            page = context.new_page()
            self._log_browser_proxy_status(page, self.register_proxy, "Team 认证浏览器代理")
            try:
                record = self._register_team_sso(page)
                rt_record = self._authorize_rt_from_browser(context, page)
                self.log("Team RT 获取成功")
                payload = self._session_payload_from_record(record, rt_record)
                payload["session_json"] = json.dumps(record, ensure_ascii=False, indent=2)
                storage = context.storage_state()
                payload["storage_state_json"] = json.dumps(storage, ensure_ascii=False, indent=2)
                payload["openai_rt"] = str(rt_record.get("refresh_token") or rt_record.get("access_token") or "")
                return payload
            finally:
                self._close_browser(context, browser)


register_worker_facade(sys.modules[__name__])
