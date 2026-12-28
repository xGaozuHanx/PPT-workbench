"""浏览器登录 URL 构造、ChatGPT CSRF/Session 探针与已存会话状态判定。"""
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



class LoginSessionProbeMixin:

    def _create_openai_signin_url(self, context):
        csrf = ""
        did = ""
        try:
            csrf_url = _rw().CHATGPT_BASE_URL.rstrip("/") + "/api/auth/csrf"
            csrf_data = self._fetch_json_via_context(context, csrf_url, 15000)
            if isinstance(csrf_data, dict) and csrf_data.get("csrfToken"):
                csrf = str(csrf_data.get("csrfToken") or "").strip()
                for ck in context.cookies():
                    if ck.get("name") == "oai-did" and ck.get("value"):
                        did = str(ck.get("value") or "").strip()
                        break
                self.log("ChatGPT CSRF 快速通道获取成功")
        except Exception:
            csrf = ""
        if not csrf:
            csrf, did = self._get_chatgpt_csrf_and_device(context)
        if not csrf:
            raise RuntimeError("未找到 ChatGPT CSRF cookie，无法打开认证页")
        if not did:
            did = str(uuid.uuid4())
        params = {
            "prompt": "login",
            "ext-oai-did": did,
            "auth_session_logging_id": "0111",
            "ext-passkey-client-capabilities": "{}",
            "screen_hint": "signup",
            "locale": self.fingerprint.locale,
        }
        query = urlencode({k: v for k, v in params.items() if v})
        callback_url = _rw().CHATGPT_BASE_URL.rstrip("/") + "/"
        data = self._chatgpt_signin_payload(context, query, csrf, "打开认证页", callback_url)
        if not isinstance(data, dict) or not data.get("url"):
            raise RuntimeError(f"打开认证页缺少跳转 URL: {data}")
        self.account._signup_callback_url = str(data.get("url") or "")
        return str(data.get("url") or "")

    def _fetch_json_via_context(self, context, url, timeout_ms):
        """在持久上下文里 GET JSON（失败/非 JSON 一律返回 None，不抛异常）。

        登录快速通道用它直接调 /api/auth/csrf（playwright 的 APIRequest 会像浏览器一样
        把 Set-Cookie 写回上下文），省掉 chatgpt.com 落地页的完整加载。只用于
        chatgpt.com 域名，返回体必须严格是 JSON，其他情况全部回退旧流程。
        """
        self._check_cancelled()
        try:
            after = url.split("//", 1)[1] if "//" in url else url
            host = after.split("/", 1)[0].lower()
            if not any(h in host for h in ("chatgpt.com", "auth.openai.com")):
                return None
            resp = context.request.get(
                url,
                headers={
                    "Accept": "application/json",
                    "Accept-Language": self.fingerprint.accept_language,
                },
                timeout=int(timeout_ms),
            )
            body = resp.text_array() if hasattr(resp, "text_array") else None
            text = ""
            try:
                text = resp.text()
            except Exception:
                text = ""
            if not text.strip().startswith("{"):
                return None
            self._check_cancelled()
            return json.loads(text)
        except TaskCancelledError:
            raise
        except Exception:
            self._check_cancelled()
            return None

    def _create_login_url_fast(self, context):
        """登录快速通道：不加载 chatgpt.com 落地页，直接取 CSRF 并生成带 cookie 的登录 URL。

        与旧路径（_create_login_url，先 page.goto(chatgpt.com) 再从 cookie 读 CSRF）产物相同，
        只是用 /api/auth/csrf 接口写 cookie 替代落地页加载。任何一步失败都返回 ""，
        由调用方整体回退旧路径。
        """
        self._check_cancelled()
        started = time.time()
        csrf_url = _rw().CHATGPT_BASE_URL.rstrip("/") + "/api/auth/csrf"
        csrf_data = self._fetch_json_via_context(context, csrf_url, 20000)
        if not csrf_data or not isinstance(csrf_data, dict) or not csrf_data.get("csrfToken"):
            elapsed = time.time() - started
            safe_call(self.log, f"[认证·登录] 快速通道 CSRF 获取失败（{elapsed:.1f}s），回退常规流程", context="create_login_url_fast.self.log")
            return ""
        csrf = str(csrf_data.get("csrfToken") or "")
        elapsed = time.time() - started
        safe_call(self.log, f"[认证·登录] 快速通道 CSRF 已获取（{elapsed:.1f}s），正在生成登录 URL", context="create_login_url_fast.self.log")
        cookies = context.cookies(["https://chatgpt.com", "https://auth.openai.com"])
        csrf_cookie = ""
        did = ""
        for c in cookies:
            if c.get("name") == "oai-did":
                did = str(c.get("value") or "")
            elif c.get("name") == "__Host-next-auth.csrf-token":
                csrf_cookie = unquote(str(c.get("value") or "")).split("|")[0]
        # cookie 里的 csrf 与接口返回的不一致，说明上下文里有别的会话，回退常规流程
        if csrf_cookie and csrf_cookie != csrf:
            return ""
        if not did:
            did = str(uuid.uuid4())
        params = {
            "prompt": "login",
            "ext-oai-did": did,
            "auth_session_logging_id": "0111",
            "ext-passkey-client-capabilities": "{}",
            "screen_hint": "login",
            "login_hint": str(getattr(self.account, "email", "") or ""),
            "locale": self.fingerprint.locale,
        }
        query = urlencode(params)
        signin_url = _rw().CHATGPT_BASE_URL.rstrip("/") + "/api/auth/signin/openai?" + query
        last_err = ""
        form = {
            "callbackUrl": _rw().CHATGPT_BASE_URL.rstrip("/") + "/",
            "csrfToken": csrf,
            "json": "true",
        }
        headers = {
            "Accept": "application/json",
            "Accept-Language": self.fingerprint.accept_language,
        }
        signin_started = time.time()
        for attempt in range(1, 3):
            try:
                resp = context.request.post(signin_url, form=form, headers=headers, timeout=20000)
                if resp.ok:
                    try:
                        data = resp.json()
                    except Exception:
                        data = None
                    signin_url2 = str((data or {}).get("url") or "").strip()
                    if signin_url2:
                        elapsed = time.time() - signin_started
                        safe_call(self.log, f"[认证·登录] 快速通道签名接口成功（attempt={attempt}, {elapsed:.1f}s）", context="create_login_url_fast.self.log")
                        return signin_url2
                    last_err = f"返回缺少 url: {str(data)[:200]}"
                else:
                    last_err = f"HTTP {resp.status} {str(resp.text)[:200]}"
            except Exception as exc:
                last_err = str(exc)[:200]
            try:
                self.log(
                    f"[认证·登录] 快速通道签名接口第 {attempt} 次失败（{time.time() - signin_started:.1f}s）: {last_err}"
                )
            except Exception as exc:
                ignore_best_effort_error(exc, "create_login_url_fast.self.log")
            if attempt < 2:
                self._wait(0.8)
        safe_call(self.log, f"[认证] 登录快速通道未取到跳转 URL（回退常规流程）: {last_err}", context="create_login_url_fast.self.log")
        return ""

    def _create_login_url(self, context):
        self._check_cancelled()
        csrf, did = self._get_chatgpt_csrf_and_device(context)
        if not csrf:
            raise RuntimeError("未找到 ChatGPT CSRF cookie，无法打开登录页")
        if not did:
            did = str(uuid.uuid4())
        query = urlencode({
            "prompt": "login",
            "ext-oai-did": did,
            "auth_session_logging_id": "0111",
            "ext-passkey-client-capabilities": "{}",
            "screen_hint": "login",
            "login_hint": str(getattr(self.account, "email", "") or ""),
            "locale": self.fingerprint.locale,
        })
        payload = self._chatgpt_signin_payload(context, query, csrf, "打开登录页")
        signin_url = str(payload.get("url") or "")
        if not signin_url:
            raise RuntimeError(f"打开登录页缺少跳转 URL: {payload}")
        return signin_url

    def _chatgpt_signin_payload(self, context, query, csrf_value, label, callback_url):
        signin_url = _rw().CHATGPT_BASE_URL.rstrip("/") + "/api/auth/signin/openai?" + query
        form = {"callbackUrl": callback_url or (_rw().CHATGPT_BASE_URL.rstrip("/") + "/"), "csrfToken": csrf_value, "json": "true"}
        headers = {"Accept": "application/json", "Accept-Language": self.fingerprint.accept_language}
        last_err = None
        for attempt in range(1, 4):
            try:
                resp = context.request.post(signin_url, form=form, headers=headers, timeout=30000)
                if 200 <= resp.status < 500:
                    try:
                        return resp.json()
                    except Exception as exc:
                        ignore_best_effort_error(exc, "chatgpt_signin_payload.resp.json", getattr(self, "log", None))
                last_err = f"HTTP {resp.status}"
            except Exception as exc:
                last_err = exc
                safe_call(self.log, f"{label} APIRequest 第 {attempt} 次失败，重试: {exc}", context="chatgpt_signin_payload.self.log")
            self._wait(0.5 * attempt)
        safe_call(self.log, f"{label} APIRequest 失败，改用浏览器 fetch fallback: {last_err}", context="chatgpt_signin_payload.self.log")
        try:
            payload = self._chatgpt_signin_payload_via_page(context, signin_url, form, headers)
        except Exception as exc:
            raise RuntimeError(f"{label} 失败: 浏览器 fallback 未返回状态；APIRequest={last_err}") from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f"{label} 失败: 浏览器 fallback 未返回状态；APIRequest={last_err}")
        ok = payload.get("ok")
        text = str(payload.get("text") or "")[:300]
        status = payload.get("status")
        if not ok:
            raise RuntimeError(
                f"{label} 失败: 浏览器 fallback HTTP {status}; APIRequest={last_err}; body={text}"
            )
        data = payload.get("data")
        if not isinstance(data, dict):
            raise RuntimeError(f"{label} 失败: 浏览器 fallback 返回不是 JSON: {text[:300]}")
        safe_call(self.log, f"{label} 已通过浏览器 fetch fallback 完成", context="chatgpt_signin_payload.self.log")
        return data

    def _chatgpt_signin_payload_via_page(self, context, url, form, headers):
        page = context.new_page()
        try:
            try:
                page.goto(_rw().CHATGPT_BASE_URL.rstrip("/") + "/api/auth/csrf", wait_until="domcontentloaded", timeout=60000)
            except Exception as exc:
                ignore_best_effort_error(exc, "chatgpt_signin_payload_via_page.page.goto", getattr(self, "log", None))
            js = "async ({url, form, headers}) => {\n                        const body = new URLSearchParams(form).toString();\n                        const resp = await fetch(url, {\n                            method: 'POST',\n                            credentials: 'include',\n                            headers: {\n                                ...headers,\n                                'content-type': 'application/x-www-form-urlencoded',\n                            },\n                            body,\n                        });\n                        const text = await resp.text();\n                        let data = null;\n                        try { data = JSON.parse(text); } catch (_) {}\n                        return { ok: resp.ok, status: resp.status, text, data };\n                    }"
            last_err = None
            for attempt in range(1, 4):
                try:
                    return page.evaluate(js, {"url": url, "form": form, "headers": headers})
                except Exception as exc:
                    last_err = exc
                    safe_call(self.log, f"浏览器 fetch fallback 第 {attempt} 次失败，重试: {exc}", context="chatgpt_signin_payload_via_page.self.log")
                    self._wait(0.5 * attempt)
            raise RuntimeError(f"浏览器 fetch fallback 未能执行: {last_err}")
        finally:
            safe_call(getattr(page, "close", None), context="chatgpt_signin_payload_via_page.page.close", log_fn=getattr(self, "log", None))

    def _get_chatgpt_csrf_and_device(self, context):

        def read_cookies() -> tuple[str, str]:
            csrf_v = ""
            did = ""
            try:
                cookies = context.cookies(["https://chatgpt.com", "https://auth.openai.com"])
            except Exception:
                cookies = []
            for c in cookies:
                if c.get("name") == "__Host-next-auth.csrf-token":
                    csrf_v = str(c.get("value") or "").split("|")[0]
                elif c.get("name") == "oai-did":
                    did = str(c.get("value") or "")
            return csrf_v, did

        last_err = ""
        csrf_url = _rw().CHATGPT_BASE_URL.rstrip("/") + "/api/auth/csrf"
        for attempt in range(1, 4):
            try:
                resp = context.request.get(
                    csrf_url,
                    headers={
                        "Accept": "application/json",
                        "Accept-Language": self.fingerprint.accept_language,
                        "Referer": _rw().CHATGPT_BASE_URL.rstrip("/") + "/",
                    },
                    timeout=30000,
                )
                if 200 <= resp.status < 400:
                    try:
                        data = resp.json()
                    except Exception:
                        data = None
                    if isinstance(data, dict) and data.get("csrfToken"):
                        csrf_v, did = read_cookies()
                        safe_call(self.log, f"ChatGPT CSRF 接口获取成功 ({attempt}/3)", context="get_chatgpt_csrf_and_device.self.log")
                        return str(data.get("csrfToken") or ""), did
                    last_err = "接口返回缺少 csrfToken"
                else:
                    last_err = f"HTTP {resp.status}"
            except Exception as exc:
                last_err = str(exc)[:160]
            safe_call(self.log, f"获取 ChatGPT CSRF 接口失败 ({attempt}/3): {last_err}", context="get_chatgpt_csrf_and_device.self.log")
            self._wait(1.0)
        # Fallback: navigate a real page
        page = context.new_page()
        try:
            try:
                page.goto(_rw().CHATGPT_BASE_URL, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_selector("body", timeout=10000)
            except Exception as exc:
                last_err = f"ChatGPT CSRF 页面 fallback 失败: {exc}"
                raise RuntimeError(last_err) from exc
            csrf_v, did = read_cookies()
            if not csrf_v:
                raise RuntimeError("ChatGPT CSRF 页面 fallback 失败: 未获取到 csrf cookie")
            safe_call(self.log, "已通过页面导航 fallback 获取 ChatGPT CSRF", context="get_chatgpt_csrf_and_device.self.log")
            return csrf_v, did
        finally:
            safe_call(getattr(page, "close", None), context="get_chatgpt_csrf_and_device.page.close", log_fn=getattr(self, "log", None))

    # 页面内 fetch 不受 Playwright 默认超时约束：CDN 挂住时 evaluate 会跟着一起挂，
    # 所以两条探测都在 JS 侧自锁 AbortController 截止时间。
    _SESSION_PROBE_JS = (
        "async () => {\n"
        "                        const controller = new AbortController();\n"
        "                        const timer = setTimeout(() => controller.abort(), 15000);\n"
        "                        try {\n"
        "                            const resp = await fetch('/api/auth/session', { credentials: 'include', signal: controller.signal });\n"
        "                            if (!resp.ok) return null;\n"
        "                            return await resp.json();\n"
        "                        } catch (err) {\n"
        "                            return null;\n"
        "                        } finally {\n"
        "                            clearTimeout(timer);\n"
        "                        }\n"
        "                    }"
    )

    def _probe_chatgpt_session(self, page, *, max_age: float = 0.0):
        """在页面上下文里读取 /api/auth/session，返回 (是否已登录, payload)。

        max_age > 0 时在该时间窗内复用上一次探测结果：注册轮询循环每轮都会调用一次，
        每次都真实发请求会额外叠加一整趟代理往返（实测约 0.4s/次），是纯浪费。
        """
        now = time.monotonic()
        if max_age > 0:
            cached = self._cached_session_probe(max_age)
            if cached is not None:
                return cached
        try:
            data = page.evaluate(self._SESSION_PROBE_JS)
        except Exception:
            return False, {}
        if not isinstance(data, dict):
            return False, {}
        token = bool(str(data.get("accessToken") or "").strip())
        if token:
            self._session_probe_cache = (now, True, data)
        return token, data

    def _cached_session_probe(self, max_age: float):
        """命中缓存返回 (True, payload)；未命中返回 None（含"已知未登录"的情况）。"""
        cached = getattr(self, "_session_probe_cache", None)
        if not cached:
            return None
        try:
            stamp, ok, payload = cached
        except Exception:
            return None
        if not ok:
            return None
        if (time.monotonic() - float(stamp)) > float(max_age):
            return None
        return True, (payload if isinstance(payload, dict) else {})

    def _cached_session_payload(self, *, max_age: float):
        """取已探测到的 Session（含 accessToken），供后续入池/入 Session 复用。"""
        hit = self._cached_session_probe(max_age)
        if hit is None:
            return "", {}
        payload = hit[1]
        return str(payload.get("accessToken") or ""), payload

    def _page_on_chatgpt(self, page) -> bool:
        """当前页面是否在 ChatGPT 主域。

        `_has_chatgpt_session` 用的是相对路径 fetch('/api/auth/session')，
        所以页面还在 auth.openai.com 时探测的只是认证站自己的会话，永远拿不到 accessToken。
        注册流程 90% 的时间都停在 auth.openai.com，逐轮探测纯属白花一趟代理往返（~0.2~0.4s/次）。
        """
        try:
            host = str(urlparse(str(getattr(page, "url", "") or "")).hostname or "").lower()
        except Exception:
            return False
        if not host:
            return False
        try:
            target = str(urlparse(_rw().CHATGPT_BASE_URL).hostname or "").lower()
        except Exception:
            return False
        if not target:
            return False
        return host == target or host.endswith("." + target)

    def _should_probe_session(self, page) -> bool:
        """是否值得为这个页面发一次 /api/auth/session 探测。

        页面地址未知（about:blank、测试 mock 没有 url）时保守返回 True，避免漏判成功；
        只有确定页面还在认证站（auth.openai.com / auth0.openai.com）时才跳过。
        """
        url = str(getattr(page, "url", "") or "").strip()
        if not url:
            return True
        return self._page_on_chatgpt(page)

    def _has_chatgpt_session(self, page, *, max_age: float = 0.0):
        return self._probe_chatgpt_session(page, max_age=max_age)[0]

    def _session_payload_from_record(self, record):
        return {
            "user": {"email": record.get("email") or ""},
            "accessToken": record.get("access_token") or "",
            "expires": record.get("expired") or "",
        }

    def _account_has_saved_session(self):
        """账号数据中是否明确保存了 OpenAI Session/登录凭据（RT、导入 Session 或 GPT 密码）。"""
        if self.account is None:
            return False
        if getattr(self.account, "openai_rt", None):
            return True
        if getattr(self.account, "openai_password", None):
            return True
        if getattr(self.account, "imported_session", None):
            return True
        for key in ("access_token", "session_json", "storage_state_json", "openai_rt"):
            try:
                if getattr(self.account, key, None):
                    return True
            except Exception:
                continue
        return False

    def _account_needs_login(self):
        """判定是否已有 OpenAI 账号：运行时识别到 user_already_exists 优先；否则看本地凭据（RT/refresh_token/client_id）。"""
        if getattr(self, "_account_marked_existing", False):
            return True
        if self.account is None:
            return False
        try:
            if getattr(self.account, "openai_rt", None):
                return True
            if getattr(self.account, "refresh_token", None):
                return True
            if getattr(self.account, "client_id", None):
                return True
        except Exception as exc:
            ignore_best_effort_error(exc, "account_needs_login.getattr", getattr(self, "log", None))
        return False

    def _switch_to_login_url(self, page, context=None):
        """切到登录流程的认证页（screen_hint=login）。"""
        if self.low_traffic_api:
            wait_until = "commit"
        else:
            wait_until = "domcontentloaded"
        try:
            page.goto("about:blank" if False else (getattr(self.account, "_signup_callback_url", "") or ""),
                      wait_until=wait_until,
                      timeout=90000)
            return True
        except Exception:
            return False

    def _page_shows_user_exists(self, page):
        """页面文案显示该邮箱已有账号（user_already_exists）。

        日文匹配必须是"已有账号"的完整表述：注册页底部的
        "すでにアカウントをお持ちですか？"（已有账号？去登录）是正常文案，
        泛匹配"すでにアカウント"会把未注册的新邮箱误判成已有账号并切到登录流程。
        """
        try:
            body = page.locator("body").inner_text(timeout=1000) or ""
        except Exception:
            return False
        text = body.lower()
        if "user_already_exists" in text:
            return True
        if "already has an account" in text:
            return True
        jp_hints = ("すでにアカウントがあり", "すでにアカウントが存在", "既にアカウントがあり",
                    "既にアカウントが存在", "アカウントはすでに存在", "アカウントは既に存在")
        return any(h in body for h in jp_hints)

