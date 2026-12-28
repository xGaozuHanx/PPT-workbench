import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.login_verification import LoginVerificationError, LoginVerificationObserver, MFAFormSubmissionError
from engines.register_worker import OpenAIRegisterPayLinkWorker


class LoginVerificationTests(unittest.TestCase):
    def fixture(self, phase="mfa"):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.account = SimpleNamespace(email="fixture@example.test", openai_totp_secret="JBSWY3DPEHPK3PXP")
        worker.stop_event = threading.Event()
        worker.log = Mock()
        worker._create_login_url_fast = lambda _context: "https://auth.openai.com/" + phase
        worker._detect_account_deactivated = lambda _page: ""
        worker._detect_route_error = lambda _page: ""
        worker._has_chatgpt_session = Mock(return_value=True)
        worker._has_about_you_form = lambda _page: False
        worker._select_saved_totp_method_if_visible = lambda _page: False
        worker._has_visible_password = lambda _page: phase == "password"
        worker._switch_to_saved_password_login_if_visible = lambda _page: False
        worker._has_otp_input = lambda _page: False
        worker._fill_email_if_visible = lambda _page: False
        worker._click_auth_entry_if_visible = lambda _page: False
        worker._auth_page_debug_summary = lambda _page: "fixture"
        worker._security_page_text = lambda _page: "Authenticator app" if phase == "mfa" else "Password"
        worker._submit_saved_totp_login_if_visible = Mock(return_value=False)
        worker._wait_password_submit_accepted = lambda *_args, **_kwargs: True
        clock = [1000.0]
        worker._wait = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        page = SimpleNamespace(url="https://auth.openai.com/" + phase, goto=Mock())
        return worker, page, clock

    def test_two_mfa_403_responses_stop_without_third_submission(self):
        worker, page, clock = self.fixture()
        times = []

        def submit(_page):
            times.append(clock[0])
            worker._login_verification.outcomes["mfa"] = 403
            return True

        worker._submit_saved_totp_login_if_visible = submit
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(LoginVerificationError, "MFA.*2.*403"):
                worker._login_existing_account(page, object())
        self.assertEqual(len(times), 2)
        self.assertGreater(int(times[1] // 30), int(times[0] // 30))
        self.assertLess(clock[0] - 1000, 35)
        worker._has_chatgpt_session.assert_not_called()

    def test_mfa_200_waits_for_navigation_without_resubmitting(self):
        worker, page, clock = self.fixture()

        def submit(_page):
            worker._login_verification.outcomes["mfa"] = 200
            return True

        worker._submit_saved_totp_login_if_visible = Mock(side_effect=submit)
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(LoginVerificationError, "成功状态.*跳转"):
                worker._login_existing_account(page)
        self.assertEqual(worker._submit_saved_totp_login_if_visible.call_count, 1)

    def test_mfa_no_response_is_bounded_to_two_attempts(self):
        worker, page, clock = self.fixture()
        worker._submit_saved_totp_login_if_visible = Mock(return_value=True)
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(LoginVerificationError, "MFA.*2"):
                worker._login_existing_account(page)
        self.assertEqual(worker._submit_saved_totp_login_if_visible.call_count, 2)
        self.assertLess(clock[0] - 1000, 65)

    def test_two_failed_mfa_form_submissions_stop(self):
        worker, page, clock = self.fixture()
        worker._submit_saved_totp_login_if_visible = Mock(side_effect=MFAFormSubmissionError("fixture"))
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(LoginVerificationError, "MFA 表单.*2"):
                worker._login_existing_account(page)
        self.assertEqual(worker._submit_saved_totp_login_if_visible.call_count, 2)

    def test_mfa_page_without_inputs_stops_without_password_or_email_fallback(self):
        worker, page, clock = self.fixture()
        worker._fill_password_step = Mock()
        worker._submit_email_code = Mock()
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(LoginVerificationError, "30 秒.*输入框"):
                worker._login_existing_account(page)
        self.assertLess(clock[0] - 1000, 35)
        worker._fill_password_step.assert_not_called()
        worker._submit_email_code.assert_not_called()

    def test_failed_password_fill_is_not_reported_as_submitted(self):
        worker, page, _ = self.fixture("password")
        worker.account.openai_password = "FixturePassword123!"
        worker._visible_inputs = Mock(return_value=[object()])
        worker._force_fill_locator = Mock(return_value=False)
        worker._click_continue = Mock()
        self.assertFalse(worker._fill_password_step(page))
        worker._click_continue.assert_not_called()

    def test_delayed_success_does_not_trigger_a_second_mfa_submission(self):
        worker, page, clock = self.fixture()
        worker._submit_saved_totp_login_if_visible = Mock(return_value=True)

        def wait(seconds):
            clock[0] += seconds
            if clock[0] >= 1008:
                page.url = "https://chatgpt.com/"

        worker._wait = wait
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            worker._login_existing_account(page)
        self.assertEqual(worker._submit_saved_totp_login_if_visible.call_count, 1)

    def test_password_submissions_are_bounded_to_two_even_when_url_changes(self):
        worker, page, clock = self.fixture("password")

        def submit(_page):
            worker._login_verification.outcomes["password"] = 401
            page.url += "?retry=1"
            return True

        worker._fill_password_step = Mock(side_effect=submit)
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(LoginVerificationError, "密码.*2"):
                worker._login_existing_account(page)
        self.assertEqual(worker._fill_password_step.call_count, 2)

    def test_password_200_is_not_submitted_again_while_waiting(self):
        worker, page, clock = self.fixture("password")

        def submit(_page):
            worker._login_verification.outcomes["password"] = 200
            return True

        worker._fill_password_step = Mock(side_effect=submit)
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(LoginVerificationError, "密码接口.*成功状态"):
                worker._login_existing_account(page)
        worker._fill_password_step.assert_called_once()

    def test_login_failure_is_not_swallowed_by_session_recovery(self):
        for entry in ("run", "run_auth_only"):
            with self.subTest(entry=entry):
                worker, _, _ = self.fixture()
                worker.login_only = True
                worker.otp_reader = None
                worker.register_proxy = SimpleNamespace(dynamic_proxy="")
                context, browser = Mock(), Mock()
                worker._start_auth_session = lambda *_args: (context, browser)
                worker._log_browser_proxy_status = Mock()
                worker._log_traffic_summary = Mock()
                worker._close_browser = Mock()
                worker._login_existing_account = Mock(side_effect=LoginVerificationError("MFA 已尝试 2 次"))
                worker._extract_session_info = Mock()
                with patch("engines.register_worker.sync_playwright", return_value=nullcontext(object())):
                    with self.assertRaises(LoginVerificationError):
                        getattr(worker, entry)()
                worker._extract_session_info.assert_not_called()
                worker._close_browser.assert_any_call(context, browser)

    def test_observer_ignores_late_previous_attempt_and_other_origins(self):
        page = Mock()
        observer = LoginVerificationObserver(page)
        with observer:
            observer.begin("mfa")
            old = Mock(url="https://auth.openai.com/api/accounts/mfa/verify", method="POST")
            observer._on_request(old)
            observer.begin("mfa")
            observer._on_response(SimpleNamespace(request=old, status=403))
            self.assertIsNone(observer.outcome("mfa"))
            unrelated = Mock(url="https://example.test/api/accounts/mfa/verify", method="POST")
            observer._on_request(unrelated)
            observer._on_response(SimpleNamespace(request=unrelated, status=403))
            self.assertIsNone(observer.outcome("mfa"))
        self.assertEqual(page.remove_listener.call_count, 3)


if __name__ == "__main__":
    unittest.main()
