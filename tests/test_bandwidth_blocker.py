"""低流量模式：注册/提链浏览器请求拦截测试。"""
import time
import unittest
from types import SimpleNamespace

from core.app_models import MailAccount
from engines.register_worker import BANDWIDTH_BLOCKED_HOSTS, CHATGPT_FRONTEND_BLOCK_HOSTS, NeedsLogin, OpenAIRegisterPayLinkWorker, REGISTRATION_ACCOUNT_PROBE_PATHS


class UserExistsDetectionTests(unittest.TestCase):
    def setUp(self):
        self.worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)

    def _page_with_text(self, text):
        page = SimpleNamespace()
        page.locator = lambda sel: SimpleNamespace(inner_text=lambda timeout=0: text)
        return page

    def test_page_shows_user_exists_japanese(self):
        self.assertTrue(self.worker._page_shows_user_exists(self._page_with_text("このメールアドレスには、すでにアカウントがあります")))

    def test_page_shows_user_exists_code(self):
        self.assertTrue(self.worker._page_shows_user_exists(self._page_with_text("error_code: user_already_exists")))

    def test_page_does_not_show_user_exists(self):
        self.assertFalse(self.worker._page_shows_user_exists(self._page_with_text("Welcome back")))

    def test_signup_login_link_not_user_exists_japanese(self):
        # 注册页底部的"已有账号？去登录"是正常文案，不能误判为已有账号
        self.assertFalse(self.worker._page_shows_user_exists(self._page_with_text("すでにアカウントをお持ちですか？ ログイン")))

    def test_signup_login_link_not_user_exists_english(self):
        self.assertFalse(self.worker._page_shows_user_exists(self._page_with_text("Already have an account? Log in")))

    def test_authorize_continue_user_exists_raises_needs_login(self):
        worker = self.worker
        worker._sentinel_req_via_page = lambda page, flow: "token"
        worker.account = MailAccount(email="a@b.com", password="", client_id="", refresh_token="", raw="")
        worker._auth_api = lambda page, path, method="POST", body=None, form=None, referer="", extra_headers=None: {
            "ok": False,
            "text": '{"error":{"code":"user_already_exists"}}',
        }
        with self.assertRaises(NeedsLogin):
            worker._authorize_continue_via_api(SimpleNamespace())

    def test_marked_existing_forces_login(self):
        worker = self.worker
        worker.account = MailAccount(email="a@b.com", password="p", client_id="", refresh_token="", raw="")
        self.assertFalse(worker._account_needs_login())
        worker._account_marked_existing = True
        self.assertTrue(worker._account_needs_login())


class LoginDetectionTests(unittest.TestCase):
    def _worker(self, account):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.account = account
        return worker

    def test_existing_account_with_rt_goes_login(self):
        account = MailAccount(email="a@b.com", password="", client_id="c", refresh_token="", raw="", openai_rt="rt_xxx")
        self.assertTrue(self._worker(account)._account_needs_login())

    def test_existing_account_with_refresh_token_goes_login(self):
        account = MailAccount(email="a@b.com", password="", client_id="c", refresh_token="rt", raw="")
        self.assertTrue(self._worker(account)._account_needs_login())

    def test_fresh_account_goes_signup(self):
        account = MailAccount(email="fresh@b.com", password="p", client_id="", refresh_token="", raw="")
        self.assertFalse(self._worker(account)._account_needs_login())


