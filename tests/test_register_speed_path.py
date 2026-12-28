"""回归测试：注册链路的提速通道（Session 复用 / 活动页等待 / 浏览器并发上限）。"""
from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

from core.app_models import MailAccount
from adapters.proxy_core import ProxyConfig
from engines.register_worker import OpenAIRegisterPayLinkWorker, RegistrationReadinessError


def _worker() -> OpenAIRegisterPayLinkWorker:
    worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
    worker.account = MailAccount("fixture@example.test", "", "", "", "")
    worker.register_proxy = ProxyConfig()
    worker.payment_mode = ""
    worker.log_messages = []
    worker.log = worker.log_messages.append
    worker.stop_event = None
    worker._registration_stage = "initialized"
    worker._registration_network_evidence = {}
    worker._session_probe_cache = None
    worker._record_registration_stage = lambda stage, **metadata: None
    worker._registration_callback_source = lambda _page: "chatgpt_landing"
    return worker


class SessionProbeCacheTests(unittest.TestCase):
    def test_probe_reuses_cached_payload_inside_max_age(self):
        worker = _worker()
        calls = []

        def _evaluate(_js):
            calls.append(1)
            return {"accessToken": "TOKEN", "user": {"email": "fixture@example.test"}}

        page = SimpleNamespace(evaluate=_evaluate)
        self.assertTrue(worker._has_chatgpt_session(page))
        self.assertTrue(worker._has_chatgpt_session(page, max_age=5.0))
        self.assertEqual(len(calls), 1, "窗口内不应重复发 /api/auth/session 请求")
        token, payload = worker._cached_session_payload(max_age=5.0)
        self.assertEqual(token, "TOKEN")
        self.assertEqual(payload.get("user", {}).get("email"), "fixture@example.test")

    def test_cache_expires_and_negative_result_is_not_cached(self):
        worker = _worker()
        calls = []

        def _evaluate(_js):
            calls.append(1)
            return {"accessToken": ""}

        page = SimpleNamespace(evaluate=_evaluate)
        self.assertFalse(worker._has_chatgpt_session(page))
        self.assertFalse(worker._has_chatgpt_session(page, max_age=5.0))
        # 未登录结果不缓存，否则会在真正登录后继续判定失败
        self.assertEqual(len(calls), 2)
        self.assertEqual(worker._cached_session_payload(max_age=5.0), ("", {}))

        worker._session_probe_cache = (time.monotonic() - 10.0, True, {"accessToken": "OLD"})
        self.assertEqual(worker._cached_session_payload(max_age=5.0), ("", {}))


class SessionChannelTests(unittest.TestCase):
    def test_acquire_prefers_page_channel_over_requests(self):
        worker = _worker()
        worker._fetch_chatgpt_session_via_page = lambda _ctx: ("PAGE_TOKEN", {"accessToken": "PAGE_TOKEN"})
        worker._fetch_chatgpt_session_via_requests = lambda _ctx: (_ for _ in ()).throw(
            AssertionError("不应回退到 requests 直取")
        )
        self.assertEqual(
            worker._acquire_chatgpt_session(object()),
            ("PAGE_TOKEN", {"accessToken": "PAGE_TOKEN"}),
        )

    def test_acquire_falls_back_to_requests_when_page_channel_fails(self):
        worker = _worker()
        worker._fetch_chatgpt_session_via_page = lambda _ctx: (_ for _ in ()).throw(RuntimeError("no page"))
        worker._fetch_chatgpt_session_via_requests = lambda _ctx: ("REQ_TOKEN", {"accessToken": "REQ_TOKEN"})
        self.assertEqual(
            worker._acquire_chatgpt_session(object()),
            ("REQ_TOKEN", {"accessToken": "REQ_TOKEN"}),
        )

    def test_readiness_reuses_registration_probe_without_extra_request(self):
        worker = _worker()
        worker._session_probe_cache = (time.monotonic(), True, {"accessToken": "CACHED"})
        worker._fetch_chatgpt_session_via_page = lambda _ctx: (_ for _ in ()).throw(
            AssertionError("已有探测缓存时不应再取 Session")
        )
        worker._fetch_chatgpt_session_via_requests = lambda _ctx: (_ for _ in ()).throw(
            AssertionError("已有探测缓存时不应再取 Session")
        )
        worker._probe_registration_account = lambda _ctx, _token, *_a, **_kw: {
            "ready": True,
            "authoritative_path": "/backend-api/accounts/optimized/check",
            "status": 200,
            "attempt": 1,
            "responses": [],
        }
        page = SimpleNamespace(context=object())
        readiness = worker._finalize_registration_readiness(page)
        self.assertEqual(readiness["access_token"], "CACHED")
        self.assertTrue(readiness["readiness"]["ready"])


