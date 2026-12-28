import threading
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from engines.register_worker import OpenAIRegisterPayLinkWorker
from core.task_control import TaskCancelledError, run_cancellable, wait_for_task


class RegistrationCancellationTests(unittest.TestCase):
    def worker(self):
        worker = OpenAIRegisterPayLinkWorker.__new__(OpenAIRegisterPayLinkWorker)
        worker.stop_event = threading.Event()
        worker.login_only = True
        worker.account = SimpleNamespace(email="cancel@example.test")
        worker.register_proxy = SimpleNamespace(dynamic_proxy="")
        worker.otp_reader = None
        worker.log = Mock()
        worker._log_browser_proxy_status = Mock()
        worker._log_traffic_summary = Mock()
        worker._close_browser = Mock()
        worker._keep_web_login_open = Mock()
        worker._has_chatgpt_session = Mock(return_value=True)
        worker._extract_session_info = Mock(return_value={"access_token": "test"})
        context, browser = Mock(), Mock()
        worker._start_auth_session = Mock(return_value=(context, browser))
        return worker, context, browser

    def test_cancel_does_not_enter_logged_in_recovery_or_retain_browser(self):
        for entry in ("run", "run_auth_only"):
            with self.subTest(entry=entry):
                worker, context, browser = self.worker()

                def cancelled_login(*_args):
                    worker.stop_event.set()
                    raise RuntimeError("Target closed during navigation")

                worker._login_existing_account = cancelled_login
                with patch("engines.register_worker.sync_playwright", return_value=nullcontext(object())), \
                     patch("engines.register_worker.KEPT_REGISTER_BROWSER_SESSIONS", {}) as kept:
                    with self.assertRaises(TaskCancelledError):
                        getattr(worker, entry)()
                    self.assertEqual(kept, {})
                worker._has_chatgpt_session.assert_not_called()
                worker._extract_session_info.assert_not_called()
                worker._close_browser.assert_any_call(context, browser)

    def test_cancel_after_login_does_not_start_session_extraction(self):
        worker, _, _ = self.worker()
        worker._login_existing_account = lambda *_args: worker.stop_event.set()
        with patch("engines.register_worker.sync_playwright", return_value=nullcontext(object())):
            with self.assertRaises(TaskCancelledError):
                worker.run()
        worker._extract_session_info.assert_not_called()

    def test_cancel_before_start_does_not_launch_browser(self):
        worker, _, _ = self.worker()
        worker.stop_event.set()
        with patch("engines.register_worker.sync_playwright", return_value=nullcontext(object())):
            with self.assertRaises(TaskCancelledError):
                worker.run()
        worker._start_auth_session.assert_not_called()

    def test_successful_web_login_releases_its_cancellation_monitor(self):
        worker, context, browser = self.worker()
        worker._login_existing_account = Mock()
        cancellation = SimpleNamespace(context=context, browser=browser, disarm=Mock())
        worker._browser_cancellations = [cancellation]
        with patch("engines.register_worker.sync_playwright", return_value=nullcontext(object())), \
             patch("engines.register_worker.KEPT_REGISTER_BROWSER_SESSIONS", {}) as kept:
            worker.run_auth_only()
            self.assertEqual(kept, {})  # User windows must not enter the expiring cache.
        cancellation.disarm.assert_called_once()
        self.assertEqual(worker._browser_cancellations, [])
        worker._keep_web_login_open.assert_called_once_with(context, browser)
        context.close.assert_not_called()
        browser.close.assert_not_called()

    def test_cancel_after_mail_fetch_does_not_fill_or_submit_code(self):
        worker, _, _ = self.worker()
        page = SimpleNamespace(is_closed=lambda: False)

        def receive_code(*_args, **_kwargs):
            worker.stop_event.set()
            return "123456"

        worker.otp_reader = SimpleNamespace(wait_for_code=receive_code)
        worker._visible_inputs = Mock()
        worker._click_continue = Mock()
        with self.assertRaises(TaskCancelledError):
            worker._submit_email_code(page, 0)
        worker._visible_inputs.assert_not_called()
        worker._click_continue.assert_not_called()

    def test_network_wait_can_be_cancelled_before_socket_timeout(self):
        stop = threading.Event()
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        errors = []

        def network():
            started.set()
            release.wait(5)
            return "late result"

        def task():
            try:
                run_cancellable(network, stop)
            except TaskCancelledError:
                errors.append("cancelled")
            finally:
                finished.set()

        thread = threading.Thread(target=task, daemon=True)
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            stop.set()
            self.assertTrue(finished.wait(1))
            self.assertEqual(errors, ["cancelled"])
        finally:
            release.set()
            thread.join(2)

    def test_long_retry_sleep_wakes_on_stop(self):
        stop, finished = threading.Event(), threading.Event()

        def task():
            try:
                wait_for_task(stop, 60)
            except TaskCancelledError:
                finished.set()

        thread = threading.Thread(target=task, daemon=True)
        thread.start()
        stop.set()
        self.assertTrue(finished.wait(1))
        thread.join(1)


if __name__ == "__main__":
    unittest.main()