class SavedSessionDispatchTests(unittest.TestCase):
    """注册任务分流：账号数据明确有 Session 走登录，否则一律走注册。"""

    def _worker(self, account):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.account = account
        worker.log = lambda message: None
        worker._account_marked_existing = False
        return worker

    def test_has_saved_session_with_rt(self):
        account = MailAccount(email="a@b.com", password="", client_id="", refresh_token="", raw="", openai_rt="rt_x")
        self.assertTrue(self._worker(account)._account_has_saved_session())

    def test_has_saved_session_with_imported_access_token(self):
        account = MailAccount(email="a@b.com", password="", client_id="", refresh_token="", raw="", imported_session={"access_token": "AT"})
        self.assertTrue(self._worker(account)._account_has_saved_session())

    def test_has_saved_session_with_gpt_password(self):
        account = MailAccount(email="a@b.com", password="", client_id="", refresh_token="", raw="", openai_password="GPT_PW")
        self.assertTrue(self._worker(account)._account_has_saved_session())

    def test_fresh_account_has_no_saved_session(self):
        account = MailAccount(email="fresh@b.com", password="p", client_id="c", refresh_token="r", raw="")
        self.assertFalse(self._worker(account)._account_has_saved_session())

    def test_register_dispatches_login_when_session_saved(self):
        account = MailAccount(email="a@b.com", password="", client_id="", refresh_token="", raw="", openai_rt="rt_x")
        worker = self._worker(account)
        calls = []
        worker._login_existing_account = lambda page, context: calls.append("login")
        worker._create_openai_signin_url = lambda context: "https://auth"
        worker._register(SimpleNamespace(), SimpleNamespace())
        self.assertEqual(calls, ["login"])
        self.assertTrue(worker._account_marked_existing)

    def test_register_goes_signup_without_session(self):
        account = MailAccount(email="fresh@b.com", password="p", client_id="", refresh_token="", raw="")
        worker = self._worker(account)
        calls = []
        page = SimpleNamespace(goto=lambda *args, **kwargs: calls.append("goto"))
        worker._login_existing_account = lambda page, context: calls.append("login")
        worker._create_openai_signin_url = lambda context: "https://auth"
        worker._register_ui_loop = lambda page, context: calls.append("signup_ui")
        worker._register(page, SimpleNamespace())
        self.assertIn("signup_ui", calls)
        self.assertNotIn("login", calls)

    def test_register_switches_login_when_user_exists_midway(self):
        account = MailAccount(email="a@b.com", password="p", client_id="", refresh_token="", raw="")
        worker = self._worker(account)
        calls = []
        page = SimpleNamespace(goto=lambda *args, **kwargs: calls.append("goto"))
        worker._login_existing_account = lambda page, context: calls.append("login")
        worker._create_openai_signin_url = lambda context: "https://auth"
        def raise_needs_login(page, context):
            raise NeedsLogin("该邮箱已有 OpenAI 账号")
        worker._register_ui_loop = raise_needs_login
        worker._register(page, SimpleNamespace())
        self.assertIn("login", calls)
        self.assertTrue(worker._account_marked_existing)

    def test_password_login_hands_incomplete_about_you_to_registration_tail(self):
        account = MailAccount(
            email="a@icloud.com",
            password="",
            client_id="",
            refresh_token="",
            raw="",
            openai_password="GPT_PW",
        )
        worker = self._worker(account)
        calls = []
        page = SimpleNamespace(
            url="https://auth.openai.com/about-you",
            goto=lambda *_args, **_kwargs: None,
        )
        worker._create_login_url = lambda _context: "https://auth.openai.com/log-in"
        worker._detect_route_error = lambda _page: ""
        worker._has_chatgpt_session = lambda _page: False
        worker._has_about_you_form = lambda _page: True
        worker._register_ui_loop = lambda current_page, current_context: calls.append(
            ("registration_tail", current_page, current_context)
        )
        context = SimpleNamespace()

        worker._login_existing_account(page, context)

        self.assertEqual(calls, [("registration_tail", page, context)])

    def test_password_login_resets_otp_cutoff_after_password_submission(self):
        account = MailAccount(
            email="a@icloud.com",
            password="",
            client_id="",
            refresh_token="",
            raw="",
            openai_password="GPT_PASSWORD_123!",
        )
        worker = self._worker(account)
        page = SimpleNamespace(
            url="https://auth.openai.com/log-in/password",
            goto=lambda *_args, **_kwargs: None,
        )
        observed = {}
        before_login = time.time()
        worker._create_login_url = lambda _context: "https://auth.openai.com/log-in"
        worker._detect_route_error = lambda _page: ""
        worker._has_chatgpt_session = lambda current: current.url == "https://chatgpt.com/"
        worker._has_about_you_form = lambda _page: False
        worker._security_page_text = lambda _page: ""
        worker._looks_like_authenticator_challenge = lambda *_args: False
        worker._submit_saved_totp_login_if_visible = lambda _page: False
        worker._has_visible_password = lambda current: "password" in current.url
        worker._fill_password_step = lambda current: (setattr(current, "url", "https://auth.openai.com/email-verification") or True)
        worker._switch_to_saved_password_login_if_visible = lambda _page: False
        worker._has_otp_input = lambda current: "email-verification" in current.url
        worker._fill_email_if_visible = lambda _page: False
        worker._click_auth_entry_if_visible = lambda _page: False

        def submit_code(current, min_timestamp):
            observed["min_timestamp"] = min_timestamp
            observed["grace"] = worker._otp_timestamp_grace_seconds
            current.url = "https://chatgpt.com/"

        worker._submit_email_code = submit_code
        worker._login_existing_account(page, SimpleNamespace())

        self.assertGreaterEqual(observed["min_timestamp"], before_login)
        self.assertEqual(observed["grace"], 2.0)