class ChatgptHostGateTests(unittest.TestCase):
    def test_only_probes_session_when_page_is_on_chatgpt_host(self):
        worker = _worker()
        calls = []
        worker._has_chatgpt_session = lambda page, **kw: calls.append(page.url) or True

        on_auth = SimpleNamespace(url="https://auth.openai.com/about-you?x=1")
        on_chatgpt = SimpleNamespace(url="https://chatgpt.com/")
        on_blank = SimpleNamespace(url="about:blank")

        self.assertFalse(worker._page_on_chatgpt(on_auth))
        self.assertTrue(worker._page_on_chatgpt(on_chatgpt))
        self.assertFalse(worker._page_on_chatgpt(on_blank))
        self.assertTrue(worker._page_on_chatgpt(SimpleNamespace(url="https://ab.chatgpt.com/x")))
        self.assertFalse(worker._page_on_chatgpt(SimpleNamespace()))
        self.assertEqual(calls, [])

    def test_unknown_page_url_probes_conservatively(self):
        worker = _worker()
        self.assertTrue(worker._should_probe_session(SimpleNamespace()))
        self.assertTrue(worker._should_probe_session(SimpleNamespace(url="")))
        self.assertTrue(worker._should_probe_session(SimpleNamespace(url="https://chatgpt.com/")))
        self.assertFalse(worker._should_probe_session(SimpleNamespace(url="https://auth.openai.com/about-you")))

    def test_session_probe_uses_relative_url_so_host_gate_is_required(self):
        worker = _worker()
        seen: dict[str, str] = {}

        def _evaluate(js):
            seen["js"] = js
            return {"accessToken": ""}

        worker._has_chatgpt_session(SimpleNamespace(evaluate=_evaluate))
        self.assertIn("/api/auth/session", seen["js"])
        self.assertNotIn("https://", seen["js"], "探测必须走相对路径，否则就不是当前页面同源会话")


class PromoContextWaitTests(unittest.TestCase):
    def test_returns_true_as_soon_as_promo_cookie_appears(self):
        worker = _worker()
        seen = {"count": 0}

        class _Context:
            def cookies(self):
                seen["count"] += 1
                if seen["count"] < 3:
                    return [{"name": "oai-did", "value": "x"}]
                return [{"name": "oai-promo-campaign", "value": "plus-1-month-free"}]

        page = SimpleNamespace(evaluate=lambda _js: {"cookies": "", "storage": []})
        self.assertTrue(worker._wait_for_promo_context(page, _Context(), 6.0))
        self.assertEqual(seen["count"], 3, "命中后应立即返回，不再继续等待")

    def test_storage_key_is_also_detected(self):
        worker = _worker()
        page = SimpleNamespace(
            evaluate=lambda _js: {"cookies": "", "storage": ["promoCampaignContext"]}
        )
        self.assertTrue(worker._wait_for_promo_context(page, SimpleNamespace(cookies=lambda: []), 2.0))

    def test_times_out_when_no_promo_context(self):
        worker = _worker()
        page = SimpleNamespace(evaluate=lambda _js: {"cookies": "", "storage": []})
        started = time.monotonic()
        self.assertFalse(worker._wait_for_promo_context(page, SimpleNamespace(cookies=lambda: []), 0.5))
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertFalse(worker._wait_for_promo_context(None, None, 0.0))


