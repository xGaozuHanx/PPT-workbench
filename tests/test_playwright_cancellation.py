import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import Error, sync_playwright

from core.app_models import MailAccount
from adapters.proxy_core import ProxyConfig
from engines.register_worker import OpenAIRegisterPayLinkWorker


class PlaywrightCancellationTests(unittest.TestCase):
    def test_stop_interrupts_browser_io_on_owning_thread(self):
        """Use a local hanging response: no accounts, proxies, or internet."""
        for operation in ("navigation", "request"):
            with self.subTest(operation=operation):
                self.check_browser_io(operation)

    def check_browser_io(self, operation):
        requested, release = threading.Event(), threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                requested.set()
                release.wait(10)

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        monitor = None
        try:
            with sync_playwright() as playwright:
                if not Path(playwright.chromium.executable_path).is_file():
                    self.skipTest("Playwright Chromium is not installed")
                stop = threading.Event()
                worker = OpenAIRegisterPayLinkWorker(
                    MailAccount("cancel@example.test", "", "", "", ""),
                    "Session", True, ProxyConfig(), ProxyConfig(), lambda _message: None,
                    stop_event=stop,
                )
                browser, context = worker._new_browser_context(playwright, ProxyConfig())
                monitor = worker._browser_cancellations[0]
                other_browser = playwright.chromium.launch(headless=True)
                owner = threading.get_ident()
                closed_on = []
                context.on("close", lambda: closed_on.append(threading.get_ident()))

                def cancel():
                    if requested.wait(5):
                        stop.set()

                canceller = threading.Thread(target=cancel, daemon=True)
                canceller.start()
                url = f"http://127.0.0.1:{server.server_port}/hang"
                try:
                    started = time.monotonic()
                    with self.assertRaises(Error):
                        if operation == "navigation":
                            context.new_page().goto(url, timeout=10000)
                        else:
                            context.request.get(url, timeout=10000)
                    self.assertLess(time.monotonic() - started, 3)
                    self.assertTrue(stop.is_set())
                    browser.close()
                    self.assertEqual(closed_on, [owner])
                    self.assertTrue(other_browser.is_connected())
                    page = other_browser.new_page()
                    page.set_content("<title>Unaffected browser</title>")
                    self.assertEqual(page.title(), "Unaffected browser")
                finally:
                    monitor.disarm()
                    release.set()
                    browser.close()
                    other_browser.close()
                    canceller.join(2)
        finally:
            if monitor:
                monitor.disarm()
            release.set()
            server.shutdown()
            server.server_close()
            server_thread.join(2)


if __name__ == "__main__":
    unittest.main()