class _Route:
    def __init__(self, url, resource_type, calls, fulfilled=None, method="GET"):
        self.request = SimpleNamespace(url=url, resource_type=resource_type, method=method)
        self._calls = calls
        self._fulfilled = fulfilled if fulfilled is not None else []

    def abort(self):
        self._calls.append("abort")

    def continue_(self):
        self._calls.append("continue")

    def fulfill(self, **kwargs):
        self._calls.append("fulfill")
        self._fulfilled.append(kwargs)

class BandwidthBlockerTests(unittest.TestCase):
    def setUp(self):
        self.worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        self.worker.block_chatgpt_frontend = True

    def _check(self, url, resource_type):
        calls = []
        self.worker._maybe_block_bandwidth_request(_Route(url, resource_type, calls))
        return calls[0] if calls else ""

    def test_low_bandwidth_blocks_images_fonts_media(self):
        self.worker.bandwidth_saver = True
        self.assertEqual(self._check("https://auth.openai.com/a.png", "image"), "abort")
        self.assertEqual(self._check("https://x.com/a.woff2", "font"), "abort")
        self.assertEqual(self._check("https://x.com/v.mp4", "media"), "abort")
        self.assertEqual(self._check("https://cdn.jsdelivr.net/img.png", "image"), "abort")

    def test_trackers_blocked_always(self):
        self.worker.bandwidth_saver = True
        self.assertEqual(self._check("https://www.google-analytics.com/ga.js", "script"), "abort")
        self.assertEqual(self._check("https://fonts.gstatic.com/x.woff2", "font"), "abort")

    def test_openai_and_cloudflare_never_blocked(self):
        self.worker.bandwidth_saver = True
        self.assertEqual(self._check("https://auth.openai.com/api/csrf", "xhr"), "continue")
        self.assertEqual(self._check("https://chatgpt.com/cdn-cgi/challenge", "script"), "continue")
        self.assertEqual(self._check("https://auth.openai.com/static/app.js", "script"), "continue")

    def test_disabled_saver_keeps_images_but_blocks_media_and_trackers(self):
        self.worker.bandwidth_saver = False
        self.assertEqual(self._check("https://auth.openai.com/a.png", "image"), "continue")
        self.assertEqual(self._check("https://x.com/v.mp4", "media"), "abort")
        self.assertEqual(self._check("https://www.googletagmanager.com/gtm.js", "script"), "abort")

    def test_chatgpt_frontend_blocked_in_registration(self):
        self.worker.bandwidth_saver = True
        self.assertEqual(self._check("https://chatgpt.com/_next/static/app.js", "script"), "abort")
        self.assertEqual(self._check("https://ab.chatgpt.com/static/main.js", "script"), "abort")
        self.assertEqual(self._check("https://chatgpt.com/api/auth/session", "fetch"), "continue")
        self.assertEqual(self._check("https://auth.openai.com/static/app.js", "script"), "continue")

    def test_registration_gate_probe_paths_must_pass_frontend_blocker(self):
        """入池闸门的账号探针要跨页面内 fetch 直取，不能被自家拦截器播断。

        否则页面通道探针会在出浏览器前就被 abort，只能回退 requests，
        而 requests 的非浏览器 TLS 指纹正是注册慢/偶发超时的根因。
        """
        self.worker.bandwidth_saver = True
        for path in REGISTRATION_ACCOUNT_PROBE_PATHS:
            self.assertEqual(
                self._check("https://chatgpt.com" + path, "fetch"), "continue", path
            )
        # 其余 ChatGPT API 继续拦，流量该省还是省
        self.assertEqual(self._check("https://chatgpt.com/backend-api/conversation", "fetch"), "abort")

    def test_frontend_block_hosts_are_the_chatgpt_domains(self):
        self.assertIn("chatgpt.com", CHATGPT_FRONTEND_BLOCK_HOSTS)
        self.assertIn("ab.chatgpt.com", CHATGPT_FRONTEND_BLOCK_HOSTS)
        self.assertIn("cdn.oaistatic.com", CHATGPT_FRONTEND_BLOCK_HOSTS)
        self.assertNotIn("auth-cdn.oaistatic.com", CHATGPT_FRONTEND_BLOCK_HOSTS)

    def test_cdn_oaistatic_blocked_but_auth_cdn_allowed_in_registration(self):
        self.worker.bandwidth_saver = True
        self.worker.enable_auth_cdn_cache = False
        self.assertEqual(self._check("https://cdn.oaistatic.com/assets/main-abc.js", "script"), "abort")
        self.assertEqual(self._check("https://cdn.oaistatic.com/assets/style-abc.css", "stylesheet"), "abort")
        self.assertEqual(self._check("https://auth-cdn.oaistatic.com/assets/auth-xyz.js", "script"), "continue")
        self.assertEqual(self._check("https://update.googleapis.com/service/update2", "xhr"), "abort")
        self.assertEqual(self._check("https://clients2.google.com/cr/report", "fetch"), "abort")

    def test_chatgpt_frontend_allowed_for_rt_authorization(self):
        self.worker.block_chatgpt_frontend = False
        self.worker.bandwidth_saver = False
        self.assertEqual(self._check("https://chatgpt.com/_next/static/app.js", "script"), "continue")
        self.assertEqual(self._check("https://cdn.oaistatic.com/assets/main-abc.js", "script"), "continue")

    def test_auth_cdn_cache_persists_to_disk_and_skips_double_counting_traffic(self):
        import tempfile
        from pathlib import Path
        from engines.register_worker import _AuthCdnStaticCache

        url = "https://auth-cdn.oaistatic.com/assets/index-deadbeef.js"
        payload = b"console.log('cached-auth-bundle');" * 50

        with tempfile.TemporaryDirectory() as tmp:
            cache1 = _AuthCdnStaticCache(Path(tmp))
            worker1 = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
            worker1.block_chatgpt_frontend = True
            worker1.bandwidth_saver = True
            worker1.enable_auth_cdn_cache = True
            worker1._auth_cdn_cache = cache1
            worker1._traffic_bytes = {"down": 0, "up": 0}
            worker1._traffic_detail = {"down": {}, "up": {}}
            worker1._locally_fulfilled_counts = {}
            worker1._auth_cdn_cache_hits = 0
            worker1._auth_cdn_cache_saved_bytes = 0
            logs: list[str] = []
            worker1.log = logs.append

            # 1) 首次访问未命中缓存 -> 放行经代理下载，并在响应到达时写入缓存与统计真实流量
            calls1: list[str] = []
            fulfilled1: list[dict] = []
            worker1._maybe_block_bandwidth_request(_Route(url, "script", calls1, fulfilled1))
            self.assertEqual(calls1, ["continue"])

            req_obj = SimpleNamespace(url=url, resource_type="script", method="GET", headers={"accept": "*/*"}, post_data="")
            worker1._count_upload_bytes(req_obj)
            resp_obj = SimpleNamespace(
                url=url,
                status=200,
                request=req_obj,
                headers={"content-type": "application/javascript; charset=utf-8", "content-length": "420"},
                body=lambda: payload,
            )
            worker1._count_download_bytes(resp_obj)
            self.assertGreater(worker1._traffic_bytes["down"], 420)
            self.assertGreater(worker1._traffic_bytes["up"], 0)
            self.assertTrue(cache1.has(url))

            # 2) 新建独立实例（模拟重启或第二个账号）从磁盘命中缓存 -> route.fulfill 且不计入代理下载流量
            cache2 = _AuthCdnStaticCache(Path(tmp))
            worker2 = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
            worker2.block_chatgpt_frontend = True
            worker2.bandwidth_saver = True
            worker2.enable_auth_cdn_cache = True
            worker2._auth_cdn_cache = cache2
            worker2._traffic_bytes = {"down": 0, "up": 0}
            worker2._traffic_detail = {"down": {}, "up": {}}
            worker2._locally_fulfilled_counts = {}
            worker2._auth_cdn_cache_hits = 0
            worker2._auth_cdn_cache_saved_bytes = 0
            logs2: list[str] = []
            worker2.log = logs2.append

            calls2: list[str] = []
            fulfilled2: list[dict] = []
            worker2._maybe_block_bandwidth_request(_Route(url, "script", calls2, fulfilled2))
            self.assertEqual(calls2, ["fulfill"])
            self.assertEqual(fulfilled2[0]["status"], 200)
            self.assertEqual(fulfilled2[0]["body"], payload)
            self.assertEqual(fulfilled2[0]["headers"]["access-control-allow-origin"], "*")
            self.assertEqual(worker2._auth_cdn_cache_hits, 1)
            self.assertEqual(worker2._auth_cdn_cache_saved_bytes, len(payload))

            # 本地 fulfill 触发的 response 事件不应被重复计入代理下载流量
            worker2._count_download_bytes(resp_obj)
            self.assertEqual(worker2._traffic_bytes["down"], 0)

            worker2._log_traffic_summary()
            self.assertTrue(any("本地缓存命中 1 次" in m for m in logs2))

    def test_cookie_login_sets_interactive_mode_and_pumps_event_loop(self):
        import json
        from unittest.mock import patch

        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.register_proxy = None
        worker.log = lambda _m: None
        worker.headless = True
        worker.bandwidth_saver = True
        worker.block_chatgpt_frontend = True
        worker.low_traffic_api = True
        worker._interactive_web_login = False

        pumped = []
        closed_browser = []

        class _FakePage:
            def __init__(self):
                self._closed = False

            def goto(self, *_a, **_kw):
                pass

            def bring_to_front(self):
                pass

            def is_closed(self):
                return self._closed

            def wait_for_timeout(self, ms):
                pumped.append(ms)
                if len(pumped) >= 2:
                    self._closed = True

        class _FakeContext:
            def __init__(self):
                self.pages = []
                self.routes = []

            def route(self, pattern, handler):
                self.routes.append(pattern)

            def new_page(self):
                pg = _FakePage()
                self.pages.append(pg)
                return pg

            def cookies(self):
                return [{"name": "oai-did", "value": "fresh"}]

            def storage_state(self):
                raise AssertionError("storage_state() must not be called in headed cookie login (causes blank-tab flashing)")

        class _FakeBrowser:
            def is_connected(self):
                return True

        class _FakePW:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        fake_browser = _FakeBrowser()
        fake_ctx = _FakeContext()

        def _fake_new_context(_p, _proxy, _state):
            worker._install_bandwidth_blocker(fake_ctx)
            return fake_browser, fake_ctx

        worker._prepare_fingerprint_for_proxy = lambda *_a, **_kw: None
        worker._new_browser_context = _fake_new_context
        worker._log_browser_proxy_status = lambda *_a, **_kw: None
        worker._has_chatgpt_session = lambda _pg: True
        worker._close_browser = lambda c, b: closed_browser.append((c, b))

        with patch("engines.register_worker.sync_playwright", return_value=_FakePW()):
            res = worker.open_account_from_saved_session(
                json.dumps({"cookies": [{"name": "old", "value": "1"}]})
            )

        self.assertTrue(worker._interactive_web_login)
        self.assertFalse(worker.block_chatgpt_frontend)
        self.assertEqual(fake_ctx.routes, [])
        self.assertEqual(pumped, [250, 250])
        self.assertTrue(res["refreshed"])
        self.assertIn("fresh", res["storage_state_json"])
        self.assertEqual(len(closed_browser), 1)

    def test_requestfinished_sizes_excludes_aborted_and_cached_and_uses_wire_bytes(self):
        import tempfile
        from pathlib import Path
        from engines.register_worker import _AuthCdnStaticCache

        with tempfile.TemporaryDirectory() as tmp:
            cache = _AuthCdnStaticCache(Path(tmp))
            worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
            worker.block_chatgpt_frontend = True
            worker.bandwidth_saver = True
            worker.enable_auth_cdn_cache = True
            worker._auth_cdn_cache = cache
            logs: list[str] = []
            worker.log = logs.append

            listeners = {}

            class _FakeCtx:
                def on(self, event, cb):
                    listeners[event] = cb

            worker._install_traffic_counter(_FakeCtx())
            self.assertIn("requestfinished", listeners)
            self.assertNotIn("request", listeners)

            # 1) Statsig telemetry POST is fulfilled locally with 200 noop (zero proxy upload/download)
            calls_stat: list[str] = []
            fulfilled_stat: list[dict] = []
            stat_url = "https://chatgpt.com/ces/v1/rgstr?k=1"
            worker._maybe_block_bandwidth_request(
                _Route(stat_url, "fetch", calls_stat, fulfilled_stat)
            )
            self.assertEqual(calls_stat, ["fulfill"])
            self.assertEqual(fulfilled_stat[0]["status"], 200)
            stat_req = SimpleNamespace(
                url=stat_url,
                resource_type="fetch",
                method="POST",
                sizes=lambda: {"requestHeadersSize": 900, "requestBodySize": 50000, "responseHeadersSize": 80, "responseBodySize": 36},
            )
            stat_resp = SimpleNamespace(url=stat_url, status=200, request=stat_req, headers={}, body=lambda: b"{}")
            listeners["response"](stat_resp)
            listeners["requestfinished"](stat_req)
            self.assertEqual(worker._blocked_requests_count, 1)
            self.assertEqual(worker._traffic_bytes["up"], 0)
            self.assertEqual(worker._traffic_bytes["down"], 0)

            # 1b) Non-Statsig blocked ChatGPT API is still aborted with 0 traffic
            calls_abort: list[str] = []
            worker._maybe_block_bandwidth_request(
                _Route("https://chatgpt.com/backend-api/conversation", "fetch", calls_abort)
            )
            self.assertEqual(calls_abort, ["abort"])
            self.assertEqual(worker._blocked_requests_count, 2)
            self.assertEqual(worker._traffic_bytes["up"], 0)
            self.assertEqual(worker._traffic_bytes["down"], 0)

            # 2) Real compressed JS response (uncompressed 200KB, Brotli wire 45KB)
            js_url = "https://auth-cdn.oaistatic.com/assets/app-1234.js"
            big_body = b"x" * 200_000
            real_req = SimpleNamespace(
                url=js_url,
                resource_type="script",
                method="GET",
                sizes=lambda: {
                    "requestHeadersSize": 400,
                    "requestBodySize": 0,
                    "responseHeadersSize": 300,
                    "responseBodySize": 45_000,
                },
            )
            real_resp = SimpleNamespace(
                url=js_url,
                status=200,
                request=real_req,
                headers={"content-type": "application/javascript"},
                body=lambda: big_body,
            )
            listeners["response"](real_resp)
            listeners["requestfinished"](real_req)
            self.assertTrue(cache.has(js_url))
            # Uses compressed 45_300 bytes instead of uncompressed 200_000 bytes
            self.assertEqual(worker._traffic_bytes["down"], 45_300)
            self.assertEqual(worker._traffic_bytes["up"], 400)

            # 3) Second fetch hits disk cache via route.fulfill -> 0 additional up/down bytes
            calls_hit: list[str] = []
            fulfilled: list[dict] = []
            worker._maybe_block_bandwidth_request(_Route(js_url, "script", calls_hit, fulfilled))
            self.assertEqual(calls_hit, ["fulfill"])
            listeners["response"](real_resp)
            listeners["requestfinished"](real_req)
            self.assertEqual(worker._traffic_bytes["down"], 45_300)
            self.assertEqual(worker._traffic_bytes["up"], 400)

            worker._log_traffic_summary()
            self.assertTrue(any("真实压缩代理流量" in m for m in logs))
            self.assertTrue(any("本地拦截无关请求 2 次" in m for m in logs))

    def test_proxy_health_singleflight_deduplicates_concurrent_checks(self):
        import threading
        from unittest.mock import patch
        from adapters.proxy_core import ProxyConfig, ProxyHealthResult

        proxy = ProxyConfig(local_proxy="http://127.0.0.1:17890")
        call_count = {"n": 0}
        lock = threading.Lock()
        real_event_cls = threading.Event
        all_waiters_blocked = real_event_cls()
        waiter_threads: set[int] = set()
        waiter_lock = threading.Lock()

        class _CountingEvent:
            def __init__(self):
                self._ev = real_event_cls()

            def set(self):
                return self._ev.set()

            def clear(self):
                return self._ev.clear()

            def is_set(self):
                return self._ev.is_set()

            def wait(self, timeout=None):
                tid = threading.get_ident()
                with waiter_lock:
                    waiter_threads.add(tid)
                    if len(waiter_threads) >= 3:
                        all_waiters_blocked.set()
                return self._ev.wait(timeout=timeout)

        def fake_detect(_target, *, check_stripe=True):
            with lock:
                call_count["n"] += 1
            self.assertTrue(all_waiters_blocked.wait(timeout=5.0), "Expected 3 peer threads to wait on singleflight")
            return ProxyHealthResult(True, ip="1.2.3.4", country="JP", timezone="Asia/Tokyo", chatgpt_status=200)

        OpenAIRegisterPayLinkWorker._PROXY_HEALTH_CACHE.clear()
        OpenAIRegisterPayLinkWorker._PROXY_HEALTH_INFLIGHT.clear()

        def run_one():
            w = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
            w.cache_register_proxy_health = True
            w.stop_event = None
            w.log = lambda _m: None
            w._prepare_fingerprint_for_proxy(proxy, "认证", check_stripe=False)

        threading_proxy = SimpleNamespace(Event=_CountingEvent, Lock=threading.Lock)
        with (
            patch("engines.register_worker_pkg.browser_context.threading", threading_proxy),
            patch("engines.register_worker.detect_proxy_health", side_effect=fake_detect),
        ):
            threads = [threading.Thread(target=run_one) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
                self.assertFalse(t.is_alive())

        self.assertEqual(call_count["n"], 1)
        self.assertEqual(len(waiter_threads), 3)

    def test_sanitize_storage_state_fixes_host_cookies_and_invalid_fields(self):
        raw = {
            "cookies": [
                {
                    "name": "__Host-next-auth.csrf-token",
                    "value": "abc",
                    "domain": ".chatgpt.com",
                    "path": "/api",
                    "expires": 0,
                    "httpOnly": True,
                    "secure": False,
                    "sameSite": "lax",
                    "partitionKey": "https://chatgpt.com",
                    "_crHasCrossSiteAncestor": False,
                },
                {
                    "name": "__Host-unified_session_manifest",
                    "value": "def",
                    "domain": ".chatgpt.com",
                    "path": "/",
                    "expires": 1800000000,
                    "httpOnly": True,
                    "secure": True,
                    "sameSite": "Lax",
                },
                {
                    "name": "__Secure-next-auth.session-token",
                    "value": "tok",
                    "domain": ".chatgpt.com",
                    "path": "no-leading-slash",
                    "expires": float("nan"),
                    "httpOnly": True,
                    "secure": False,
                    "sameSite": "None",
                },
                {
                    "name": "bad name with spaces",
                    "value": "x",
                    "domain": ".chatgpt.com",
                },
            ],
            "origins": [],
        }
        cleaned = OpenAIRegisterPayLinkWorker._sanitize_storage_state_for_playwright(raw)
        cookies = {c["name"]: c for c in cleaned["cookies"]}
        self.assertEqual(set(cookies.keys()), {
            "__Host-next-auth.csrf-token",
            "__Host-unified_session_manifest",
            "__Secure-next-auth.session-token",
        })
        c_csrf = cookies["__Host-next-auth.csrf-token"]
        self.assertEqual(c_csrf["domain"], "chatgpt.com")
        self.assertEqual(c_csrf["path"], "/")
        self.assertTrue(c_csrf["secure"])
        self.assertEqual(c_csrf["expires"], -1)
        self.assertEqual(c_csrf["sameSite"], "Lax")
        self.assertNotIn("partitionKey", c_csrf)
        self.assertNotIn("_crHasCrossSiteAncestor", c_csrf)

        self.assertEqual(cookies["__Host-unified_session_manifest"]["domain"], "auth.openai.com")
        c_sec = cookies["__Secure-next-auth.session-token"]
        self.assertTrue(c_sec["secure"])
        self.assertEqual(c_sec["path"], "/no-leading-slash")
        self.assertEqual(c_sec["expires"], -1)
        self.assertEqual(c_sec["sameSite"], "None")


if __name__ == "__main__":
    unittest.main()