class BrowserConcurrencyLimitTests(unittest.TestCase):
    @staticmethod
    def _engine_module():
        # 受限运行环境（Python < 3.10）无法导入 engine 依赖链，直接跳过。
        import sys

        if sys.version_info < (3, 10):
            raise unittest.SkipTest("workbench.jobs.engine 依赖 dataclass(slots=True)")
        from workbench.jobs import engine as engine_module

        return engine_module

    def test_browser_limit_defaults_and_env_override(self):
        engine_module = self._engine_module()
        TaskEngine = engine_module.TaskEngine

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WORKBENCH_BROWSER_LIMIT", None)
            os.environ.pop("WORKBENCH_BROWSER_MAX_CONCURRENCY", None)
            self.assertEqual(TaskEngine._env_int("WORKBENCH_BROWSER_LIMIT", 6), 6)
        with patch.dict(os.environ, {"WORKBENCH_BROWSER_LIMIT": "5", "WORKBENCH_BROWSER_MAX_CONCURRENCY": "4"}):
            self.assertEqual(TaskEngine._env_int("WORKBENCH_BROWSER_LIMIT", 6), 5)
            self.assertEqual(TaskEngine._env_int("WORKBENCH_BROWSER_MAX_CONCURRENCY", 5), 4)
        with patch.dict(os.environ, {"WORKBENCH_BROWSER_LIMIT": "0", "WORKBENCH_BROWSER_MAX_CONCURRENCY": "abc"}):
            self.assertEqual(TaskEngine._env_int("WORKBENCH_BROWSER_LIMIT", 6), 6)
            self.assertEqual(TaskEngine._env_int("WORKBENCH_BROWSER_MAX_CONCURRENCY", 5), 5)

    def test_register_concurrency_cap_is_configurable(self):
        engine_module = self._engine_module()
        TaskEngine = engine_module.TaskEngine

        engine = TaskEngine.__new__(TaskEngine)
        engine.browser_limit = 6
        engine.browser_max_concurrency = 6
        captured: dict[str, object] = {}

        class _Tasks:
            def create_task(self, kind, emails, config=None):
                captured.update(config or {})
                return "task-fixture"

            def get_task_detail(self, task_id):
                return {"task_id": task_id, "kind": "register", "status": "queued"}

        engine.db = SimpleNamespace()
        engine.tasks = _Tasks()
        engine.bus = SimpleNamespace(publish=lambda *a, **k: None)
        engine._guard = engine_module.threading.Lock()
        engine._stop_events = {}
        engine._active_threads = {}
        engine._custom_handlers = {}

        with patch.object(engine_module.threading, "Thread") as thread_cls:
            thread_cls.return_value.start = lambda: None
            engine.submit_task(
                "register",
                [f"u{i}@example.test" for i in range(6)],
                config={"concurrency": 5},
            )
        self.assertEqual(captured.get("concurrency"), 5)


class _FakeProbePage:
    """最小化页面桩：记下 evaluate 收到的 spec，按路径返回预设响应。"""

    def __init__(self, url, responses):
        self.url = url
        self.responses = responses
        self.specs = []

    def evaluate(self, _js, spec):
        self.specs.append(spec)
        entry = self.responses.get(urlparse(spec["url"]).path, (404, None))
        status, payload = entry[0], entry[1]
        reason = entry[2] if len(entry) > 2 else ("ok" if status else "error")
        if status == "raise":
            raise RuntimeError("page channel down")
        return {"status": status, "payload": payload, "reason": reason}

    def requested_paths(self):
        return [urlparse(spec["url"]).path for spec in self.specs]


class _FakeProbeContext:
    def __init__(self, pages):
        self.pages = pages

    def cookies(self):
        return []


