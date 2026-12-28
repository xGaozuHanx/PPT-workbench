import json
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

from core.login_verification import LoginVerificationError, LoginVerificationObserver, MFAFormSubmissionError
from engines.register_worker import OpenAIRegisterPayLinkWorker


class MFABrowserFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        if not Path(cls.playwright.chromium.executable_path).is_file():
            cls.playwright.stop()
            raise unittest.SkipTest("Playwright Chromium is not installed")
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        self.worker.account = SimpleNamespace(email="fixture@example.test", openai_totp_secret="JBSWY3DPEHPK3PXP")
        self.worker.stop_event = threading.Event()
        self.worker.log = Mock()
        self.worker._wait = lambda _seconds: self.page.wait_for_timeout(10)

    def tearDown(self):
        self.context.close()

    def test_one_input_matching_seven_selectors_receives_the_full_code(self):
        self.page.set_content('''<h1>Authenticator app</h1><form>
            <input autocomplete="one-time-code" data-input-otp inputmode="numeric"
                   name="code" maxlength="6" placeholder="6 digit code">
            <button type="submit">Verify</button></form>
            <script>document.querySelector('form').onsubmit=e=>e.preventDefault()</script>''')
        self.assertEqual(len(self.worker._mfa_code_inputs(self.page)), 1)
        with patch("engines.register_worker.generate_totp", return_value=("123456", 20)):
            self.assertTrue(self.worker._submit_saved_totp_login_if_visible(self.page))
        self.assertEqual(self.page.locator("input").input_value(), "123456")

    def test_six_segmented_inputs_receive_one_digit_each_in_dom_order(self):
        inputs = "".join(f'<input data-input-otp inputmode="numeric" maxlength="1" name="digit-{i}">' for i in range(6))
        self.page.set_content(f'''<h1>Authenticator app</h1><form>{inputs}<button>Verify</button></form>
            <script>document.querySelector('form').onsubmit=e=>e.preventDefault()</script>''')
        self.assertEqual(len(self.worker._mfa_code_inputs(self.page)), 6)
        with patch("engines.register_worker.generate_totp", return_value=("654321", 20)):
            self.assertTrue(self.worker._submit_saved_totp_login_if_visible(self.page))
        self.assertEqual(self.page.locator("input").evaluate_all("els => els.map(el => el.value)"), list("654321"))

    def test_unsent_form_does_not_report_success(self):
        self.page.set_content('<h1>Authenticator app</h1><input name="code">')
        self.worker._submit_mfa_code_form = Mock(return_value=False)
        with patch("engines.register_worker.generate_totp", return_value=("123456", 20)):
            with self.assertRaises(MFAFormSubmissionError):
                self.worker._submit_saved_totp_login_if_visible(self.page)

    def test_email_code_field_is_not_filled_with_totp(self):
        self.page.set_content('<h1>Enter the code sent to your email</h1><input name="code">')
        with patch("engines.register_worker.generate_totp") as generate:
            self.assertFalse(self.worker._submit_saved_totp_login_if_visible(self.page))
        generate.assert_not_called()
        self.assertEqual(self.page.locator("input").input_value(), "")

    def test_password_pending_signal_uses_valid_javascript(self):
        self.page.set_content('<form><input type="password"><button type="submit" disabled>Continue</button></form>')
        self.assertTrue(self.worker._wait_password_submit_accepted(self.page, timeout=0.1))
        self.page.locator("button").evaluate("el => el.disabled = false")
        self.assertFalse(self.worker._wait_password_submit_accepted(self.page, timeout=0.05))
        self.page.locator("input").evaluate("el => el.remove()")
        self.assertTrue(self.worker._wait_password_submit_accepted(self.page, timeout=0.1))

    def test_real_browser_403_responses_stop_after_two_requests(self):
        """All URLs are fulfilled locally by Playwright; no internet or real account."""
        posts = []
        markup = '''<h1>Authenticator app</h1><form>
            <input autocomplete="one-time-code" data-input-otp inputmode="numeric"
                   name="code" maxlength="6" placeholder="6 digit code">
            <button type="submit">Verify</button></form>
            <script>document.querySelector('form').onsubmit=async e=>{
                e.preventDefault();
                await fetch('/api/accounts/mfa/verify', {method:'POST',
                    body:JSON.stringify({code:document.querySelector('input').value})});
            };</script>'''

        def route(request_route):
            request = request_route.request
            if request.method == "POST" and request.url.endswith("/api/accounts/mfa/verify"):
                posts.append(json.loads(request.post_data)["code"])
                request_route.fulfill(status=403, content_type="application/json", body='{"error":{"code":"invalid_mfa_code"}}')
            elif request.url == "https://auth.openai.com/mfa/challenge":
                request_route.fulfill(status=200, content_type="text/html", body=markup)
            else:
                request_route.abort()

        self.page.route("**/*", route)
        worker = self.worker
        worker._create_login_url_fast = lambda _context: "https://auth.openai.com/mfa/challenge"
        worker._detect_account_deactivated = lambda _page: ""
        worker._detect_route_error = lambda _page: ""
        worker._has_about_you_form = lambda _page: False
        worker._has_chatgpt_session = Mock(return_value=False)
        worker._select_saved_totp_method_if_visible = lambda _page: False
        clock = [1000.0]

        def wait(seconds):
            clock[0] += seconds
            self.page.wait_for_timeout(10)

        worker._wait = wait
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]), \
             patch("engines.register_worker.generate_totp", side_effect=[("123456", 20), ("654321", 20)]):
            with self.assertRaisesRegex(LoginVerificationError, "MFA.*2.*403.*invalid_mfa_code"):
                worker._login_existing_account(self.page, self.context)
        self.assertEqual(posts, ["123456", "654321"])
        worker._has_chatgpt_session.assert_not_called()

    def test_auto_submitting_control_is_not_clicked_again(self):
        requests = []
        markup = '''<h1>Authenticator app</h1><form><input name="code" maxlength="6">
            <button type="submit">Verify</button></form><script>
            document.querySelector('input').oninput=e=>{if(e.target.value.length===6)
                fetch('/api/accounts/mfa/verify',{method:'POST',body:'{}'});};
            document.querySelector('form').onsubmit=e=>e.preventDefault();</script>'''

        def route(request_route):
            if request_route.request.method == "POST":
                requests.append(True)
                request_route.fulfill(status=200, content_type="application/json", body="{}")
            else:
                request_route.fulfill(status=200, content_type="text/html", body=markup)

        self.page.route("**/*", route)
        self.page.goto("https://auth.openai.com/mfa/challenge")
        self.worker._submit_mfa_code_form = Mock()
        with LoginVerificationObserver(self.page) as observer:
            self.worker._login_verification = observer
            observer.begin("mfa")
            with patch("engines.register_worker.generate_totp", return_value=("123456", 20)):
                self.assertTrue(self.worker._submit_saved_totp_login_if_visible(self.page))
        self.assertEqual(len(requests), 1)
        self.worker._submit_mfa_code_form.assert_not_called()


if __name__ == "__main__":
    unittest.main()
