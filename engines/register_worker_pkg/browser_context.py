"""浏览器上下文、指纹注入、代理体检 SingleFlight、流量统计与基础输入辅助。"""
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


class BrowserContextMixin:

    def _check_cancelled(self):
        check_task_cancelled(getattr(self, "stop_event", None))

    def _wait(self, seconds):
        wait_for_task(getattr(self, "stop_event", None), seconds)

    _PROMO_CONTEXT_MARKERS = ("promo", "coupon", "campaign")

    def _wait_for_promo_context(self, page, context, timeout: float = 6.0) -> bool:
        """轮询活动落地页是否已把活动上下文写进 cookie/localStorage。

        命中立即返回（React 应用一般 1~3s 内写入），最多等 timeout 秒。
        取代旧版的固定 networkidle 等待（实测永远超时，是注册链路里最贵的单点等待）。
        """
        self._check_cancelled()
        deadline = time.monotonic() + max(0.0, float(timeout))
        markers = self._PROMO_CONTEXT_MARKERS
        while time.monotonic() < deadline:
            names = []
            if context is not None:
                try:
                    names = [str(c.get("name") or "").lower() for c in context.cookies()]
                except Exception:
                    names = []
            if any(marker in name for name in names for marker in markers):
                return True
            storage_keys = []
            if page is not None:
                try:
                    probe = page.evaluate(
                        "() => ({ cookies: document.cookie || '', storage: Object.keys(window.localStorage || {}) })"
                    )
                except Exception:
                    probe = None
                if isinstance(probe, dict):
                    storage_keys = [str(probe.get("cookies") or "").lower()]
                    storage_keys.extend(str(k).lower() for k in (probe.get("storage") or []))
            if any(marker in key for key in storage_keys for marker in markers):
                return True
            self._wait(0.3)
        return False

    def _ensure_flow_alive(self, page):
        """长循环每一轮调用：手动停止或浏览器/页面已关闭时立即终止，避免空转。"""
        self._check_cancelled()
        # page.is_closed() 在测试 mock 上可能不存在：缺失时视为"还开着"，不报错。
        is_closed_callable = callable(getattr(page, "is_closed", None))
        if is_closed_callable:
            try:
                if page.is_closed():
                    raise RuntimeError("浏览器/页面已被关闭，流程终止")
            except RuntimeError:
                raise
            except Exception:
                raise RuntimeError("浏览器/页面已被关闭，流程终止")

    def _install_bandwidth_blocker(self, context):
        """低流量模式：拦截页面里的图片/字体/媒体与第三方统计域名，降低有头注册流量。

        - 始终拦截 media 与统计/遥测/字体域名（无功能影响）
        - bandwidth_saver 开启时额外拦截 image / font
        - 若 Cloudflare 弹出"需要看图"的挑战，取消勾选低流量模式即可
        """
        if getattr(self, "_interactive_web_login", False):
            return
        safe_call(getattr(context, "route", None), "**/*", self._maybe_block_bandwidth_request, context="install_bandwidth_blocker.context.route", log_fn=getattr(self, "log", None))

    def _maybe_block_bandwidth_request(self, route):
        if getattr(self, "_interactive_web_login", False):
            return route.continue_()
        try:
            req = route.request
            rtype = str(getattr(req, "resource_type", "") or "")
            url = str(getattr(req, "url", "") or "")
        except Exception:
            safe_call(getattr(route, "continue_", None), context="maybe_block_bandwidth_request.route.continue_", log_fn=getattr(self, "log", None))
            return
        def _abort_route():
            self._blocked_requests_count = int(getattr(self, "_blocked_requests_count", 0) or 0) + 1
            return route.abort()

        def _fulfill_telemetry_noop():
            self._blocked_requests_count = int(getattr(self, "_blocked_requests_count", 0) or 0) + 1
            counts = getattr(self, "_locally_fulfilled_counts", None)
            if isinstance(counts, dict):
                counts[url] = counts.get(url, 0) + 1
            fin_counts = getattr(self, "_locally_fulfilled_finished_counts", None)
            if isinstance(fin_counts, dict):
                fin_counts[url] = fin_counts.get(url, 0) + 1
            req_headers = getattr(req, "headers", None)
            req_origin = ""
            if isinstance(req_headers, dict):
                req_origin = str(req_headers.get("origin") or req_headers.get("Origin") or "").strip()
            resp_headers = {
                "content-type": "application/json",
                "access-control-allow-origin": req_origin or "*",
            }
            if req_origin:
                resp_headers["access-control-allow-credentials"] = "true"
            return route.fulfill(
                status=200,
                headers=resp_headers,
                body=b'{"success":true,"has_updates":false}',
            )

        try:
            if rtype == "media":
                return _abort_route()
            if getattr(self, "bandwidth_saver", False) and rtype in ("image", "font"):
                return _abort_route()
            # auth.openai.com 的 API 流量是认证生命线，一律放行
            if "auth.openai.com" in url and rtype in ("fetch", "xhr"):
                return route.continue_()
            # 低流量 API 模式：拦掉 auth React 应用 + sentinel sdk.js + Turnstile 部件
            if getattr(self, "low_traffic_api", False):
                if "auth-cdn.oaistatic.com" in url and not getattr(self, "allow_auth_cdn", False):
                    if rtype in ("script", "stylesheet", "other", "image", "font", "media"):
                        return _abort_route()
                if "sentinel.openai.com" in url and "/backend-api/" not in url:
                    return _abort_route()
                if "challenges.cloudflare.com" in url and not getattr(self, "allow_turnstile", False):
                    return _abort_route()
            # chatgpt 前端是流量大头，会话已改 requests 直取，注册流程里拦截其脚本/样式/资源
            if getattr(self, "block_chatgpt_frontend", True):
                host = ""
                if "//" in url:
                    host = url.split("//", 1)[1].split("/", 1)[0].lower()
                if host in CHATGPT_FRONTEND_BLOCK_HOSTS and "cdn-cgi" not in url:
                    if rtype in ("script", "stylesheet", "other", "image", "font", "media"):
                        return _abort_route()
                    # 会话检测与账号探针要走页面内 fetch，放行；Statsig 埋点本地返 200 避免前端反复重试卡顿
                    if rtype in ("fetch", "xhr") and not any(
                        allowed in url for allowed in REGISTRATION_PAGE_ALLOWED_API_PATHS
                    ):
                        if callable(getattr(route, "fulfill", None)) and (
                            host == "ab.chatgpt.com" or "/ces/v1/" in url
                        ):
                            return _fulfill_telemetry_noop()
                        return _abort_route()
            if any(h in url for h in BANDWIDTH_BLOCKED_HOSTS):
                return _abort_route()
            if (
                getattr(self, "enable_auth_cdn_cache", True)
                and callable(getattr(route, "fulfill", None))
                and str(getattr(req, "method", "GET") or "GET").upper() == "GET"
                and _is_cacheable_auth_cdn_asset(url, rtype)
            ):
                cache = getattr(self, "_auth_cdn_cache", AUTH_CDN_STATIC_CACHE)
                cached = cache.get(url) if cache is not None else None
                if cached is not None:
                    ct, acao, body = cached
                    counts = getattr(self, "_locally_fulfilled_counts", None)
                    if isinstance(counts, dict):
                        counts[url] = counts.get(url, 0) + 1
                    fin_counts = getattr(self, "_locally_fulfilled_finished_counts", None)
                    if isinstance(fin_counts, dict):
                        fin_counts[url] = fin_counts.get(url, 0) + 1
                    self._auth_cdn_cache_hits = int(getattr(self, "_auth_cdn_cache_hits", 0) or 0) + 1
                    self._auth_cdn_cache_saved_bytes = int(getattr(self, "_auth_cdn_cache_saved_bytes", 0) or 0) + len(body)
                    return route.fulfill(
                        status=200,
                        headers={
                            "content-type": ct,
                            "access-control-allow-origin": acao or "*",
                            "cache-control": "public, max-age=31536000, immutable",
                        },
                        body=body,
                    )
            return route.continue_()
        except Exception:
            safe_call(getattr(route, "continue_", None), context="maybe_block_bandwidth_request.route.continue_", log_fn=getattr(self, "log", None))

    _PROXY_HEALTH_CACHE: dict[tuple[str, bool], tuple[float, object]] = {}
    _PROXY_HEALTH_INFLIGHT: dict[tuple[str, bool], threading.Event] = {}
    _PROXY_HEALTH_CACHE_LOCK = threading.Lock()

    def _prepare_fingerprint_for_proxy(self, proxy, label, *, check_stripe: bool = True):
        proxy_target = proxy.chain_url or proxy.local_proxy or proxy.dynamic_proxy
        cache_key = (str(proxy.dynamic_proxy or proxy.local_proxy or proxy_target or ""), bool(check_stripe))
        use_cache = not check_stripe and getattr(self, "cache_register_proxy_health", False)
        cache_ttl = 600.0 if not str(proxy.dynamic_proxy or "").strip() else 180.0
        health = None
        cached_hit = False
        owner_event = None
        if use_cache:
            while True:
                wait_event = None
                with self._PROXY_HEALTH_CACHE_LOCK:
                    cached = self._PROXY_HEALTH_CACHE.get(cache_key)
                    if cached and (time.monotonic() - cached[0]) < cache_ttl and cached[1].success:
                        health = cached[1]
                        cached_hit = True
                        break
                    wait_event = self._PROXY_HEALTH_INFLIGHT.get(cache_key)
                    if wait_event is None:
                        owner_event = threading.Event()
                        self._PROXY_HEALTH_INFLIGHT[cache_key] = owner_event
                        break
                # 并发同代理只检 1 次（SingleFlight），其余并发线程等待复用，避免并发打爆 ipwho.is
                stop_ev = getattr(self, "stop_event", None)
                while not wait_event.wait(timeout=0.2):
                    if stop_ev is not None and stop_ev.is_set():
                        raise TaskCancelledError("任务已手动停止")
        try:
            if health is None:
                try:
                    health = run_cancellable(
                        lambda: _rw().detect_proxy_health(
                            proxy_target,
                            check_stripe=check_stripe,
                        ),
                        getattr(self, "stop_event", None),
                    )
                except TaskCancelledError:
                    raise
                except Exception as exc:
                    msg = f"代理健康检查失败: {exc}"
                    if not proxy.chain_url and not proxy.local_proxy and not proxy.dynamic_proxy:
                        msg += "；当前为直连检测，程序不会读取系统代理环境变量。如本机直连 ChatGPT 超时，请在“本地代理”填写 http://127.0.0.1:端口，或启用注册动态代理池/导入可用代理。"
                    raise ProxyExitCheckError(msg) from exc
                if not health.success:
                    msg = f"代理检测失败: {health.summary}"
                    if not proxy.chain_url and not proxy.local_proxy and not proxy.dynamic_proxy:
                        msg += "；当前为直连检测，程序不会读取系统代理环境变量。如本机直连 ChatGPT 超时，请在“本地代理”填写 http://127.0.0.1:端口，或启用注册动态代理池/导入可用代理。"
                    raise ProxyExitCheckError(msg)
                if use_cache:
                    with self._PROXY_HEALTH_CACHE_LOCK:
                        self._PROXY_HEALTH_CACHE[cache_key] = (time.monotonic(), health)
        finally:
            if owner_event is not None:
                with self._PROXY_HEALTH_CACHE_LOCK:
                    if self._PROXY_HEALTH_INFLIGHT.get(cache_key) is owner_event:
                        self._PROXY_HEALTH_INFLIGHT.pop(cache_key, None)
                owner_event.set()
        self.current_proxy_health = health
        self.fingerprint = generate_fingerprint_for_exit(health)
        cache_tag = "（命中缓存）" if cached_hit else ""
        self.log(
            f"[代理] {label}出口检查通过{cache_tag}: {health.ip} {health.location or health.country} "
            f"{health.timezone or 'UTC'} ChatGPT={health.chatgpt_status} Stripe={health.stripe_status}"
        )

    def _release_browser_cancellation(self, context, browser):
        remaining = []
        for cancellation in getattr(self, "_browser_cancellations", []):
            if cancellation.context is context or cancellation.browser is browser:
                cancellation.disarm()
            else:
                remaining.append(cancellation)
        self._browser_cancellations = remaining

    def _close_browser(self, context, browser):
        self._release_browser_cancellation(context, browser)
        if context is not None:
            safe_call(getattr(context, "close", None), context="close_browser.context.close", log_fn=getattr(self, "log", None))
        if browser is not None:
            safe_call(getattr(browser, "close", None), context="close_browser.browser.close", log_fn=getattr(self, "log", None))

    def _cleanup_profile_dir(self, profile_dir):
        for attempt in range(8):
            try:
                shutil.rmtree(profile_dir, ignore_errors=False)
                return
            except FileNotFoundError:
                return
            except PermissionError:
                time.sleep(0.5)
            except OSError as exc:
                if attempt >= 7:
                    safe_call(self.log, f"临时浏览器目录清理失败，已忽略: {exc}", context="cleanup_profile_dir.self.log")
                    return
                time.sleep(0.25)

    def _install_fingerprint(self, context):
        fp = self.fingerprint
        is_interactive = bool(getattr(self, "_interactive_web_login", False))
        languages = ["zh-CN", "zh", "en-US", "en"] if is_interactive else fp.languages
        accept_language = "zh-CN,zh;q=0.9,en;q=0.8" if is_interactive else fp.accept_language
        payload = json.dumps({
            'platform': fp.platform,
            'vendor': fp.vendor,
            'languages': languages,
            'hardwareConcurrency': fp.hardware_concurrency,
            'deviceMemory': fp.device_memory,
            'maxTouchPoints': fp.max_touch_points,
            'screenWidth': fp.screen_width,
            'screenHeight': fp.screen_height,
            'outerWidth': fp.outer_width,
            'outerHeight': fp.outer_height,
            'deviceScaleFactor': fp.device_scale_factor,
            'chromeMajor': fp.chrome_major,
            'chromeFull': fp.chrome_full,
        }, ensure_ascii=False)
        if not is_interactive:
            # 仅附带 CORS-safelisted 的 Accept-Language；禁止通过 set_extra_http_headers
            # 注入 sec-ch-ua-full-version-list / sec-ch-ua-platform-version 等高熵头，
            # 否则会强行附加到第三方跨域 XHR（hCaptcha / Stripe）导致 CORS preflight 失败。
            context.set_extra_http_headers({
                'Accept-Language': accept_language,
            })
        if is_interactive:
            # 人工交互窗口（Cookie 登录 / 网页登录）：保留原生屏幕、DPI 与 WebGL，
            # 避免覆写 devicePixelRatio / outerWidth 导致 hCaptcha 跨域 iframe 点击错位或被风控锁死。
            js_template = """(() => {
                const fp = __FP_PAYLOAD__;
                const defineGetter = (obj, prop, value) => {
                    try { Object.defineProperty(obj, prop, { get: () => value, configurable: true }); } catch (_) {}
                };
                defineGetter(Navigator.prototype, 'webdriver', undefined);
                defineGetter(Navigator.prototype, 'language', fp.languages[0]);
                defineGetter(Navigator.prototype, 'languages', fp.languages);
                defineGetter(Navigator.prototype, 'hardwareConcurrency', fp.hardwareConcurrency);
                defineGetter(Navigator.prototype, 'deviceMemory', fp.deviceMemory);
            })();"""
            script = js_template.replace('__FP_PAYLOAD__', payload)
            context.add_init_script(script)
            return
        js_template = """(() => {
                const fp = __FP_PAYLOAD__;
                const defineGetter = (obj, prop, value) => {
                    try { Object.defineProperty(obj, prop, { get: () => value, configurable: true }); } catch (_) {}
                };
                defineGetter(Navigator.prototype, 'webdriver', undefined);
                defineGetter(Navigator.prototype, 'platform', fp.platform);
                defineGetter(Navigator.prototype, 'vendor', fp.vendor);
                defineGetter(Navigator.prototype, 'language', fp.languages[0]);
                defineGetter(Navigator.prototype, 'languages', fp.languages);
                defineGetter(Navigator.prototype, 'hardwareConcurrency', fp.hardwareConcurrency);
                defineGetter(Navigator.prototype, 'deviceMemory', fp.deviceMemory);
                defineGetter(Navigator.prototype, 'maxTouchPoints', fp.maxTouchPoints);
                defineGetter(Screen.prototype, 'width', fp.screenWidth);
                defineGetter(Screen.prototype, 'height', fp.screenHeight);
                defineGetter(Screen.prototype, 'availWidth', fp.screenWidth);
                defineGetter(Screen.prototype, 'availHeight', fp.screenHeight - 40);
                defineGetter(window, 'outerWidth', fp.outerWidth);
                defineGetter(window, 'outerHeight', fp.outerHeight);
                defineGetter(window, 'devicePixelRatio', fp.deviceScaleFactor);
                if (!navigator.userAgentData) {
                    defineGetter(Navigator.prototype, 'userAgentData', {
                        mobile: false,
                        platform: 'Windows',
                        brands: [
                            { brand: 'Google Chrome', version: fp.chromeMajor },
                            { brand: 'Chromium', version: fp.chromeMajor },
                            { brand: 'Not.A/Brand', version: '24' },
                        ],
                        getHighEntropyValues: async hints => {
                            const values = {
                                architecture: 'x86', bitness: '64', mobile: false, model: '',
                                platform: 'Windows', platformVersion: '15.0.0', uaFullVersion: fp.chromeFull,
                                fullVersionList: [
                                    { brand: 'Google Chrome', version: fp.chromeFull },
                                    { brand: 'Chromium', version: fp.chromeFull },
                                    { brand: 'Not.A/Brand', version: '24.0.0.0' },
                                ],
                                wow64: false,
                            };
                            return Object.fromEntries(hints.filter(h => h in values).map(h => [h, values[h]]));
                        },
                    });
                }
                try {
                    const originalQuery = navigator.permissions && navigator.permissions.query;
                    if (originalQuery) {
                        navigator.permissions.query = params => params && params.name === 'notifications'
                            ? Promise.resolve({ state: Notification.permission })
                            : originalQuery.call(navigator.permissions, params);
                    }
                } catch (_) {}
                try {
                    const getParameter = WebGLRenderingContext.prototype.getParameter;
                    WebGLRenderingContext.prototype.getParameter = function(parameter) {
                        if (parameter === 37445) return 'Intel Inc.';
                        if (parameter === 37446) return 'Intel Iris OpenGL Engine';
                        return getParameter.call(this, parameter);
                    };
                } catch (_) {}
            })();"""
        script = js_template.replace('__FP_PAYLOAD__', payload)
        context.add_init_script(script)

    def _log_browser_proxy_status(self, page, proxy, label):
        health = self.current_proxy_health
        if health and health.success:
            self.log(f"[代理] {label}: {health.summary}")
        else:
            self.log(f"[代理] {label}: 未记录出口信息")

    @staticmethod
    def _sanitize_storage_state_for_playwright(storage_state):
        """清洗 storage_state 中的 Cookie，避免 Chromium CDP Storage.setCookies 报 Invalid cookie fields。"""
        if not isinstance(storage_state, dict):
            return storage_state
        raw_cookies = storage_state.get("cookies")
        if not isinstance(raw_cookies, list):
            return storage_state
        import math

        clean_cookies = []
        seen = set()
        auth_host_tokens = (
            "unified_session_manifest",
            "usc_",
            "oai-initial-email",
            "oai-client-auth",
            "login_session",
        )
        for c in raw_cookies:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "").strip()
            value = str(c.get("value") or "")
            domain = str(c.get("domain") or "").strip()
            if not name or not domain:
                continue
            if any(ord(ch) < 33 or ord(ch) > 126 or ch in '()<>@,;:\\"/[]?={}' for ch in name):
                continue
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
                continue
            if any(ch in domain for ch in " \t\r\n/") or "://" in domain:
                continue

            path = str(c.get("path") or "/").strip() or "/"
            if not path.startswith("/"):
                path = "/" + path.lstrip("/")

            secure = bool(c.get("secure", False))
            http_only = bool(c.get("httpOnly", False))
            raw_ss = str(c.get("sameSite") or "Lax").strip().capitalize()
            same_site = raw_ss if raw_ss in ("Strict", "Lax", "None") else "Lax"

            if name.startswith("__Host-"):
                domain = domain.lstrip(".")
                path = "/"
                secure = True
                if domain.lower() == "chatgpt.com" and any(tok in name.lower() for tok in auth_host_tokens):
                    domain = "auth.openai.com"
            elif name.startswith("__Secure-"):
                secure = True

            if same_site == "None":
                secure = True

            raw_exp = c.get("expires", -1)
            expires = -1
            if isinstance(raw_exp, (int, float)) and not isinstance(raw_exp, bool):
                if not (math.isnan(raw_exp) or math.isinf(raw_exp)) and raw_exp > 0 and raw_exp < 1e12:
                    expires = float(raw_exp)

            dedupe_key = (domain.lower(), path, name)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            clean_cookies.append(
                {
                    "name": name,
                    "value": value,
                    "domain": domain,
                    "path": path,
                    "expires": expires,
                    "httpOnly": http_only,
                    "secure": secure,
                    "sameSite": same_site,
                }
            )

        origins = storage_state.get("origins")
        return {
            "cookies": clean_cookies,
            "origins": origins if isinstance(origins, list) else [],
        }

    def _new_browser_context(self, p, proxy, storage_state=None):
        self._check_cancelled()
        headless = bool(self.headless)
        is_interactive = bool(getattr(self, "_interactive_web_login", False))
        effective_locale = "zh-CN" if is_interactive else self.fingerprint.locale
        args = [
            "--disable-blink-features=AutomationControlled",
            f"--lang={effective_locale}",
            f"--window-size={self.fingerprint.outer_width},{self.fingerprint.outer_height}",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-domain-reliability",
            "--no-pings",
            "--metrics-recording-only",
        ]
        launch_kwargs = {"headless": headless, "args": args, "proxy": None}
        if proxy and proxy.chain_url:
            launch_kwargs["proxy"] = {"server": proxy.chain_url}
        try:
            browser = p.chromium.launch(**launch_kwargs)
        except Exception as launch_exc:
            exc_low = str(launch_exc or "").lower()
            if "executable doesn't exist" not in exc_low and "doesn't exist" not in exc_low:
                raise
            browser = None
            last_err: Exception = launch_exc
            for channel in ("chrome", "msedge"):
                try:
                    browser = p.chromium.launch(**launch_kwargs, channel=channel)
                    self.log(f"[浏览器] 未安装内置 Chromium，已自动切换使用本机 {channel}（headless={headless}）")
                    break
                except Exception as ch_exc:
                    last_err = ch_exc
            if browser is None:
                raise last_err from launch_exc
        fp = self.fingerprint
        if is_interactive and not headless:
            # 人工交互窗口使用原生视口与系统 DPI，避免固定 viewport / device_scale_factor
            # 在 Windows 缩放或窗口拉伸后导致嵌套跨域 iframe（如 hCaptcha）点击偏移或选中变蓝。
            context_kwargs = {
                "locale": effective_locale,
                "timezone_id": fp.timezone,
                "no_viewport": True,
            }
        else:
            context_kwargs = {
                "user_agent": fp.user_agent,
                "locale": effective_locale,
                "timezone_id": fp.timezone,
                "viewport": {"width": fp.viewport_width, "height": fp.viewport_height},
                "screen": {"width": fp.screen_width, "height": fp.screen_height},
                "device_scale_factor": fp.device_scale_factor,
                "is_mobile": False,
                "has_touch": False,
            }
        if storage_state:
            context_kwargs["storage_state"] = self._sanitize_storage_state_for_playwright(storage_state)
        context = None
        cancellation = None
        try:
            context = browser.new_context(**context_kwargs)
            stop_event = getattr(self, "stop_event", None)
            if stop_event is not None and hasattr(browser, "_impl_obj"):
                cancellation = BrowserCancellation(context, browser, stop_event)
                if not hasattr(self, "_browser_cancellations"):
                    self._browser_cancellations = []
                self._browser_cancellations.append(cancellation)
                context.on("close", lambda *_args: cancellation.disarm())
                browser.on("disconnected", lambda *_args: cancellation.disarm())
            self._install_fingerprint(context)
            self._install_bandwidth_blocker(context)
            self._install_traffic_counter(context)
            self._install_icloud_auth_capture(context)
            return browser, context
        except BaseException:
            if cancellation is not None:
                safe_call(getattr(cancellation, "disarm", None), context="new_browser_context.cancellation.disarm", log_fn=getattr(self, "log", None))
            if context is not None:
                safe_call(getattr(context, "close", None), context="new_browser_context.context.close", log_fn=getattr(self, "log", None))
            safe_call(getattr(browser, "close", None), context="new_browser_context.browser.close", log_fn=getattr(self, "log", None))
            raise

    def _install_icloud_auth_capture(self, context):
        """Record sanitized auth request metadata for diagnosing iCloud registration transitions."""
        email_addr = ""
        try:
            email_addr = str(getattr(getattr(self, "account", None), "email", "") or "")
        except Exception:
            email_addr = ""
        log_fn = self.log
        capture = install_icloud_auth_capture(
            context,
            email_addr=email_addr,
            artifact_root=APP_DIR,
            chatgpt_base_url=_rw().CHATGPT_BASE_URL,
            chatgpt_paths=REGISTRATION_CAPTURE_CHATGPT_PATHS,
            log=log_fn,
        )
        try:
            self._registration_network_evidence = capture
            append_record = getattr(capture, "append_record", None)
            if callable(append_record):
                self._icloud_auth_capture_append = append_record
            path = getattr(capture, "path", None)
            if path:
                self._icloud_auth_capture_path = path
        except Exception as exc:
            ignore_best_effort_error(exc, "install_icloud_auth_capture.set__registration_network_evidence", getattr(self, "log", None))

    def _record_registration_stage(self, stage, **metadata):
        """Persist a value-redacted registration state transition for UI and capture diagnostics."""
        stage_name = str(stage or "").strip()
        if not stage_name:
            return
        self._registration_stage = stage_name
        allowed_keys = frozenset({
            "callback_observed", "attempt", "status", "source",
            "sentinel_prepare_observed", "sentinel_finalize_observed", "probe_path", "channel",
        })
        safe_metadata = {
            key: value
            for key, value in (metadata or {}).items()
            if key in allowed_keys and isinstance(value, (str, int, float, bool, type(None)))
        }
        append_record = getattr(self, "_icloud_auth_capture_append", None)
        if callable(append_record):
            append_record({"event": "registration_stage", "stage": stage_name, **safe_metadata})
        self.log(f"[注册阶段] {stage_name}")

    def _install_traffic_counter(self, context):
        """统计浏览器实际走代理的压缩后下载/上传字节数，并顺带回填 auth-cdn 静态资源缓存。"""
        if not isinstance(getattr(self, "_traffic_bytes", None), dict):
            self._traffic_bytes = {"down": 0, "up": 0}
        if not isinstance(getattr(self, "_traffic_detail", None), dict):
            self._traffic_detail = {"down": {}, "up": {}}
        if not isinstance(getattr(self, "_locally_fulfilled_counts", None), dict):
            self._locally_fulfilled_counts = {}
        if not isinstance(getattr(self, "_locally_fulfilled_finished_counts", None), dict):
            self._locally_fulfilled_finished_counts = {}
        if not isinstance(getattr(self, "_blocked_requests_count", None), int):
            self._blocked_requests_count = 0
        self._use_requestfinished_sizes = True
        try:
            context.on("response", self._count_download_bytes)
            # 仅在 requestfinished 时通过 Chromium CDP sizes() 统计真实网络字节：
            # 1) 被 route.abort() 拦截的请求不会触发 requestfinished，彻底消除假上传
            # 2) responseBodySize 为 Brotli/Gzip 压缩后的真实线缆字节（浏览器自身缓存命中为 0）
            context.on("requestfinished", self._count_finished_request)
        except Exception as exc:
            ignore_best_effort_error(exc, "install_traffic_counter.context.on", getattr(self, "log", None))

    def _count_finished_request(self, request) -> None:
        try:
            url = str(getattr(request, "url", "") or "")
            if not url.startswith(("http://", "https://")):
                return
            parsed = urlparse(url)
            host = str(parsed.hostname or "").casefold()
            if not host or host in {"127.0.0.1", "localhost", "::1"}:
                return
            # 本机 auth-cdn 缓存 fulfill 的请求不经过代理，不计入上传与下载流量
            fin_counts = getattr(self, "_locally_fulfilled_finished_counts", None)
            if isinstance(fin_counts, dict) and fin_counts.get(url, 0) > 0:
                fin_counts[url] -= 1
                if fin_counts[url] <= 0:
                    fin_counts.pop(url, None)
                return
            rtype = str(getattr(request, "resource_type", "") or "other")
            sizes_fn = getattr(request, "sizes", None)
            if callable(sizes_fn):
                sizes = sizes_fn()
                if isinstance(sizes, dict):
                    up_bytes = max(0, int(sizes.get("requestHeadersSize") or 0)) + max(
                        0, int(sizes.get("requestBodySize") or 0)
                    )
                    down_bytes = max(0, int(sizes.get("responseHeadersSize") or 0)) + max(
                        0, int(sizes.get("responseBodySize") or 0)
                    )
                    if up_bytes > 0:
                        self._record_traffic_bytes("up", up_bytes, rtype, host)
                    if down_bytes > 0:
                        self._record_traffic_bytes("down", down_bytes, rtype, host)
                    return
            # Fallback for non-Playwright mocks lacking request.sizes()
            self._count_upload_bytes(request)
        except Exception as exc:
            ignore_best_effort_error(exc, "count_finished_request.str", getattr(self, "log", None))

    def _record_traffic_bytes(self, direction: str, byte_count: int, resource_type: str, host: str) -> None:
        if byte_count <= 0:
            return
        if not isinstance(getattr(self, "_traffic_bytes", None), dict):
            self._traffic_bytes = {"down": 0, "up": 0}
        if not isinstance(getattr(self, "_traffic_detail", None), dict):
            self._traffic_detail = {"down": {}, "up": {}}
        self._traffic_bytes[direction] = int(self._traffic_bytes.get(direction, 0)) + int(byte_count)
        bucket = self._traffic_detail.setdefault(direction, {})
        if resource_type:
            tk = f"type:{resource_type}"
            bucket[tk] = int(bucket.get(tk, 0)) + int(byte_count)
        if host:
            hk = f"host:{host}"
            bucket[hk] = int(bucket.get(hk, 0)) + int(byte_count)

    def _count_upload_bytes(self, request) -> None:
        try:
            url = str(getattr(request, "url", "") or "")
            if not url.startswith(("http://", "https://")):
                return
            parsed = urlparse(url)
            host = str(parsed.hostname or "").casefold()
            if not host or host in {"127.0.0.1", "localhost", "::1"}:
                return
            rtype = str(getattr(request, "resource_type", "") or "other")
            size = len(url.encode("utf-8", "ignore"))
            headers = getattr(request, "headers", None)
            if isinstance(headers, dict):
                size += sum(len(str(k)) + len(str(v)) + 4 for k, v in headers.items())
            else:
                size += 256
            buf = getattr(request, "post_data_buffer", None)
            if isinstance(buf, (bytes, bytearray)):
                size += len(buf)
            else:
                post_data = getattr(request, "post_data", None)
                if isinstance(post_data, str) and post_data:
                    size += len(post_data.encode("utf-8", "ignore"))
            self._record_traffic_bytes("up", size, rtype, host)
        except Exception as exc:
            ignore_best_effort_error(exc, "count_upload_bytes.str", getattr(self, "log", None))

    def _count_download_bytes(self, response) -> None:
        try:
            url = str(getattr(response, "url", "") or "")
            if not url.startswith(("http://", "https://")):
                return
            parsed = urlparse(url)
            host = str(parsed.hostname or "").casefold()
            if not host or host in {"127.0.0.1", "localhost", "::1"}:
                return
            # 本机缓存命中的响应不计入代理下载流量
            counts = getattr(self, "_locally_fulfilled_counts", None)
            if isinstance(counts, dict) and counts.get(url, 0) > 0:
                counts[url] -= 1
                if counts[url] <= 0:
                    counts.pop(url, None)
                return
            req = getattr(response, "request", None)
            rtype = str(getattr(req, "resource_type", "") or "other")
            method = str(getattr(req, "method", "GET") or "GET").upper()
            status = int(getattr(response, "status", 0) or 0)
            headers = getattr(response, "headers", None) or {}
            header_map = {str(k).lower(): str(v) for k, v in headers.items()} if isinstance(headers, dict) else {}

            wire_bytes = 0
            cl_raw = header_map.get("content-length", "").strip()
            if cl_raw.isdigit():
                wire_bytes = int(cl_raw)
            body_bytes = None
            # 首次经代理下载的 auth-cdn 静态 JS/CSS 顺带写入本机共享缓存
            if (
                status == 200
                and method == "GET"
                and getattr(self, "enable_auth_cdn_cache", True)
                and _is_cacheable_auth_cdn_asset(url, rtype)
            ):
                cache = getattr(self, "_auth_cdn_cache", AUTH_CDN_STATIC_CACHE)
                if cache is not None and not cache.has(url):
                    try:
                        body_bytes = response.body()
                    except Exception:
                        body_bytes = None
                    if isinstance(body_bytes, (bytes, bytearray)) and body_bytes:
                        cache.put(
                            url,
                            header_map.get("content-type", ""),
                            header_map.get("access-control-allow-origin", "*"),
                            bytes(body_bytes),
                        )
            # 真实 Playwright 上下文中由 requestfinished -> request.sizes() 统计压缩后真实线缆字节
            if getattr(self, "_use_requestfinished_sizes", False) and callable(getattr(req, "sizes", None)):
                return
            if wire_bytes <= 0:
                if body_bytes is None and status == 200 and rtype in {"document", "script", "stylesheet", "xhr", "fetch"}:
                    try:
                        body_bytes = response.body()
                    except Exception:
                        body_bytes = None
                if isinstance(body_bytes, (bytes, bytearray)):
                    wire_bytes = len(body_bytes)
            wire_bytes += sum(len(k) + len(v) + 4 for k, v in header_map.items())
            self._record_traffic_bytes("down", wire_bytes, rtype, host)
        except Exception as exc:
            ignore_best_effort_error(exc, "count_download_bytes.str", getattr(self, "log", None))

    def _log_traffic_summary(self):
        try:
            down = int(self._traffic_bytes.get("down", 0))
            up = int(self._traffic_bytes.get("up", 0))
            total = down + up
            self.log(
                f"[流量] 本次注册/提链 下载 {down/1024:.1f} KB · 上传 {up/1024:.1f} KB · 合计 {total/1024:.1f} KB（约 {total/1024/1024:.3f} MB，真实压缩代理流量）"
            )
            cache_hits = int(getattr(self, "_auth_cdn_cache_hits", 0) or 0)
            cache_saved = int(getattr(self, "_auth_cdn_cache_saved_bytes", 0) or 0)
            blocked_count = int(getattr(self, "_blocked_requests_count", 0) or 0)
            if cache_hits > 0 or blocked_count > 0:
                parts_info = []
                if cache_hits > 0:
                    parts_info.append(
                        f"auth-cdn 本地缓存命中 {cache_hits} 次（节省明文约 {cache_saved/1024:.1f} KB / {cache_saved/1024/1024:.2f} MB）"
                    )
                if blocked_count > 0:
                    parts_info.append(f"本地拦截无关请求 {blocked_count} 次")
                self.log(f"[流量] {' · '.join(parts_info)}")
            type_items = []
            host_items = []
            for direction in ("down", "up"):
                detail = self._traffic_detail.get(direction) or {}
                for k, v in detail.items():
                    if not isinstance(v, (int, float)):
                        continue
                    if str(k).startswith("type:"):
                        type_items.append((f"{direction}/{str(k).removeprefix('type:')}", v))
                    elif str(k).startswith("host:"):
                        host_items.append((f"{direction}/{str(k).removeprefix('host:')}", v))
            if type_items:
                type_items.sort(key=lambda item: item[1], reverse=True)
                top = type_items[:6]
                text = " · ".join(f"{name}={int(bytes_)/1024:.0f}KB" for name, bytes_ in top)
                self.log(f"[流量] 按类型: {text}")
            if host_items:
                host_items.sort(key=lambda item: item[1], reverse=True)
                top = host_items[:6]
                text = " · ".join(f"{name}={int(bytes_)/1024:.0f}KB" for name, bytes_ in top)
                self.log(f"[流量] 按域名: {text}")
        except Exception as exc:
            ignore_best_effort_error(exc, "log_traffic_summary.int", getattr(self, "log", None))

    def _visible_inputs(self, page, selectors):
        results = []
        for sel in selectors:
            try:
                loc = page.locator(sel)
                try:
                    count = loc.count()
                except Exception:
                    count = 0
                count = min(count, 12)
                for i in range(count):
                    try:
                        item = loc.nth(i)
                        if item.is_visible():
                            results.append(item)
                    except Exception:
                        continue
            except Exception:
                continue
        return results

    def _click_continue(self, page):
        selectors = [
            "button:has-text(\"Finish creating account\")",
            "button:has-text(\"Finalizar la creación de la cuenta\")",
            "button:has-text(\"Finalizar la creacion de la cuenta\")",
            "button[data-dd-action-name=\"Continue\"][type=\"submit\"]",
            "button:has-text(\"Continue\")",
            "button:has-text(\"アカウントの作成を完了する\")",
            "button:has-text(\"作成を完了\")",
            "button:has-text(\"続行\")",
            "button:has-text(\"進む\")",
            "button:has-text(\"次へ\")",
            "button:has-text(\"继续\")",
            "button:has-text(\"完成帐户创建\")",
            "button:has-text(\"完成账户创建\")",
            "button:has-text(\"Next\")",
            "button:has-text(\"下一步\")",
            "button:has-text(\"Create\")",
            "button:has-text(\"完成\")",
            "button[type=\"submit\"]",
            "[role=\"button\"]:has-text(\"Finish creating account\")",
            "[role=\"button\"]:has-text(\"Finalizar la creación de la cuenta\")",
            "[role=\"button\"]:has-text(\"Finalizar la creacion de la cuenta\")",
            "[role=\"button\"]:has-text(\"Continue\")",
            "[role=\"button\"]:has-text(\"アカウントの作成を完了する\")",
            "[role=\"button\"]:has-text(\"作成を完了\")",
            "[role=\"button\"]:has-text(\"続行\")",
            "[role=\"button\"]:has-text(\"進む\")",
            "[role=\"button\"]:has-text(\"次へ\")",
        ]
        for sel in selectors:
            try:
                btn = page.locator(sel).first
                if btn.is_visible(timeout=700):
                    btn.click(timeout=5000)
                    safe_call(getattr(page, "wait_for_load_state", None), "domcontentloaded", timeout=1500, context="click_continue.page.wait_for_load_state", log_fn=getattr(self, "log", None))
                    return True
            except Exception:
                continue
        return bool(self._click_submit_button_by_dom(page))

    def _click_submit_button_by_dom(self, page):
        js = """() => {
                const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                };
                const buttons = Array.from(document.querySelectorAll('button, [role="button"]')).filter(visible);
                const button = buttons.find(el =>
                    (el.textContent || '').includes('Finish creating account')
                    || (el.textContent || '').includes('アカウントの作成を完了する')
                    || (el.textContent || '').includes('作成を完了')
                    || (el.textContent || '').includes('Continue')
                    || (el.textContent || '').includes('继续')
                    || (el.textContent || '').includes('完成帐户创建')
                    || (el.textContent || '').includes('完成账户创建')
                    || (el.textContent || '').includes('続行')
                    || (el.getAttribute('data-dd-action-name') || '') === 'Continue'
                    || (el.type || '').toLowerCase() === 'submit'
                );
                if (!button || button.getAttribute('aria-disabled') === 'true' || button.disabled) return false;
                button.scrollIntoView({ block: 'center', inline: 'center' });
                button.focus();
                const form = button.closest('form');
                if (form && typeof form.requestSubmit === 'function') {
                    form.requestSubmit(button);
                    return true;
                }
                button.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, pointerType: 'mouse', isPrimary: true }));
                button.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0 }));
                button.dispatchEvent(new PointerEvent('pointerup', { bubbles: true, pointerType: 'mouse', isPrimary: true }));
                button.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0 }));
                button.click();
                return true;
            }"""
        try:
            return bool(page.evaluate(js))
        except Exception:
            return False

    def _click_button_by_text(self, page, texts):
        js = """({texts}) => {
                const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                };
                const candidates = Array.from(document.querySelectorAll('button, [role="button"]'))
                    .filter(visible)
                    .filter(el => texts.some(text => (el.textContent || '').includes(text)));
                const el = candidates[0];
                if (!el) return null;
                el.scrollIntoView({ block: 'center', inline: 'center' });
                const r = el.getBoundingClientRect();
                return { x: r.left + r.width / 2, y: r.top + r.height / 2, text: el.textContent || '' };
            }"""
        try:
            result = page.evaluate(js, {"texts": list(texts)})
        except Exception:
            return False
        if not result:
            return False
        try:
            page.mouse.click(float(result.get("x")), float(result.get("y")))
            try:
                self.log(f"已点击按钮: {str(result.get('text') or '').strip()[:40]}")
            except Exception as exc:
                ignore_best_effort_error(exc, "click_button_by_text.self.log")
            return True
        except Exception:
            return False

    def _generate_password(self):
        """生成符合OpenAI密码强度要求的密码

        OpenAI密码要求：
        - 至少12个字符
        - 包含大小写字母、数字和特殊字符
        - 避免常见的弱密码模式
        """
        import string
        lowercase = 'abcdefghijkmnopqrstuvwxyz'
        uppercase = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
        digits = '23456789'
        specials = '!@#$%^&*'
        chars = []
        chars.append(random.choice(lowercase))
        chars.append(random.choice(uppercase))
        chars.append(random.choice(digits))
        chars.append(random.choice(specials))
        alphabet = lowercase + uppercase + digits + specials
        for _ in range(12):
            chars.append(random.choice(alphabet))
        random.shuffle(chars)
        password = ''.join(chars)
        self.log("[密码] 已生成符合OpenAI强度要求的16位密码（包含大小写字母、数字和特殊字符）")
        return password

    def _force_fill_locator(self, locator, value):
        safe_call(getattr(locator, "click", None), timeout=3000, context="force_fill_locator.locator.click", log_fn=getattr(self, "log", None))
        try:
            locator.fill(str(value), timeout=5000)
            return True
        except Exception as exc:
            ignore_best_effort_error(exc, "force_fill_locator.locator.fill", getattr(self, "log", None))
        js = """(el, value) => {
                const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                const desc = Object.getOwnPropertyDescriptor(proto, 'value');
                if (desc && desc.set) desc.set.call(el, value); else el.value = value;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
            }"""
        try:
            locator.evaluate(js, str(value), timeout=3000)
            return True
        except Exception:
            return False

    def _fill_visible_input_by_keyboard(self, page, index, value):
        started = time.time()
        token = f"rmkb-{time.time_ns()}"
        js_tag = """({index, token}) => {
                const controls = Array.from(document.querySelectorAll('input, textarea, [contenteditable="true"]')).filter(el => {
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                });
                const el = controls[index];
                if (!el) return null;
                el.setAttribute('data-rm-kb-fill', token);
                el.scrollIntoView({ block: 'center', inline: 'center' });
                const r = el.getBoundingClientRect();
                return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
            }"""
        try:
            point = page.evaluate(js_tag, {"index": int(index), "token": token})
        except Exception:
            point = None
        if not point:
            raise RuntimeError(f"未找到第 {index} 个可见输入框")
        selector = f'[data-rm-kb-fill="{token}"]'
        expected = str(value)
        digits_only = re.sub(r'\D', '', expected) if expected else ''
        try:
            page.mouse.click(float(point.get('x')), float(point.get('y')))
        except Exception as exc:
            ignore_best_effort_error(exc, "fill_visible_input_by_keyboard.click", getattr(self, "log", None))
        js_focus = """({selector}) => {
                const el = document.querySelector(selector);
                if (!el) return false;
                el.focus();
                return document.activeElement === el || el.contains(document.activeElement);
            }"""
        try:
            ok = page.evaluate(js_focus, {"selector": selector})
        except Exception:
            ok = False
        if not ok:
            raise RuntimeError("输入框已被页面重渲染移除或无法聚焦")
        try:
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
        except Exception as exc:
            ignore_best_effort_error(exc, "fill_visible_input_by_keyboard.press", getattr(self, "log", None))
        js_clear = """({selector}) => {
                const el = document.querySelector(selector);
                if (!el) return false;
                el.focus();
                if ('value' in el) {
                    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                    const desc = Object.getOwnPropertyDescriptor(proto, 'value');
                    if (desc && desc.set) desc.set.call(el, '');
                    else el.value = '';
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                }
                return true;
            }"""
        safe_call(getattr(page, "evaluate", None), js_clear, {"selector": selector}, context="fill_visible_input_by_keyboard.page.evaluate", log_fn=getattr(self, "log", None))
        try:
            if digits_only and digits_only == expected:
                page.keyboard.type(digits_only, delay=12)
            else:
                page.keyboard.type(expected, delay=12)
        except Exception as exc:
            ignore_best_effort_error(exc, "fill_visible_input_by_keyboard.type", getattr(self, "log", None))
        js_finalize = """({selector}) => {
                const el = document.querySelector(selector);
                if (!el) return false;
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                return true;
            }"""
        safe_call(getattr(page, "evaluate", None), js_finalize, {"selector": selector}, context="fill_visible_input_by_keyboard.page.evaluate", log_fn=getattr(self, "log", None))
        time.sleep(0.1)
        try:
            actual = self._visible_input_value_by_selector(page, selector)
        except Exception:
            actual = ''
        if not self._keyboard_fill_matches(expected, actual):
            # Retry once with a brief retype
            try:
                page.keyboard.press("Control+A")
                page.keyboard.press("Delete")
                page.keyboard.type(expected, delay=15)
                time.sleep(0.35)
                actual = self._visible_input_value_by_selector(page, selector)
            except Exception:
                actual = ''
        try:
            js_cleanup = """({selector}) => {
                const el = document.querySelector(selector);
                if (el) el.removeAttribute('data-rm-kb-fill');
            }"""
            page.evaluate(js_cleanup, {"selector": selector})
        except Exception as exc:
            ignore_best_effort_error(exc, "fill_visible_input_by_keyboard.read_js_cleanup", getattr(self, "log", None))
        if not self._keyboard_fill_matches(expected, actual):
            act_low = str(actual or "").lower()
            if "invalid_state" in act_low or "error_code:" in act_low or "auth login details" in act_low:
                raise RuntimeError(f"OpenAI 认证会话已失效（页面提示：{actual}），请重新发起注册")
            raise RuntimeError(
                f"输入框第 {index} 项填写后值不符: 实际值={actual} 期望值={expected}"
            )
        return actual

    @staticmethod
    def _keyboard_fill_matches(expected, actual):
        exp = str(expected or '')
        act = str(actual or '')
        if exp == act:
            return True
        exp_digits = re.sub(r'\D', '', exp)
        act_digits = re.sub(r'\D', '', act)
        if exp_digits and act_digits and exp_digits == act_digits:
            return True
        if bool(re.fullmatch(r'[\d\s/.:\-]*', act)) and exp_digits == act_digits:
            return True
        return False

    def _visible_input_value_by_selector(self, page, selector):
        js = """({selector}) => {
                    const el = document.querySelector(selector);
                    return el ? (el.isContentEditable ? (el.textContent || '') : (el.value || '')) : '';
                }"""
        try:
            return str(page.evaluate(js, {"selector": selector}) or '')
        except Exception:
            return ''

    def _fill_first_visible(self, page, selectors, value):
        targets = self._visible_inputs(page, selectors)
        if not targets:
            return False
        return bool(self._force_fill_locator(targets[0], value))