class _FakeRequestsResponse:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class RegistrationAccountProbeChannelTests(unittest.TestCase):
    PATH_1 = "/backend-api/accounts/optimized/check"
    PATH_2 = "/backend-api/accounts/check/v4-2023-04-27"

    def _run(self, context, page=None, page_responses=None, requests_responses=None):
        worker = _worker()
        chatgpt_page = None
        if page_responses is not None:
            chatgpt_page = _FakeProbePage("https://chatgpt.com/", page_responses)
        pages = [p for p in (page, chatgpt_page) if p is not None]
        ctx = _FakeProbeContext(pages) if context is None else context
        canned = requests_responses or {}
        with patch("engines.register_worker.CHATGPT_BASE_URL", "https://chatgpt.com"), patch(
            "requests.Session"
        ) as session_cls:
            session = session_cls.return_value
            session.get.side_effect = lambda url, **kw: _FakeRequestsResponse(
                *canned.get(urlparse(url).path, (500, None))
            )
            probe = worker._probe_registration_account(ctx, "TOKEN")
        return probe, session, chatgpt_page

    def test_probe_prefers_real_page_channel_over_requests(self):
        probe, session, page = self._run(
            context=None,
            page_responses={self.PATH_1: (200, {"accounts": {"a": 1}})},
        )
        self.assertEqual(probe["channel"], "page")
        self.assertEqual(probe["authoritative_path"], self.PATH_1)
        self.assertEqual(page.requested_paths(), [self.PATH_1])
        session.get.assert_not_called()
        # 入池闸门不再走 requests：这是本轮提速的核心断言
        self.assertEqual(probe["responses"][0]["channel"], "page")

    def test_probe_falls_back_to_requests_without_chatgpt_page(self):
        auth_page = _FakeProbePage("https://auth.openai.com/about-you", {})
        probe, session, _page = self._run(
            context=None,
            page=auth_page,
            requests_responses={self.PATH_1: (200, {"accounts": {"a": 1}})},
        )
        self.assertEqual(probe["channel"], "requests")
        self.assertEqual(auth_page.specs, [], "非 ChatGPT 主域页面不应被当成探针通道")
        session.get.assert_called_once()

    def test_probe_falls_back_to_requests_when_page_channel_raises(self):
        probe, session, page = self._run(
            context=None,
            page_responses={self.PATH_1: ("raise", None)},
            requests_responses={self.PATH_1: (200, {"accounts": {"a": 1}})},
        )
        self.assertEqual(probe["channel"], "requests")
        self.assertEqual(page.requested_paths(), [self.PATH_1])
        session.get.assert_called_once()

    def test_probe_continues_to_second_path_on_non_authoritative_status(self):
        probe, session, page = self._run(
            context=None,
            page_responses={self.PATH_1: (404, None), self.PATH_2: (200, {"accounts": {"a": 1}})},
        )
        self.assertEqual(probe["channel"], "page")
        self.assertEqual(probe["authoritative_path"], self.PATH_2)
        self.assertEqual(page.requested_paths(), [self.PATH_1, self.PATH_2])
        session.get.assert_not_called()

    def test_page_channel_js_is_self_bounded(self):
        worker = _worker()
        seen = {}

        def _evaluate(js, spec):
            seen["js"] = js
            seen["spec"] = spec
            return {"status": 0, "payload": None}

        worker._probe_get_via_page(SimpleNamespace(evaluate=_evaluate), "https://chatgpt.com/x", "Bearer T")
        js = seen["js"]
        # page.evaluate 没有自带超时：CDN 挂住时必须在 JS 侧自己 abort，否则入池闸门会卡死
        self.assertIn("AbortController", js)
        self.assertIn("setTimeout", js)
        self.assertIn("signal: controller.signal", js)
        self.assertEqual(seen["spec"]["timeoutMs"], worker.PROBE_PAGE_TIMEOUT_MS)

    def test_session_probe_js_is_self_bounded(self):
        worker = _worker()
        seen = []
        worker._has_chatgpt_session(SimpleNamespace(evaluate=lambda js: seen.append(js) or None))
        self.assertIn("AbortController", seen[0])
        self.assertIn("/api/auth/session", seen[0])

    def test_probe_ignores_non_json_page_payload(self):
        worker = _worker()
        page = _FakeProbePage("https://chatgpt.com/", {self.PATH_1: (200, "<html/>")})
        result = worker._probe_get_via_page(page, "https://chatgpt.com" + self.PATH_1, "")
        # 有真实 HTTP 状态就不是通道故障：让调用方按「非权威响应」处理，而不是重发 requests
        self.assertEqual(result.status, 200)
        self.assertEqual(result.reason, "ok")
        self.assertIsNone(result.payload)

    def test_probe_does_not_fall_back_to_requests_on_page_timeout(self):
        worker = _worker()
        page = _FakeProbePage("https://chatgpt.com/", {self.PATH_1: (0, None, "timeout")})
        result = worker._probe_get_via_page(page, "https://chatgpt.com" + self.PATH_1, "")
        # 页面内 fetch 是被自己的 AbortController 切断的：网络本来就慢，不能再叠一趟 requests
        self.assertEqual(result.reason, "timeout")
        self.assertEqual(result.status, 0)

        # 「压根没发出去」才是真通道故障，必须回退给 requests
        blocked = _FakeProbePage("https://chatgpt.com/", {self.PATH_1: (0, None, "error")})
        self.assertIsNone(worker._probe_get_via_page(blocked, "https://chatgpt.com" + self.PATH_1, ""))

    def test_page_timeout_keeps_page_channel_and_skips_requests(self):
        worker = _worker()
        worker._wait = lambda _seconds: None
        page = _FakeProbePage(
            "https://chatgpt.com/",
            {self.PATH_1: (0, None, "timeout"), self.PATH_2: (0, None, "timeout")},
        )
        ctx = _FakeProbeContext([page])
        with patch("engines.register_worker.CHATGPT_BASE_URL", "https://chatgpt.com"), patch(
            "requests.Session"
        ) as session_cls:
            with self.assertRaises(RegistrationReadinessError):
                worker._probe_registration_account(ctx, "TOKEN")
        session_cls.return_value.get.assert_not_called()
        self.assertEqual(page.requested_paths(), [self.PATH_1, self.PATH_2] * 3)

    def test_page_403_is_cross_checked_against_requests(self):
        # 页面通道被鉴权类拒统时，必须再用已知可用的 requests 核对一次，
        # 不能把「请求头/TLS 指纹差异」误判成入池失败。
        probe, session, page = self._run(
            context=None,
            page_responses={self.PATH_1: (403, None)},
            requests_responses={self.PATH_1: (200, {"accounts": {"a": 1}})},
        )
        self.assertEqual(probe["channel"], "page+requests")
        self.assertEqual(probe["status"], 200)
        session.get.assert_called_once()

    def test_both_channels_403_keeps_page_status_without_double_counting(self):
        worker = _worker()
        worker._wait = lambda _seconds: None
        page = _FakeProbePage(
            "https://chatgpt.com/",
            {self.PATH_1: (403, None), self.PATH_2: (403, None)},
        )
        ctx = _FakeProbeContext([page])
        with patch("engines.register_worker.CHATGPT_BASE_URL", "https://chatgpt.com"), patch(
            "requests.Session"
        ) as session_cls:
            session = session_cls.return_value
            session.get.return_value = _FakeRequestsResponse(403, {"detail": "forbidden"})
            with self.assertRaises(RegistrationReadinessError) as caught:
                worker._probe_registration_account(ctx, "TOKEN")
        self.assertIn("403", str(caught.exception))
        # 每条路径、每轮只多一次交叉核对
        self.assertEqual(session.get.call_count, 6)

    def test_page_origin_check_requires_exact_chatgpt_netloc(self):
        worker = _worker()
        with patch("engines.register_worker.CHATGPT_BASE_URL", "https://chatgpt.com"):
            self.assertTrue(worker._page_origin_matches_chatgpt(SimpleNamespace(url="https://chatgpt.com/")))
            self.assertFalse(
                worker._page_origin_matches_chatgpt(SimpleNamespace(url="https://ab.chatgpt.com/x"))
            )
            self.assertFalse(
                worker._page_origin_matches_chatgpt(SimpleNamespace(url="https://auth.openai.com/about-you"))
            )
            self.assertFalse(worker._page_origin_matches_chatgpt(SimpleNamespace(url="about:blank")))
            self.assertFalse(worker._page_origin_matches_chatgpt(SimpleNamespace()))

    def test_channel_key_survives_registration_stage_whitelist(self):
        worker = _worker()
        records = []
        worker._icloud_auth_capture_append = records.append
        OpenAIRegisterPayLinkWorker._record_registration_stage(
            worker, "account_probes_confirmed", status=200, probe_path=self.PATH_1,
            channel="page", not_whitelisted="dropped",
        )
        self.assertEqual(records[0]["channel"], "page")
        self.assertNotIn("not_whitelisted", records[0])


if __name__ == "__main__":
    unittest.main()

