"""浏览器账号安全设置（门面与入口编排：改密、浏览器 2FA/二维码识别、Cookie 登录打开窗口）。"""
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

from .security_browser_account import SecurityBrowserAccountMixin
from .security_browser_mfa import SecurityBrowserMfaMixin


class SecurityBrowserMixin(SecurityBrowserAccountMixin, SecurityBrowserMfaMixin):
    """组合账号设置与 2FA 浏览器子模块的统一安全操作 Mixin。"""

    def configure_account_security_from_saved_session(
        self,
        storage_state_json,
        new_password=None,
        current_password=None,
        enable_authenticator_mfa=False,
        on_credentials_updated=None,
        access_token="",
    ):
        """Use a saved ChatGPT Session (or pure-HTTP protocol login) to configure password / MFA.

        When only ``enable_authenticator_mfa=True`` is requested (no ``new_password``),
        this runs 100% over pure HTTP via ``protocol_login_core.enable_totp_mfa_via_protocol``
        without launching Playwright/Chromium.
        """
        if not new_password and not enable_authenticator_mfa:
            raise RuntimeError("没有选择密码或 MFA 设置项")

        # Pure-HTTP protocol fast path for MFA-only operations (zero Chromium / Playwright).
        if enable_authenticator_mfa and not new_password and getattr(self, "use_protocol_login", False):
            effective_token = str(access_token or getattr(self, "existing_access_token", "") or "").strip()
            mfa_result = self._enable_mfa_via_api(effective_token, storage_state_json)
            mfa_status = str(mfa_result.get("mfa_status") or mfa_result.get("status") or "skipped")
            result = {
                "password_status": "skipped",
                "mfa_status": mfa_status,
                "mfa_enabled": bool(mfa_result.get("mfa_enabled")),
                "mfa_method": str(mfa_result.get("mfa_method") or ""),
                "totp_secret": str(mfa_result.get("totp_secret") or ""),
                "recovery_codes": list(mfa_result.get("recovery_codes") or []),
                "access_token": str(mfa_result.get("access_token") or effective_token),
                "session_json": str(mfa_result.get("session_json") or ""),
                "storage_state_json": str(mfa_result.get("storage_state_json") or storage_state_json or ""),
            }
            if result["mfa_enabled"]:
                try:
                    self.account.openai_mfa_enabled = True
                    if result["mfa_method"] and result["mfa_method"] != "existing":
                        self.account.openai_mfa_method = result["mfa_method"]
                    if result["totp_secret"]:
                        self.account.openai_totp_secret = result["totp_secret"]
                except Exception as exc:
                    ignore_best_effort_error(exc, "configure_account_security_from_saved_session.set_openai_mfa_enabled", getattr(self, "log", None))
                if callable(on_credentials_updated):
                    safe_call(on_credentials_updated, "mfa", context="configure_account_security_from_saved_session.on_credentials_updated", log_fn=getattr(self, "log", None))
            return result

        try:
            state = json.loads(storage_state_json)
        except Exception as exc:
            raise RuntimeError("保存的 Session 浏览器状态不是有效 JSON") from exc
        if not isinstance(state, dict) or "cookies" not in state:
            raise RuntimeError("保存的 Session 浏览器状态缺少 cookies")
        with _rw().sync_playwright() as p:
            self._prepare_fingerprint_for_proxy(self.register_proxy, "GPT 安全设置浏览器代理", check_stripe=False)
            browser, context = self._new_browser_context(p, self.register_proxy, state)
            try:
                page = context.new_page()
                self._log_browser_proxy_status(page, self.register_proxy, "GPT 账号安全设置")
                try:
                    page.goto(_rw().CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=90000)
                except Exception as exc:
                    ignore_best_effort_error(exc, "configure_account_security_from_saved_session.page.goto", getattr(self, "log", None))
                if not self._has_chatgpt_session(page):
                    raise RuntimeError("保存的 Session 已失效，请重新获取 Session")
                result = {
                    "password_status": "skipped",
                    "mfa_status": "skipped",
                    "mfa_enabled": False,
                    "mfa_method": "",
                    "totp_secret": "",
                }
                if new_password:
                    safe_call(self.log, "已加载 GPT Session，开始设置账号密码（密码内容不写入日志）", context="configure_account_security_from_saved_session.self.log")
                    try:
                        pwd_status = self._set_openai_password(page, new_password, current_password=current_password)
                        result["password_status"] = str(pwd_status or "unavailable")
                        if pwd_status in ("updated", "already_configured"):
                            try:
                                self.account.openai_password = new_password
                                self.log("GPT 密码已确认更新并写入账号记录")
                            except Exception as exc:
                                ignore_best_effort_error(exc, "configure_account_security_from_saved_session.set_openai_password", getattr(self, "log", None))
                    except TaskCancelledError:
                        raise
                    except Exception as exc:
                        result["password_status"] = "unavailable"
                        safe_call(self.log, f"GPT 密码设置检查结果: {exc}", context="configure_account_security_from_saved_session.self.log")
                    if result["password_status"] not in ("updated", "already_configured"):
                        try:
                            self.log(f"GPT 密码阶段未完成（{result['password_status']}），已停止后续 MFA 设置")
                        except Exception as exc:
                            ignore_best_effort_error(exc, "configure_account_security_from_saved_session.self.log")
                        return result
                    if not self._has_chatgpt_session(page):
                        browser, context, page = self._relogin_security_context(
                            p, browser, context, "GPT 密码更新后旧 Session 已失效"
                        )
                if enable_authenticator_mfa:
                    safe_call(self.log, "开始检查并开通验证器 MFA", context="configure_account_security_from_saved_session.self.log")
                    if not self._has_chatgpt_session(page):
                        browser, context, page = self._relogin_security_context(
                            p, browser, context, "进入 MFA 设置前刷新登录状态"
                        )
                    try:
                        live = self._live_page_for_security(context, page)
                        mfa_result = self._enable_openai_authenticator_mfa(live, current_password=current_password)
                        result["mfa_status"] = str(mfa_result.get("mfa_status") or "skipped")
                        result["mfa_enabled"] = bool(mfa_result.get("mfa_enabled"))
                        result["mfa_method"] = str(mfa_result.get("mfa_method") or "")
                        result["totp_secret"] = str(mfa_result.get("totp_secret") or "")
                    except TaskCancelledError:
                        raise
                    except Exception as exc:
                        result["mfa_status"] = "unavailable"
                    if result["mfa_status"] == "enabled":
                        if not self._has_chatgpt_session(page):
                            browser, context, page = self._relogin_security_context(
                                p, browser, context, "MFA 开通后旧 Session 已失效"
                            )
                try:
                    result["storage_state_json"] = json.dumps(context.storage_state(), ensure_ascii=False, separators=(',', ':'))
                except Exception:
                    result["storage_state_json"] = storage_state_json
                if callable(on_credentials_updated):
                    safe_call(on_credentials_updated, result, context="configure_account_security_from_saved_session.on_credentials_updated", log_fn=getattr(self, "log", None))
                return result
            finally:
                self._close_browser(context, browser)

    def _relogin_security_context(self, p, browser, context, reason):
        self.log(f"{reason}，开始使用已保存的 GPT 登录凭据重新登录")
        self._close_browser(context, browser)
        new_browser = None
        new_context = None
        try:
            new_browser, new_context = self._new_browser_context(p, self.register_proxy)
            new_context.clear_cookies()
            page = new_context.new_page()
            self._log_browser_proxy_status(page, self.register_proxy, "GPT 安全设置重新登录浏览器代理")
            self._account_marked_existing = True
            self._register(page, new_context)
            page = self._live_page_for_security(new_context, page)
            if page is None:
                page = new_context.new_page()
                page.goto(_rw().CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=90000)
            if not self._has_chatgpt_session(page):
                raise RuntimeError("GPT 安全设置重新登录后未建立 ChatGPT Session")
            self.log("GPT 安全设置重新登录完成，已获得新的 Session")
            return new_browser, new_context, page
        except Exception:
            self._close_browser(new_context, new_browser)
            raise

    @staticmethod
    def _live_page_for_security(context, preferred_page):
        candidates = []
        try:
            candidates.extend(reversed(list(context.pages)))
        except Exception as exc:
            ignore_best_effort_error(exc, "live_page_for_security.candidates.extend")
        if preferred_page not in candidates:
            candidates.append(preferred_page)
        open_pages = []
        for candidate in candidates:
            if candidate is None:
                continue
            try:
                is_closed = getattr(candidate, "is_closed", None)
                if callable(is_closed) and is_closed():
                    continue
            except Exception:
                continue
            open_pages.append(candidate)
        for candidate in open_pages:
            try:
                if str(getattr(candidate, "url", "") or "").startswith(_rw().CHATGPT_BASE_URL):
                    return candidate
            except Exception:
                continue
        if open_pages:
            return open_pages[0]
        return None


    def open_account_from_saved_session(
        self,
        storage_state_json,
        *,
        stop_event=None,
        on_context_opened=None,
        continue_on_proxy_health_error=False,
    ):
        """Load a saved browser Session, verify it, and keep a visible account window open."""
        try:
            state = json.loads(storage_state_json)
        except Exception as exc:
            raise RuntimeError("保存的 Cookie Session 不是有效 JSON") from exc
        if not isinstance(state, dict) or "cookies" not in state:
            raise RuntimeError("保存的 Cookie Session 缺少 cookies")
        safe_call(self.log, "Cookie 登录", context="open_account_from_saved_session.self.log")
        # User-facing interactive window: never attach bandwidth/request-blocking route hooks
        self.headless = False
        self.bandwidth_saver = False
        self.block_chatgpt_frontend = False
        self.low_traffic_api = False
        self._interactive_web_login = True
        with _rw().sync_playwright() as p:
            try:
                self._prepare_fingerprint_for_proxy(self.register_proxy, "Cookie 登录浏览器代理", check_stripe=False)
            except ProxyExitCheckError as exc:
                if not continue_on_proxy_health_error:
                    raise
                safe_call(self.log, f"[代理] Cookie 登录 requests 预检未通过，继续启动浏览器实测: {exc}", context="open_account_from_saved_session.self.log")
            browser, context = self._new_browser_context(p, self.register_proxy, state)
            # _new_browser_context historically returns (browser, context) but some
            # recovery paths have them swapped. Normalize based on which object has
            # `new_page`.
            try:
                if callable(on_context_opened):
                    safe_call(on_context_opened, context, context="open_account_from_saved_session.on_context_opened", log_fn=getattr(self, "log", None))
                page = context.new_page()
                self._log_browser_proxy_status(page, self.register_proxy, "Cookie 登录浏览器代理")
                try:
                    page.goto(_rw().CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=90000)
                except Exception as exc:
                    ignore_best_effort_error(exc, "open_account_from_saved_session.page.goto", getattr(self, "log", None))
                if not self._has_chatgpt_session(page):
                    raise RuntimeError("保存的 Cookie Session 已失效，请重新获取 Session")
                safe_call(getattr(page, "bring_to_front", None), context="open_account_from_saved_session.page.bring_to_front", log_fn=getattr(self, "log", None))
                safe_call(self.log, "[认证] Cookie Session 登录成功；窗口保持打开，关闭窗口后自动保存最新 Cookie", context="open_account_from_saved_session.self.log")

                def _stopped():
                    if stop_event is None:
                        return False
                    try:
                        return bool(stop_event.is_set())
                    except Exception:
                        return False

                saved_origins = state.get("origins") if isinstance(state.get("origins"), list) else []

                def _snapshot_state(fallback_json):
                    # Use context.cookies() (pure CDP Storage.getCookies) rather than context.storage_state().
                    # Playwright's storage_state() opens and closes a visible blank tab for every saved
                    # origin without an open page, making headed Chrome windows flash every 5 seconds.
                    cookies_fn = getattr(context, "cookies", None)
                    if callable(cookies_fn):
                        try:
                            latest_cookies = cookies_fn()
                            if isinstance(latest_cookies, list):
                                payload = {"cookies": latest_cookies, "origins": saved_origins}
                                return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                        except Exception:
                            return fallback_json
                    return fallback_json

                refreshed_json = _snapshot_state(storage_state_json)
                last_snapshot_at = time.monotonic()

                # Pump Playwright's event loop instead of time.sleep so browser events and
                # user-opened tabs never stall, and exit cleanly when the user closes the window.
                while not _stopped():
                    is_conn = getattr(browser, "is_connected", None)
                    if callable(is_conn):
                        try:
                            if not is_conn():
                                break
                        except Exception:
                            break
                    raw_pages = getattr(context, "pages", None)
                    open_pages = [
                        pg for pg in (raw_pages or [])
                        if not (callable(getattr(pg, "is_closed", None)) and pg.is_closed())
                    ]
                    if raw_pages is not None and not open_pages:
                        break
                    if time.monotonic() - last_snapshot_at >= 5.0:
                        refreshed_json = _snapshot_state(refreshed_json)
                        last_snapshot_at = time.monotonic()
                    target_page = open_pages[0] if open_pages else page
                    wait_fn = getattr(target_page, "wait_for_timeout", None)
                    if callable(wait_fn):
                        try:
                            wait_fn(250)
                        except PlaywrightError:
                            if callable(is_conn):
                                try:
                                    if not is_conn():
                                        break
                                except Exception:
                                    break
                            time.sleep(0.25)
                    else:
                        time.sleep(0.25)

                refreshed_json = _snapshot_state(refreshed_json)
                return {"storage_state_json": refreshed_json, "refreshed": True}
            finally:
                self._close_browser(context, browser)


__all__ = [
    "SecurityBrowserAccountMixin",
    "SecurityBrowserMfaMixin",
    "SecurityBrowserMixin",
]
