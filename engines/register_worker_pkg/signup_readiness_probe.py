"""新号注册就绪探针、密码/MFA/手机 API 通道与 Cloudflare 挑战处理。"""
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



class SignupReadinessProbeMixin:

    def _registration_callback_source(self, page):
        evidence = getattr(self, "_registration_network_evidence", None)
        if evidence is not None:
            try:
                recorded = getattr(evidence, "callback_observed", None)
                if recorded:
                    return "network_callback"
            except Exception as exc:
                ignore_best_effort_error(exc, "registration_callback_source.getattr", getattr(self, "log", None))
        url = ""
        try:
            url = str(page.url or "")
        except Exception as exc:
            ignore_best_effort_error(exc, "registration_callback_source.str", getattr(self, "log", None))
        if "callback" in url:
            return "browser_callback_url"
        if url and "auth" not in url:
            return "chatgpt_landing"
        return ""

    _PROBE_FETCH_JS = (
        "async (spec) => {\n"
        "                        const headers = { accept: 'application/json' };\n"
        "                        if (spec.authorization) headers.authorization = spec.authorization;\n"
        "                        const controller = new AbortController();\n"
        "                        const budget = Number(spec.timeoutMs) > 0 ? Number(spec.timeoutMs) : 20000;\n"
        "                        const timer = setTimeout(() => controller.abort(), budget);\n"
        "                        try {\n"
        "                            const resp = await fetch(spec.url, {\n"
        "                                method: 'GET',\n"
        "                                credentials: 'include',\n"
        "                                headers,\n"
        "                                signal: controller.signal,\n"
        "                            });\n"
        "                            let payload = null;\n"
        "                            try { payload = await resp.json(); } catch (err) { payload = null; }\n"
        "                            return { status: resp.status, payload, reason: 'ok' };\n"
        "                        } catch (err) {\n"
        "                            const name = String((err && err.name) || '');\n"
        "                            const message = String((err && err.message) || '');\n"
        "                            const aborted = /abort/i.test(name) || /abort/i.test(message);\n"
        "                            return { status: 0, payload: null, reason: aborted ? 'timeout' : 'error' };\n"
        "                        } finally {\n"
        "                            clearTimeout(timer);\n"
        "                        }\n"
        "                    }"
    )
    PROBE_PAGE_TIMEOUT_MS = 20000

    def _page_origin_matches_chatgpt(self, page) -> bool:
        """页面是否与 ChatGPT 接口同源。

        探针必须同源（relative/同域 fetch）才能自然带上会话 cookie；
        跨域 fetch 会被 CORS 拦住，credentials='include' 也拿不到响应。
        """
        try:
            netloc = str(urlparse(str(getattr(page, "url", "") or "")).netloc or "").lower()
        except Exception:
            return False
        if not netloc:
            return False
        try:
            target = str(urlparse(_rw().CHATGPT_BASE_URL).netloc or "").lower()
        except Exception:
            return False
        return bool(target) and netloc == target

    def _chatgpt_page(self, context):
        """从上下文里挑一个位于 ChatGPT 主域的页面（注册回调落地后就是它）。"""
        try:
            pages = list(context.pages)
        except Exception:
            return None
        for candidate in pages:
            if self._page_origin_matches_chatgpt(candidate):
                return candidate
        return None

    def _resolve_chatgpt_page(self, context, page=None):
        candidate = self._chatgpt_page(context)
        if candidate is not None:
            return candidate
        if page is not None and self._page_origin_matches_chatgpt(page):
            return page
        return None

    def _probe_get_via_page(self, page, url, authorization):
        """在真实 ChatGPT 页面里发一次探针请求。

        返回 PageChannelProbe，或在「通道压根用不了」时返回 None（调用方据此回退 requests）。
        为什么必须走页面：`/backend-api/accounts/*` 用 python-requests 请求时是非浏览器
        TLS 指纹，在 ChatGPT 前置 CDN 上会被拖到几十秒（同一条代理链上页面内 fetch
        只要 ~0.4s）。账号探针是入池闸门，被拖慢就直接拉长每个账号的注册耗时。
        """
        if page is None:
            return None
        try:
            result = page.evaluate(
                self._PROBE_FETCH_JS,
                {
                    "url": url,
                    "authorization": authorization,
                    "timeoutMs": int(self.PROBE_PAGE_TIMEOUT_MS),
                },
            )
        except Exception:
            return None
        if not isinstance(result, dict):
            return None
        try:
            status = int(result.get("status") or 0)
        except Exception:
            return None
        payload = result.get("payload")
        if status <= 0:
            # 只有 fetch 压根没发出去才值得换 requests；自己 abort 的超时不算通道故障。
            if str(result.get("reason") or "") != "timeout":
                return None
            return PageChannelProbe(0, None, "timeout")
        return PageChannelProbe(status, payload if isinstance(payload, (dict, list)) else None, "ok")

    @staticmethod
    def _probe_get_via_requests(session, url, headers):
        """requests 兜底通道：返回 (status, payload, error)。"""
        try:
            response = session.get(url, headers=headers, timeout=20)
        except Exception as exc:
            return 0, None, f"探针网络异常={str(exc)[:180]}"
        try:
            status = int(response.status_code)
        except Exception:
            return 0, None, "探针响应状态异常"
        try:
            payload = response.json()
        except Exception:
            payload = None
        return status, (payload if isinstance(payload, (dict, list)) else None), ""

    def _probe_registration_account(self, context, access_token, page=None):
        """Require one authoritative account response before a newly registered account can enter the pool."""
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
                cookies[str(cookie.get("name") or "")] = str(cookie.get("value") or "")
        except Exception:
            cookies = {}
        chain_url = str(getattr(self.register_proxy, "chain_url", "") or "")
        session = _requests.Session()
        if chain_url:
            session.proxies.update({"http": chain_url, "https": chain_url})
        if cookies:
            session.cookies.update(cookies)
        headers = openai_browser_headers({
            "accept": "application/json",
            "authorization": f"Bearer {access_token}",
            "origin": _rw().CHATGPT_BASE_URL,
            "referer": _rw().CHATGPT_BASE_URL.rstrip("/") + "/",
        })
        authorization = str(headers.get("authorization") or "")
        channel_hits: dict[str, int] = {}
        summaries = []
        last_error = ""
        capture_append = getattr(self, "_icloud_auth_capture_append", None)
        try:
            for attempt in range(1, 4):
                # 每轮重新挑一次页面：回调后的页面可能才刚被创建/导航到主域。
                probe_page = self._resolve_chatgpt_page(context, page)
                for endpoint_path in REGISTRATION_ACCOUNT_PROBE_PATHS:
                    capture_path = endpoint_path.split("?", 1)[0]
                    endpoint_url = f"{_rw().CHATGPT_BASE_URL}{endpoint_path}"
                    payload = None
                    channel = "page"
                    # 浏览器通道优先：真实 Chrome 的 TLS 指纹 + 真实会话 cookie。
                    # 返回 None 表示通道不可用，才回退 requests。
                    via_page = self._probe_get_via_page(probe_page, endpoint_url, authorization)
                    if via_page is None or via_page.reason == "error":
                        channel = "requests"
                        status, payload, request_error = self._probe_get_via_requests(
                            session, endpoint_url, headers
                        )
                        if request_error:
                            last_error = request_error
                    elif via_page.reason == "ok" and via_page.status in (401, 403):
                        # 页面通道被鉴权类拒绝时，再用 requests 交叉核对一次：
                        # 两路都拿不到权威响应才算真的未就绪，避免把「请求头/TLS 指纹差异」误判成入池失败。
                        channel = "page+requests"
                        cross_status, cross_payload, _cross_error = self._probe_get_via_requests(
                            session, endpoint_url, headers
                        )
                        if cross_status == 200:
                            status, payload = cross_status, cross_payload
                        else:
                            # 保留页面通道的真实状态，便于定位两路差异
                            status, payload = via_page.status, None
                    else:
                        status, payload = via_page.status, via_page.payload
                        if via_page.reason == "timeout":
                            last_error = "页面通道探针超时（网络本身慢，不叠加 requests 退避）"
                    channel_hits[channel] = channel_hits.get(channel, 0) + 1
                    authoritative = bool(status == 200 and isinstance(payload, (dict, list)))
                    summary = {
                        "attempt": attempt,
                        "path": capture_path,
                        "status": status,
                        "authoritative": authoritative,
                        "channel": channel,
                    }
                    summaries.append(summary)
                    if callable(capture_append):
                        host = urlparse(_rw().CHATGPT_BASE_URL).hostname or "chatgpt.com"
                        capture_append({
                            "event": "registration_probe_response",
                            "method": "GET",
                            "host": host,
                            "path": capture_path,
                            "status": status,
                            "authoritative": authoritative,
                            "channel": channel,
                        })
                    if authoritative:
                        evidence = getattr(self, "_registration_network_evidence", None)
                        if not isinstance(evidence, dict):
                            evidence = {}
                            self._registration_network_evidence = evidence
                        paths = evidence.setdefault("account_probe_paths", [])
                        if capture_path not in paths:
                            paths.append(capture_path)
                        try:
                            self.log(
                                f"[认证] 账号探针通过（通道={channel} 路径={capture_path} "
                                f"尝试={attempt} 通道统计={self._format_channel_hits(channel_hits)}）"
                            )
                        except Exception as exc:
                            ignore_best_effort_error(exc, "probe_registration_account.self.log")
                        return {
                            "ready": True,
                            "authoritative_path": capture_path,
                            "status": status,
                            "attempt": attempt,
                            "channel": channel,
                            "responses": summaries,
                        }
                    if status == 0:
                        continue
                    if status == 401:
                        last_error = "身份令牌已失效"
                        continue
                    if status in (403, 429) or status >= 500:
                        last_error = f"探针服务暂不可用 HTTP={status}"
                        continue
                    last_error = f"探针未返回权威账号 JSON HTTP={status}"
                if attempt < 3:
                    self.log(
                        f"[认证] 身份/账号探针第 {attempt}/3 轮未就绪，继续重试: {last_error}"
                        f"（通道统计={self._format_channel_hits(channel_hits)}）"
                    )
                    self._wait(attempt * 2)
            raise RegistrationReadinessError(f"身份/账号探针未通过，账号未入池: {last_error}")
        finally:
            safe_call(getattr(session, "close", None), context="probe_registration_account.session.close", log_fn=getattr(self, "log", None))

    @staticmethod
    def _format_channel_hits(channel_hits) -> str:
        try:
            items = [(str(k), int(v)) for k, v in dict(channel_hits or {}).items()]
        except Exception:
            return "-"
        if not items:
            return "-"
        return ",".join(f"{name}×{count}" for name, count in sorted(items))

    def _finalize_registration_readiness(self, page, context=None):
        """Gate new registrations on Callback completion, an access token, and an account probe."""
        access_token = ""
        session_payload = {}
        last_error = ""
        if context is None:
            try:
                context = page.context
            except Exception:
                context = None
        cached_token, cached_payload = self._cached_session_payload(max_age=300.0)
        if cached_token:
            access_token, session_payload = cached_token, cached_payload
        for attempt in range(1, 6):
            self._check_cancelled()
            if access_token:
                break
            try:
                access_token, session_payload = self._acquire_chatgpt_session(context)
            except TaskCancelledError:
                raise
            except Exception as exc:
                last_error = str(exc)[:220]
                session_payload = {}
                access_token = ""
            if access_token:
                break
            last_error = "Session JSON 缺少 accessToken"
            if attempt < 5:
                self.log(f"[认证] Callback 后 Session 第 {attempt}/5 次尚未就绪，继续等待: {last_error}")
                self._wait(attempt * 2)
        if not access_token:
            raise RegistrationReadinessError(f"Callback 后 Session 未就绪，账号未入池: {last_error}")
        callback_source = self._registration_callback_source(page) or "session_cookie"
        self._record_registration_stage("callback_observed", source=callback_source)
        self._record_registration_stage("session_confirmed", source="api_auth_session")
        try:
            probe = self._probe_registration_account(context, access_token, page)
        except RegistrationReadinessError:
            raise
        except Exception as exc:
            raise RegistrationReadinessError(f"身份/账号探针未通过，账号未入池: {str(exc)[:220]}") from exc
        self._record_registration_stage(
            "account_probes_confirmed",
            status=int(probe.get("status") or 0),
            probe_path=str(probe.get("authoritative_path") or ""),
            channel=str(probe.get("channel") or ""),
        )
        evidence = dict(getattr(self, "_registration_network_evidence", None) or {})
        sentinel_prepare_observed = bool(evidence.get("sentinel_prepare_observed"))
        sentinel_finalize_observed = bool(evidence.get("sentinel_finalize_observed"))
        self.log(
            f"[认证] 注册后 Sentinel 流量观察: prepare={'已观察' if sentinel_prepare_observed else '未观察'}"
            f" / finalize={'已观察' if sentinel_finalize_observed else '未观察'}"
        )
        return {
            "access_token": access_token,
            "session": session_payload,
            "readiness": {
                "ready": True,
                "stage": "account_probes_confirmed",
                "callback_confirmed": True,
                "callback_observed": callback_source != "session_cookie",
                "callback_source": callback_source,
                "session_confirmed": True,
                "sentinel_prepare_observed": sentinel_prepare_observed,
                "sentinel_finalize_observed": sentinel_finalize_observed,
                "account_probe": probe,
            },
        }

    def _register_via_password_api(self, page):
        """密码模式注册：POST /api/accounts/user/register（载荷含密码+用户名）。

        载荷结构来自抓包：{"password": ..., "username": email}；
        替代 authorize/continue（无密码版），让 API 极简模式注册的账号自带密码。
        """
        email_addr = str(getattr(self.account, "email", "") or "")
        password = str(getattr(self.account, "openai_password", "") or "")
        if not password:
            password = self._generate_password()
            try:
                self.account.openai_password = password
            except Exception as exc:
                ignore_best_effort_error(exc, "register_via_password_api.set_openai_password", getattr(self, "log", None))
            safe_call(self.log, "已生成独立 GPT 密码（内容不写入日志）", context="register_via_password_api.self.log")
        if len(password) < 12:
            password = (password + "Aa1!" * 4)[:12]
        body = {"password": password, "username": email_addr}
        resp = self._auth_api(
            page,
            "/api/accounts/user/register",
            method="POST",
            body=body,
            referer=AUTH_BASE_URL + "/log-in",
        )
        if not isinstance(resp, dict):
            raise RuntimeError(f"UserRegister 接口失败: {resp}")
        text = str(resp.get("text") or "")[:500]
        if not resp.get("ok"):
            if any(h in text for h in ("user_already_exists", "already has an account", "already exists")):
                raise AuthAccountStateError("该邮箱已有 OpenAI 账号")
            raise RuntimeError(f"UserRegister 接口失败: {text}")
        data = resp.get("data") or {}
        return data.get("continue_url") or ""

    def _enable_mfa_via_api(self, access_token, storage_state_json):
        """纯 HTTP 协议开通验证器 MFA（基于 curl_cffi，无浏览器 / 无 Sentinel）。

        接口流程：
        GET  /backend-api/accounts/mfa_info -> 检查是否已开通
        POST /backend-api/accounts/mfa/enroll {"factor_type":"totp"} -> {secret, session_id}
        POST /backend-api/accounts/mfa/user/activate_enrollment {"code","factor_type","session_id"}
        Token 过期或遇 401/403 需近期重登时自动走纯 HTTP 协议登录刷新会话。
        """
        from engines.protocol_login_core.protocol_mfa import enable_totp_mfa_via_protocol

        self._check_cancelled()
        proxy_url = str(
            getattr(self.register_proxy, "chain_url", "")
            or getattr(self.register_proxy, "dynamic_proxy", "")
            or getattr(self.register_proxy, "local_proxy", "")
            or ""
        )
        return enable_totp_mfa_via_protocol(
            account=self.account,
            access_token=str(access_token or ""),
            storage_state_json=storage_state_json,
            proxy_url=proxy_url,
            log=self.log,
            stop_event=getattr(self, "stop_event", None),
            allow_protocol_relogin=True,
        )

    def _goto_continue(self, page, url):
        """跳到认证流程的 continue_url；目标是 chatgpt 时只等响应头（cookies 已设置），随后停掉残留下载。"""
        is_chatgpt = False
        try:
            is_chatgpt = "chatgpt.com" in str(url or "")
        except Exception:
            is_chatgpt = False
        wait_until = "commit" if is_chatgpt else "domcontentloaded"
        safe_call(getattr(page, "goto", None), url, wait_until=wait_until, timeout=90000, context="goto_continue.page.goto", log_fn=getattr(self, "log", None))
        if is_chatgpt:
            safe_call(getattr(page, "evaluate", None), "window.stop()", context="goto_continue.page.evaluate", log_fn=getattr(self, "log", None))

    def _handle_add_phone_via_api(self, page):
        stop_ev = getattr(self, "stop_event", None)
        check_task_cancelled(stop_ev)
        try:
            provider = self.phone_provider
        except Exception:
            return False
        if provider is None:
            return False
        try:
            activation = provider.next()
        except TaskCancelledError:
            raise
        except Exception:
            return False
        if not activation:
            return False
        verified_ok = False
        try:
            check_task_cancelled(stop_ev)
            number = str(getattr(activation, "number", "") or getattr(activation, "phone_number", "") or "")
            if not number:
                return False
            try:
                self.active_register_phone = activation
                self.log(f"手机验证，使用手机号: {number}")
            except Exception as exc:
                ignore_best_effort_error(exc, "handle_add_phone_via_api.set_active_register_phone", getattr(self, "log", None))
            send_resp = self._auth_api(
                page,
                AUTH_PHONE_SEND_URL,
                method="POST",
                body={"phone_number": number, "channel": "sms"},
                referer=AUTH_BASE_URL + "/add-phone",
            )
            if not (isinstance(send_resp, dict) and send_resp.get("ok")):
                return False
            check_task_cancelled(stop_ev)
            code = ""
            if hasattr(provider, "wait_for_code") and callable(provider.wait_for_code):
                try:
                    code = str(provider.wait_for_code(activation, stop_event=stop_ev) or "").strip()
                except TypeError:
                    code = str(provider.wait_for_code(activation) or "").strip()
            elif callable(provider):
                email_addr = str(getattr(self.account, "email", "") or "")
                code = str(provider("code", email_addr, activation) or "").strip()
            check_task_cancelled(stop_ev)
            if not code:
                return False
            resp2 = self._auth_api(
                page,
                AUTH_PHONE_OTP_VALIDATE_URL,
                method="POST",
                body={"code": code},
                referer=AUTH_BASE_URL + "/phone-verification",
            )
            if isinstance(resp2, dict) and resp2.get("ok"):
                verified_ok = True
                cont_url = str((resp2.get("data") or {}).get("continue_url") or "").strip()
                if cont_url:
                    self._goto_continue(page, cont_url)
                return True
            return False
        except TaskCancelledError:
            raise
        except Exception as exc:
            safe_call(self.log, f"手机验证 API 失败: {exc}", context="handle_add_phone_via_api.self.log")
            return False
        finally:
            if verified_ok:
                finish_fn = getattr(self, "_finish_phone_activation", None)
                if callable(finish_fn):
                    finish_fn(provider, activation)
            else:
                cancel_fn = getattr(self, "_cancel_phone_activation", None)
                if callable(cancel_fn):
                    cancel_fn(provider, activation)

    def _capture_icloud_password_controls(self, page):
        append = getattr(self, "_icloud_auth_capture_append", None)
        if not callable(append):
            return
        js = r"""() => Array.from(document.querySelectorAll('button, a, [role="button"], [role="link"]'))
                    .filter(el => {
                        const r = el.getBoundingClientRect();
                        const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
                    })
                    .map(el => ({
                        tag: el.tagName.toLowerCase(),
                        text: (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120),
                        role: el.getAttribute('role') || '',
                        action: el.getAttribute('data-dd-action-name') || '',
                        testid: el.getAttribute('data-testid') || '',
                    }))
                    .filter(item => item.text || item.action || item.testid)
                    .slice(0, 30)"""
        try:
            controls = page.evaluate(js)
        except Exception:
            return
        try:
            url = str(page.url or "")
        except Exception:
            url = ""
        try:
            path = "/" + url.split("/", 3)[3] if url and "/" in url[8:] else url
        except Exception:
            path = url
        try:
            append({
                "event": "password_option_controls",
                "page_path": path,
                "controls": controls,
            })
        except Exception as exc:
            ignore_best_effort_error(exc, "capture_icloud_password_controls.append", getattr(self, "log", None))

    def _context_has_chatgpt_page(self, page):
        try:
            ctx = page.context
        except Exception:
            return False
        try:
            for p in ctx.pages:
                try:
                    if self._has_chatgpt_session(p):
                        return True
                except Exception:
                    continue
        except Exception:
            return False
        return False

    def _is_cloudflare_challenge(self, text):
        text = str(text or "")
        if "challenges.cloudflare.com" in text:
            return True
        if "__cf_chl" in text:
            return True
        if "Just a moment" in text:
            return True
        return False

    def _extract_cloudflare_challenge_url(self, text):
        patterns = (
            r'cUPMDTk:\s*"([^"]+)"',
            r'history\.replaceState\([^,]+,[^,]+,"([^"]+)"',
        )
        for pat in patterns:
            m = re.search(pat, str(text or ""))
            if m:
                url = m.group(1)
                url = url.replace(r"\/", "/")
                if url.startswith("http"):
                    return url
                if url.startswith("/"):
                    return AUTH_BASE_URL + url
        return ""

    def _handle_cloudflare_challenge(self, page, challenge_html):
        if self.headless:
            raise RuntimeError("触发 Cloudflare challenge，但当前开启了无头模式，无法手动验证；请取消 UI 中的“无头浏览器”后重试")
        challenge_url = self._extract_cloudflare_challenge_url(challenge_html)
        if not challenge_url:
            raise RuntimeError("触发 Cloudflare challenge，但未能解析挑战 URL；请换代理或手动刷新页面后重试")
        ctx = page.context
        challenge_page = ctx.new_page()
        safe_call(getattr(challenge_page, "goto", None), challenge_url, wait_until="domcontentloaded", timeout=90000, context="handle_cloudflare_challenge.challenge_page.goto", log_fn=getattr(self, "log", None))
        safe_call(self.log, "Cloudflare 页面已在新标签页打开，请在弹出的 Chromium 窗口中手动完成验证", context="handle_cloudflare_challenge.self.log")
        deadline = time.time() + 120
        last_log = 0.0
        while time.time() < deadline:
            try:
                if self._has_cloudflare_clearance(page):
                    self.log("Cloudflare 已放行，重试提交邮箱验证码")
                    safe_call(getattr(challenge_page, "close", None), context="handle_cloudflare_challenge.challenge_page.close", log_fn=getattr(self, "log", None))
                    if "/email-verification" in str(page.url or ""):
                        safe_call(getattr(page, "reload", None), context="handle_cloudflare_challenge.page.reload", log_fn=getattr(self, "log", None))
                    return True
            except Exception as exc:
                ignore_best_effort_error(exc, "handle_cloudflare_challenge.self._has_cloudflare_clearance", getattr(self, "log", None))
            remaining = int(deadline - time.time())
            if time.time() - last_log >= 10:
                safe_call(self.log, f"仍在等待 Cloudflare 放行，剩余约 {remaining}s", context="handle_cloudflare_challenge.self.log")
                last_log = time.time()
            time.sleep(2)
        raise RuntimeError("Cloudflare 120 秒内未放行；当前代理/IP 风控过高，请更换动态代理后重试")

    def _has_cloudflare_clearance(self, page):
        try:
            cookies = page.context.cookies()
            return any(c.get("name") == "cf_clearance" for c in cookies)
        except Exception:
            return False

    def _page_text_summary(self, page, max_length=500):
        try:
            body = page.locator("body").inner_text(timeout=1500) or ""
        except Exception:
            return ""
        text = re.sub(r"\s+", " ", body).strip()
        if max_length:
            return text[:int(max_length)]
        return text
