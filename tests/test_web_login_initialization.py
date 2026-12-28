import unittest
import threading
from pathlib import Path
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

from core.app_models import MailAccount, ProxyHealthResult
from adapters.proxy_core import ProxyConfig
from engines.register_worker import OpenAIRegisterPayLinkWorker


class WebLoginInitializationTests(unittest.TestCase):
    def test_only_interactive_login_omits_payment_proxy_precheck(self):
        for interactive in (True, False):
            with self.subTest(interactive=interactive):
                worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
                worker._interactive_web_login = interactive
                worker.register_proxy = ProxyConfig()
                worker.stop_event = threading.Event()
                worker.otp_reader = Mock()
                worker.log = Mock()
                browser, context = Mock(), Mock()
                worker._new_browser_context = Mock(return_value=(browser, context))
                health = ProxyHealthResult(True, ip="198.51.100.10", country="JP", chatgpt_status=200)
                with patch("engines.register_worker.detect_proxy_health", return_value=health) as detect:
                    self.assertEqual(worker._start_auth_session(object(), "fixture"), (context, browser))
                detect.assert_called_once_with("", check_stripe=False)

    def test_interactive_bootstrap_compiles_and_preserves_page_execution(self):
        worker = OpenAIRegisterPayLinkWorker(
            MailAccount("fixture@example.test", "", "", "", ""),
            "Session", True, ProxyConfig(), ProxyConfig(), Mock(), login_only=True,
        )
        worker._interactive_web_login = True
        scripts = []
        context = Mock()
        context.add_init_script.side_effect = scripts.append
        worker._install_fingerprint(context)
        self.assertEqual(len(scripts), 1)
        with sync_playwright() as p:
            if not Path(p.chromium.executable_path).is_file():
                self.skipTest("Playwright Chromium is not installed")
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                self.assertTrue(page.evaluate("source => { new Function(source); return true; }", scripts[0]))
                page.evaluate(scripts[0])
                self.assertEqual(page.evaluate("navigator.hardwareConcurrency"), worker.fingerprint.hardware_concurrency)
                page.set_content('<button onclick="this.textContent=\'Works\'">Click</button>')
                page.locator("button").click()
                self.assertEqual(page.locator("button").inner_text(), "Works")
            finally:
                browser.close()

    def test_interactive_cookie_browser_preserves_oopif_and_native_viewport(self):
        worker = OpenAIRegisterPayLinkWorker(
            MailAccount("cookie@example.test", "", "", "", ""),
            "Cookie 登录", False, ProxyConfig(), ProxyConfig(), Mock(), login_only=True,
        )
        worker._interactive_web_login = True
        fake_ctx = Mock()
        fake_browser = Mock()
        fake_browser.new_context.return_value = fake_ctx
        fake_p = Mock()
        fake_p.chromium.launch.return_value = fake_browser

        worker._new_browser_context(fake_p, ProxyConfig())

        launch_args = fake_p.chromium.launch.call_args.kwargs["args"]
        self.assertFalse(any("IsolateOrigins" in a or "site-per-process" in a for a in launch_args))
        ctx_kwargs = fake_browser.new_context.call_args.kwargs
        self.assertTrue(ctx_kwargs.get("no_viewport"))
        self.assertNotIn("viewport", ctx_kwargs)
        self.assertNotIn("device_scale_factor", ctx_kwargs)
        fake_ctx.set_extra_http_headers.assert_not_called()


if __name__ == "__main__":
    unittest.main()
