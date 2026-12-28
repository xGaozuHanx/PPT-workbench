"""回归测试：邮箱 OTP 防重复提交（杜绝 409 连打）与 about-you create_account 真实诊断上报。"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.app_models import MailAccount
from engines.register_worker import OpenAIRegisterPayLinkWorker, _redact_auth_diagnostic_text


class _FakePage:
    """支持事件监听 (on / remove_listener) 与伪时钟推进的最小 Playwright Page mock。"""

    def __init__(self, url: str, clock: list[float], body_text: str = ""):
        self.url = url
        self._clock = clock
        self._body_text = body_text
        self._listeners: dict[str, list] = {}
        self.on_tick = None

    def on(self, event: str, cb):
        self._listeners.setdefault(event, []).append(cb)

    def remove_listener(self, event: str, cb):
        items = self._listeners.get(event) or []
        if cb in items:
            items.remove(cb)

    def emit(self, event: str, payload):
        for cb in list(self._listeners.get(event) or []):
            cb(payload)

    def is_closed(self) -> bool:
        return False

    def inner_text(self, _selector: str) -> str:
        return self._body_text or "Enter code"

    def locator(self, _selector: str):
        body = self._body_text
        return SimpleNamespace(inner_text=lambda timeout=1000: body)

    def wait_for_timeout(self, ms: int):
        self._clock[0] += ms / 1000.0
        if callable(self.on_tick):
            self.on_tick(self._clock[0])


def _make_worker() -> OpenAIRegisterPayLinkWorker:
    worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
    worker.account = MailAccount("test@icloud.com", "", "", "", "")
    worker.stop_event = None
    worker.login_only = False
    worker.low_traffic_api = False
    worker._otp_timestamp_grace_seconds = 30.0
    worker._session_probe_cache = None
    worker._registration_profile = ("Adam Green", "1999-06-27")
    worker.log_messages = []
    worker.log = worker.log_messages.append
    return worker


class OtpDuplicateSubmissionGuardTests(unittest.TestCase):
    def test_native_otp_200_with_slow_redirect_does_not_fallback_to_api(self):
        clock = [1000.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/email-verification", clock)
        req = SimpleNamespace(method="POST", url="https://auth.openai.com/api/accounts/email-otp/validate")
        resp = SimpleNamespace(request=req, status=200, json=lambda: {"continue_url": "/about-you"})

        worker.otp_reader = SimpleNamespace(wait_for_code=lambda *_a, **_kw: "985814")
        worker._visible_inputs = lambda _p, _s: [object()]
        worker._fill_first_visible = lambda _p, _s, _code: True
        worker._validate_email_code_api = Mock(side_effect=AssertionError("原生 200 后绝不应补发接口验证"))

        def click_continue(_p):
            page.emit("request", req)
            page.emit("response", resp)

        # 模拟代理/Sentinel 导致离开 email-verification 耗时 7 秒（超过旧的 4 秒阈值）
        def tick(now: float):
            if now >= 1007.0:
                page.url = "https://auth.openai.com/about-you?auth_page=ok"

        page.on_tick = tick
        worker._click_continue = Mock(side_effect=click_continue)
        worker._wait = lambda sec: clock.__setitem__(0, clock[0] + sec)

        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            result = worker._submit_email_code(page, 0.0)

        self.assertTrue(result)
        worker._click_continue.assert_called_once()
        worker._validate_email_code_api.assert_not_called()
        self.assertTrue(any("HTTP 200" in m for m in worker.log_messages))
        # 确保监听器已清理，不泄漏
        self.assertEqual(page._listeners.get("response"), [])

    def test_native_otp_inflight_over_8s_waits_without_duplicate_api_call(self):
        clock = [2000.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/email-verification", clock)
        req = SimpleNamespace(method="POST", url="https://auth.openai.com/api/accounts/email-otp/validate")
        resp = SimpleNamespace(request=req, status=200, json=lambda: {})

        worker.otp_reader = SimpleNamespace(wait_for_code=lambda *_a, **_kw: "446039")
        worker._visible_inputs = lambda _p, _s: [object()]
        worker._fill_first_visible = lambda _p, _s, _code: True
        worker._validate_email_code_api = Mock(side_effect=AssertionError("请求仍在途时不应对同一个码补发请求"))
        worker._click_continue = Mock(side_effect=lambda _p: page.emit("request", req))
        worker._wait = lambda sec: clock.__setitem__(0, clock[0] + sec)

        emitted = {"done": False}

        def tick(now: float):
            if not emitted["done"] and now >= 2011.0:
                emitted["done"] = True
                page.emit("response", resp)
            if now >= 2012.0:
                page.url = "https://auth.openai.com/about-you?auth_page=late"

        page.on_tick = tick
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            self.assertTrue(worker._submit_email_code(page, 0.0))

        worker._validate_email_code_api.assert_not_called()

    def test_sentinel_inflight_prevents_premature_otp_api_race(self):
        """复现真实抓包：点击 Continue 后前端先跑 10s Sentinel（frame.html + req）才发 email-otp/validate，绝不能抢发接口双打。"""
        clock = [2500.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/email-verification", clock)
        frame_req = SimpleNamespace(method="GET", url="https://sentinel.openai.com/backend-api/sentinel/frame.html")
        frame_resp = SimpleNamespace(request=frame_req, status=200)
        sent_req = SimpleNamespace(method="POST", url="https://sentinel.openai.com/backend-api/sentinel/req")
        sent_resp = SimpleNamespace(request=sent_req, status=200)
        otp_req = SimpleNamespace(method="POST", url="https://auth.openai.com/api/accounts/email-otp/validate")
        otp_resp = SimpleNamespace(request=otp_req, status=200, json=lambda: {"continue_url": "/about-you"})

        worker.otp_reader = SimpleNamespace(wait_for_code=lambda *_a, **_kw: "741908")
        worker._visible_inputs = lambda _p, _s: [object()]
        worker._fill_first_visible = lambda _p, _s, _code: True
        worker._validate_email_code_api = Mock(side_effect=AssertionError("Sentinel 正在运行时绝不应抢发接口导致 409 invalid_state"))
        worker._click_continue = Mock(side_effect=lambda _p: page.emit("request", frame_req))
        worker._wait = lambda sec: clock.__setitem__(0, clock[0] + sec)

        state = {"frame_done": False, "sent_started": False, "sent_done": False, "otp_sent": False, "otp_done": False}

        def tick(now: float):
            if not state["frame_done"] and now >= 2505.2:
                state["frame_done"] = True
                page.emit("response", frame_resp)
            if not state["sent_started"] and now >= 2508.2:
                state["sent_started"] = True
                page.emit("request", sent_req)
            if not state["sent_done"] and now >= 2513.5:
                state["sent_done"] = True
                page.emit("response", sent_resp)
            if not state["otp_sent"] and now >= 2514.0:
                state["otp_sent"] = True
                page.emit("request", otp_req)
            if not state["otp_done"] and now >= 2515.0:
                state["otp_done"] = True
                page.emit("response", otp_resp)
            if now >= 2515.5:
                page.url = "https://auth.openai.com/about-you?auth_page=clean"

        page.on_tick = tick
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            self.assertTrue(worker._submit_email_code(page, 0.0))

        worker._validate_email_code_api.assert_not_called()
        self.assertTrue(any("HTTP 200" in m for m in worker.log_messages))

    def test_auto_submit_on_fill_skips_redundant_continue_click(self):
        clock = [3000.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/email-verification", clock)
        req = SimpleNamespace(method="POST", url="https://auth.openai.com/api/accounts/email-otp/validate")
        resp = SimpleNamespace(request=req, status=200, json=lambda: {})

        worker.otp_reader = SimpleNamespace(wait_for_code=lambda *_a, **_kw: "388469")
        worker._visible_inputs = lambda _p, _s: [object()]
        worker._click_continue = Mock()
        worker._validate_email_code_api = Mock()
        worker._wait = lambda sec: clock.__setitem__(0, clock[0] + sec)

        def fill_auto_submits(_p, _s, _code):
            page.emit("request", req)
            page.emit("response", resp)
            return True

        worker._fill_first_visible = fill_auto_submits
        page.on_tick = lambda now: setattr(page, "url", "https://auth.openai.com/about-you") if now >= 3001.0 else None

        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            self.assertTrue(worker._submit_email_code(page, 0.0))

        worker._click_continue.assert_not_called()
        worker._validate_email_code_api.assert_not_called()

    def test_native_otp_409_or_400_skips_api_fallback(self):
        for status_code in (409, 400):
            with self.subTest(status_code=status_code):
                clock = [4000.0]
                worker = _make_worker()
                page = _FakePage("https://auth.openai.com/email-verification", clock)
                req = SimpleNamespace(method="POST", url="https://auth.openai.com/api/accounts/email-otp/validate")
                resp = SimpleNamespace(
                    request=req,
                    status=status_code,
                    json=lambda: {"error": {"code": "invalid_state", "message": "already consumed"}},
                )

                worker.otp_reader = SimpleNamespace(wait_for_code=lambda *_a, **_kw: "112233")
                worker._visible_inputs = lambda _p, _s: [object()]
                worker._fill_first_visible = lambda _p, _s, _code: True
                worker._validate_email_code_api = Mock(side_effect=AssertionError("409/400 不应触发接口重放"))
                worker._click_continue = Mock(side_effect=lambda _p: (page.emit("request", req), page.emit("response", resp)))
                worker._wait = lambda sec: clock.__setitem__(0, clock[0] + sec)
                page.on_tick = lambda now: setattr(page, "url", "https://auth.openai.com/about-you") if now >= 4001.0 else None

                with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
                    worker._submit_email_code(page, 0.0)

                worker._validate_email_code_api.assert_not_called()

    def test_no_native_request_falls_back_to_api_once(self):
        clock = [5000.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/email-verification", clock)

        worker.otp_reader = SimpleNamespace(wait_for_code=lambda *_a, **_kw: "654321")
        worker._visible_inputs = lambda _p, _s: [object()]
        worker._fill_first_visible = lambda _p, _s, _code: True
        worker._click_continue = Mock()  # 未触发任何原生请求
        worker._wait = lambda sec: clock.__setitem__(0, clock[0] + sec)

        def api_fallback(_p, _code):
            page.url = "https://auth.openai.com/about-you"
            return {"continue_url": "/about-you"}

        worker._validate_email_code_api = Mock(side_effect=api_fallback)

        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            self.assertTrue(worker._submit_email_code(page, 0.0))

        worker._validate_email_code_api.assert_called_once_with(page, "654321")

    def test_validate_email_code_api_stops_immediately_on_409_and_400(self):
        for status_code in (409, 400, 401):
            with self.subTest(status_code=status_code):
                worker = _make_worker()
                worker._wait = Mock()
                calls = []

                def fake_eval(_js, _arg):
                    calls.append(1)
                    return {
                        "ok": False,
                        "status": status_code,
                        "text": '{"error":{"code":"invalid_state"}}',
                        "data": {"error": {"code": "invalid_state"}},
                    }

                page = SimpleNamespace(evaluate=fake_eval)
                with self.assertRaisesRegex(RuntimeError, f"HTTP {status_code}"):
                    worker._validate_email_code_api(page, "123456")
                self.assertEqual(len(calls), 1, f"HTTP {status_code} 不应重试 3 次")
                worker._wait.assert_not_called()

    def test_validate_email_code_api_retries_transient_502_then_succeeds(self):
        worker = _make_worker()
        worker._wait = Mock()
        responses = iter([
            {"ok": False, "status": 502, "text": "Bad Gateway", "data": None},
            {"ok": True, "status": 200, "text": "{}", "data": {"continue_url": ""}},
        ])
        page = SimpleNamespace(evaluate=lambda _js, _arg: next(responses))
        data = worker._validate_email_code_api(page, "123456")
        self.assertEqual(data, {"continue_url": ""})
        worker._wait.assert_called_once_with(2)


class AboutYouDiagnosticsTests(unittest.TestCase):
    def test_create_account_409_fails_fast_with_real_http_status_and_error_code(self):
        clock = [6000.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/about-you?auth_page=xyz", clock, body_text="")
        req = SimpleNamespace(method="POST", url="https://auth.openai.com/api/accounts/create_account")
        resp = SimpleNamespace(
            request=req,
            status=409,
            json=lambda: {
                "error": {
                    "code": "user_already_exists",
                    "message": "Account for test@icloud.com already exists",
                }
            },
        )

        worker._wait_for_about_you_inputs = lambda _p: None
        worker._fill_about_you_inputs = lambda *_a: None
        worker._about_you_current_values_ok = lambda _p: True
        worker._has_about_you_form = lambda _p: True
        worker._about_you_form_values = lambda _p: ["Adam Green", "27"]
        worker._focus_about_you_submit_or_body = lambda _p: None
        worker._has_chatgpt_session = Mock(side_effect=AssertionError("停留在 auth.openai.com 时不应探测 /api/auth/session"))
        worker._click_finish_creating_account = Mock(
            side_effect=lambda _p: (page.emit("request", req), page.emit("response", resp), True)[2]
        )

        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]), \
             patch("engines.register_worker.time.sleep", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                worker._fill_about_you(page)

        err_msg = str(ctx.exception)
        self.assertIn("create_account", err_msg)
        self.assertIn("HTTP 409", err_msg)
        self.assertIn("user_already_exists", err_msg)
        self.assertNotIn("test@icloud.com", err_msg, "诊断信息必须脱敏邮箱")
        self.assertNotIn("未找到“完成帐户创建”按钮", err_msg, "已点击并拿到 409 时不应报假找不到按钮错误")
        self.assertLess(clock[0] - 6000.0, 3.0, "收到明确 409 后应快速失败，不应空等 25 秒")
        worker._has_chatgpt_session.assert_not_called()

    def test_missing_submit_button_still_reports_button_not_found(self):
        clock = [7000.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/about-you", clock, body_text="")

        worker._wait_for_about_you_inputs = lambda _p: None
        worker._fill_about_you_inputs = lambda *_a: None
        worker._about_you_current_values_ok = lambda _p: True
        worker._has_about_you_form = lambda _p: True
        worker._about_you_form_values = lambda _p: ["Adam Green", "27"]
        worker._focus_about_you_submit_or_body = lambda _p: None
        worker._click_finish_creating_account = Mock(return_value=False)
        worker._click_continue = Mock(return_value=False)

        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]), \
             patch("engines.register_worker.time.sleep", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "未找到“完成帐户创建”按钮"):
                worker._fill_about_you(page)

    def test_about_you_timeout_reports_create_account_status(self):
        clock = [8000.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/about-you", clock, body_text="")

        worker._wait_for_about_you_inputs = lambda _p: None
        worker._fill_about_you_inputs = lambda *_a: None
        worker._about_you_current_values_ok = lambda _p: True
        worker._has_about_you_form = lambda _p: True
        worker._about_you_form_values = lambda _p: ["Adam Green", "27"]
        worker._focus_about_you_submit_or_body = lambda _p: None
        worker._has_chatgpt_session = Mock(side_effect=AssertionError("auth.openai.com 不应探测 session"))
        worker._click_finish_creating_account = Mock(return_value=True)

        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]), \
             patch("engines.register_worker.time.sleep", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "25s.*create_account"):
                worker._fill_about_you(page)

        worker._has_chatgpt_session.assert_not_called()

    def test_redact_preserves_snake_case_error_code_and_hides_secrets(self):
        raw = "user alice@icloud.com failed with email_verification_session_state_invalid token=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9abcd1234"
        redacted = _redact_auth_diagnostic_text(raw, limit=200)
        self.assertIn("<email>", redacted)
        self.assertNotIn("alice@icloud.com", redacted)
        self.assertIn("email_verification_session_state_invalid", redacted)
        self.assertNotIn("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9abcd1234", redacted)

    def test_create_account_200_extends_callback_wait_past_25s_and_succeeds(self):
        clock = [9000.0]
        worker = _make_worker()
        page = _FakePage("https://auth.openai.com/about-you?auth_page=slowcb", clock, body_text="")
        req = SimpleNamespace(method="POST", url="https://auth.openai.com/api/accounts/create_account")
        resp = SimpleNamespace(request=req, status=200, json=lambda: {"continue_url": "https://chatgpt.com/api/auth/callback/openai"})

        worker._wait_for_about_you_inputs = lambda _p: None
        worker._fill_about_you_inputs = lambda *_a: None
        worker._about_you_current_values_ok = lambda _p: True
        worker._has_about_you_form = lambda _p: True
        worker._about_you_form_values = lambda _p: ["Ethan Baker", "25"]
        worker._focus_about_you_submit_or_body = lambda _p: None
        worker._has_chatgpt_session = Mock(side_effect=AssertionError("auth.openai.com 不应探测 session"))

        emitted = {"sent": False}

        def click_submit(_p):
            page.emit("request", req)
            return True

        def tick(now: float):
            if not emitted["sent"] and now >= 9003.0:
                emitted["sent"] = True
                page.emit("response", resp)
            # 模拟 digests_hose8l：create_account 200 后，callback 在第 35 秒才完成跳转
            if now >= 9035.0:
                page.url = "https://chatgpt.com/"

        page.on_tick = tick
        worker._click_finish_creating_account = Mock(side_effect=click_submit)

        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]), \
             patch("engines.register_worker.time.sleep", return_value=None):
            worker._fill_about_you(page)

        self.assertTrue(any("延长回调跳转等待" in m for m in worker.log_messages))
        self.assertGreaterEqual(clock[0] - 9000.0, 35.0)
        worker._has_chatgpt_session.assert_not_called()

    def test_is_blank_auth_shell_distinguishes_dead_blank_page_from_cloudflare(self):
        self.assertTrue(
            OpenAIRegisterPayLinkWorker._is_blank_auth_shell(
                "url=https://auth.openai.com/create-account?auth_page=abc title= buttons=[] inputs=[]",
                "",
            )
        )
        self.assertTrue(
            OpenAIRegisterPayLinkWorker._is_blank_auth_shell(
                "url=https://auth.openai.com/create-account title=502 buttons=[] inputs=[]",
                "502 Bad Gateway",
            )
        )
        self.assertFalse(
            OpenAIRegisterPayLinkWorker._is_blank_auth_shell(
                "url=https://auth.openai.com/create-account title=Just a moment... buttons=[] inputs=[]",
                "Verify you are human",
            )
        )
        self.assertFalse(
            OpenAIRegisterPayLinkWorker._is_blank_auth_shell(
                "url=https://auth.openai.com/create-account title=ChatGPT buttons=['Continue'] inputs=['email']",
                "Sign up",
            )
        )

    def test_empty_signup_promo_campaign_stays_empty_for_fast_path(self):
        from adapters.proxy_core import ProxyConfig

        w_empty = OpenAIRegisterPayLinkWorker(
            MailAccount("fast@icloud.com", "", "", "", ""),
            "无卡长链接 DE/EUR",
            True,
            ProxyConfig(),
            ProxyConfig(),
            lambda _m: None,
            signup_promo_campaign="",
        )
        self.assertEqual(w_empty.signup_promo_campaign, "")

        w_explicit = OpenAIRegisterPayLinkWorker(
            MailAccount("promo@icloud.com", "", "", "", ""),
            "无卡长链接 DE/EUR",
            True,
            ProxyConfig(),
            ProxyConfig(),
            lambda _m: None,
            signup_promo_campaign="plus-1-month-free",
        )
        self.assertEqual(w_explicit.signup_promo_campaign, "plus-1-month-free")

    def test_birth_date_fills_react_aria_segments_instead_of_stuffing_date_into_year_box(self):
        worker = _make_worker()
        typed_segments: list[str] = []
        state = {"name": "", "y": "", "m": "", "d": ""}

        def fake_fill_seg(_page, selectors, digits: str) -> bool:
            typed_segments.append(digits)
            if any("year" in s for s in selectors):
                state["y"] = digits
            elif any("month" in s for s in selectors):
                state["m"] = digits
            elif any("day" in s for s in selectors):
                state["d"] = digits
            return True

        worker._about_you_second_field_context = lambda _p: "生年月日 YYYY/MM/DD"
        worker._fill_date_segment_element = fake_fill_seg
        worker._visible_input_values = lambda _p: [state["name"]]
        worker._about_you_date_segment_values = lambda _p: [state["y"], state["m"], state["d"]]
        worker._focus_about_you_submit_or_body = lambda _p: None

        def fake_kb_fill(_p, idx, val):
            if idx == 0:
                state["name"] = val
                return val
            raise AssertionError(f"不应把整串日期 {val!r} 强填到 index={idx}（年份格）")

        worker._fill_visible_input_by_keyboard = fake_kb_fill

        with patch("engines.register_worker.time.sleep", return_value=None):
            worker._fill_about_you_inputs(object(), "Noah Wilson", "1998-04-15", "1998", 28)

        self.assertEqual(typed_segments, ["1998", "04", "15"])
        self.assertEqual(state, {"name": "Noah Wilson", "y": "1998", "m": "04", "d": "15"})

    def test_birth_date_switches_to_age_mode_when_segments_not_present(self):
        worker = _make_worker()
        mode = {"current": "birth_date"}
        filled: list[tuple[int, str]] = []

        worker._about_you_second_field_context = lambda _p: (
            "年齢" if mode["current"] == "age" else "生年月日 年齢を使用する"
        )
        worker._fill_about_you_birth_date_components_if_present = lambda *_a: []
        worker._switch_about_you_to_age_mode = lambda _p: (mode.__setitem__("current", "age") or True)
        worker._fill_visible_input_by_keyboard = lambda _p, idx, val: filled.append((idx, val)) or val
        worker._about_you_form_values = lambda _p: ["Chloe Wilson", "28"]
        worker._focus_about_you_submit_or_body = lambda _p: None

        with patch("engines.register_worker.time.sleep", return_value=None):
            worker._fill_about_you_inputs(object(), "Chloe Wilson", "1998-10-17", "1998", 28)

        self.assertEqual(filled, [(0, "Chloe Wilson"), (1, "28")])


if __name__ == "__main__":
    unittest.main()
