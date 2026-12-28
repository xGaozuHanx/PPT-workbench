import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

from core.login_verification import LoginVerificationObserver
from engines.register_worker import OpenAIRegisterPayLinkWorker


class WebLoginSpeedTests(unittest.TestCase):
    def test_successful_web_callback_requires_exact_origin_and_clean_app_redirect(self):
        for url, status, location, accepted in (
            ("https://chatgpt.com/api/auth/callback/openai?code=fixture", 302, "/", True),
            ("https://chatgpt.com/api/auth/callback/openai", 302, "https://chatgpt.com/", True),
            ("https://chatgpt.com/api/auth/callback/openai", 403, "/", False),
            ("https://chatgpt.com/api/auth/callback/openai", 302, "", False),
            ("https://chatgpt.com/api/auth/callback/openai", 302, "/auth/login", False),
            ("https://chatgpt.com/api/auth/callback/openai", 302, "/?error=fixture", False),
            ("https://chatgpt.com/api/auth/callback/openai", 302, "https://example.test/", False),
            ("https://example.test/api/auth/callback/openai", 302, "/", False),
        ):
            with self.subTest(url=url, status=status, location=location):
                observer = LoginVerificationObserver(Mock())
                response = SimpleNamespace(url=url, status=status, headers={"location": location}, request=object(), json=Mock())
                observer._on_response(response)
                self.assertEqual(observer.web_callback_confirmed, accepted)
                response.json.assert_not_called()

    def test_open_app_reuses_existing_document(self):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        for url in ("https://chatgpt.com/", "https://chatgpt.com/c/fixture"):
            with self.subTest(url=url):
                page = SimpleNamespace(url=url, goto=Mock(), wait_for_load_state=Mock())
                worker._open_web_login_page(page)
                page.goto.assert_not_called()
                page.wait_for_load_state.assert_called_once_with("domcontentloaded", timeout=60000)

    def test_callback_and_auth_urls_are_not_mistaken_for_app_documents(self):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        for url in ("https://chatgpt.com/api/auth/callback/openai", "https://chatgpt.com/auth/login_with", "https://auth.openai.com/mfa"):
            with self.subTest(url=url):
                page = SimpleNamespace(url=url, goto=Mock(), wait_for_load_state=Mock())
                worker._open_web_login_page(page)
                page.goto.assert_called_once_with("https://chatgpt.com", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_load_state.assert_not_called()

    def test_web_login_does_not_enter_registration_when_form_text_is_transient(self):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.account = SimpleNamespace(email="fixture@example.test")
        worker.stop_event = threading.Event()
        worker.log = Mock()
        worker._interactive_web_login = True
        worker._create_login_url_fast = lambda _context: "https://auth.openai.com/mfa"
        worker._detect_account_deactivated = lambda _page: False
        worker._detect_route_error = lambda _page: False
        worker._has_chatgpt_session = Mock(side_effect=AssertionError("redundant Session request"))
        worker._has_about_you_form = Mock(return_value=True)
        worker._register_ui_loop = Mock()
        worker._security_page_text = lambda _page: "Authenticator app"
        worker._select_saved_totp_method_if_visible = lambda _page: False
        page = SimpleNamespace(url="https://auth.openai.com/mfa", goto=Mock())

        def submit(_page):
            worker._login_verification.web_callback_confirmed = True
            page.url = "https://chatgpt.com/"
            return True

        worker._submit_saved_totp_login_if_visible = submit
        worker._login_existing_account(page, object())
        worker._has_about_you_form.assert_not_called()
        worker._register_ui_loop.assert_not_called()
        worker._has_chatgpt_session.assert_not_called()

    def test_real_about_you_page_still_uses_required_completion(self):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.account = SimpleNamespace(email="fixture@example.test")
        worker._interactive_web_login = True
        worker.log = Mock()
        worker._create_login_url_fast = lambda _context: "https://auth.openai.com/about-you"
        worker._detect_account_deactivated = lambda _page: False
        worker._detect_route_error = lambda _page: False
        worker._register_ui_loop = Mock()
        page = SimpleNamespace(url="https://auth.openai.com/about-you", goto=Mock())
        context = object()
        worker._login_existing_account(page, context)
        worker._register_ui_loop.assert_called_once_with(page, context)

    def test_failed_callback_stops_without_waiting_for_the_login_deadline(self):
        from core.login_verification import LoginVerificationError

        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.account = SimpleNamespace(email="fixture@example.test")
        worker._interactive_web_login = True
        worker.log = Mock()
        worker._create_login_url_fast = lambda _context: "https://chatgpt.com/api/auth/callback/openai"
        page = SimpleNamespace(url="https://chatgpt.com/api/auth/callback/openai", goto=Mock(), wait_for_timeout=Mock())
        observer = LoginVerificationObserver(page)
        observer.web_callback_status = 403
        with self.assertRaisesRegex(LoginVerificationError, "回调失败.*403"):
            worker._login_existing_account_steps(page, object(), observer)
        page.wait_for_timeout.assert_not_called()

    def test_pending_callback_times_out_instead_of_polling_for_ten_minutes(self):
        from core.login_verification import LoginVerificationError

        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.account = SimpleNamespace(email="fixture@example.test")
        worker._interactive_web_login = True
        worker.log = Mock()
        worker._create_login_url_fast = lambda _context: "https://chatgpt.com/api/auth/callback/openai"
        clock = [1000.0]
        page = SimpleNamespace(url="https://chatgpt.com/api/auth/callback/openai", goto=Mock())
        page.wait_for_timeout = lambda ms: clock.__setitem__(0, clock[0] + ms / 1000)
        observer = LoginVerificationObserver(page)
        with patch("engines.register_worker.time.time", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(LoginVerificationError, "回调超过 30 秒"):
                worker._login_existing_account_steps(page, object(), observer)
        self.assertLess(clock[0] - 1000, 31)

    def test_browser_handoff_avoids_extra_session_fetch_and_homepage_reload(self):
        """Use loopback HTTP even for redirects; no live services or accounts."""
        requests = []
        session_started, release_session = threading.Event(), threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(self.path.split("?", 1)[0])
                headers, status, content_type = {}, 200, "text/html"
                if self.path.startswith("/api/auth/callback/openai"):
                    status, data = 302, b""
                    headers["Location"] = "/"
                elif self.path == "/api/auth/session":
                    session_started.set()
                    release_session.wait(10)
                    content_type, data = "application/json", b'{"user":{"name":"Ready"}}'
                elif self.path == "/style.css":
                    content_type, data = "text/css", b"#status { color: rgb(12,34,56); }"
                elif self.path == "/":
                    data = b'''<link rel="stylesheet" href="/style.css"><p id="status">Loading</p>
                        <script>fetch('/api/auth/session').then(r=>r.json()).then(data=>{
                            document.querySelector('#status').textContent=data.user.name;
                        });</script>'''
                else:
                    status, data = 404, b""
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            with sync_playwright() as p:
                if not Path(p.chromium.executable_path).is_file():
                    self.skipTest("Playwright Chromium is not installed")
                browser = p.chromium.launch(headless=True)
                context = browser.new_context()
                page = context.new_page()
                context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/") else route.abort())
                worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
                worker.account = SimpleNamespace(email="fixture@example.test")
                worker._interactive_web_login = True
                worker.log = Mock()
                worker._create_login_url_fast = lambda _context: base + "/api/auth/callback/openai?code=fixture"
                worker._has_chatgpt_session = Mock(side_effect=AssertionError("extra Session request"))
                worker._has_about_you_form = Mock(side_effect=AssertionError("registration misroute"))
                try:
                    with patch("engines.register_worker.CHATGPT_BASE_URL", base):
                        worker._login_existing_account(page, context)
                        worker._open_web_login_page(page)
                    page.wait_for_function("document.querySelector('#status') && getComputedStyle(document.querySelector('#status')).color === 'rgb(12, 34, 56)'", timeout=5000)
                    self.assertTrue(session_started.wait(2))
                    self.assertEqual(requests.count("/"), 1)
                    self.assertEqual(requests.count("/api/auth/session"), 1)
                    self.assertEqual(page.locator("#status").inner_text(), "Loading")
                    release_session.set()
                    page.wait_for_function("document.querySelector('#status').textContent === 'Ready'", timeout=5000)
                    worker._has_chatgpt_session.assert_not_called()
                    worker._has_about_you_form.assert_not_called()
                finally:
                    release_session.set()
                    context.close()
                    browser.close()
        finally:
            release_session.set()
            server.shutdown()
            server.server_close()
            server_thread.join(2)


if __name__ == "__main__":
    unittest.main()
