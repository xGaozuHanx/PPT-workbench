from __future__ import annotations

import json
import threading
import unittest
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from adapters.mail_core import HotmailOtpReader, refresh_hotmail_access_token
from core.task_control import TaskCancelledError


class ObservedEvent(threading.Event):
    def __init__(self):
        super().__init__()
        self.wait_started = threading.Event()

    def wait(self, timeout=None):
        self.wait_started.set()
        return super().wait(timeout)


class MailCancellationTests(unittest.TestCase):
    def setUp(self):
        # A missing mock must fail locally, including any DNS or loopback attempt.
        for target in (
            "requests.sessions.Session.request",
            "socket.create_connection",
            "socket.getaddrinfo",
            "socket.socket.connect",
            "socket.socket.connect_ex",
        ):
            guard = patch(target, side_effect=AssertionError("Network is forbidden in this test"))
            guard.start()
            self.addCleanup(guard.stop)
        self.event = threading.Event()

    def account(self, **overrides):
        values = dict(
            email="user@example.test", client_id="fixture-client", refresh_token="fixture-refresh",
            mail_api_url="", auth_phone_sms_url="",
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    def hotmail(self, **kwargs):
        kwargs.setdefault("stop_event", self.event)
        return HotmailOtpReader(self.account(), Mock(), **kwargs)

    def message(self):
        return {"id": "new", "subject": "OpenAI verification code", "body_preview": "Code 123456"}

    def response(self, mode="icloud"):
        response = Mock(status_code=200, ok=True)
        response.json.return_value = {"success": True, "emails": [self.message()], "access_token": "fixture-token"}
        response.text = "Code 123456" if mode == "sms" else json.dumps({
            "messages": [{"id": "new", "subject": "OpenAI verification code", "body": "Code 123456"}],
        })
        return response

    def assert_cancelled(self, callback):
        with self.assertRaises(TaskCancelledError) as caught:
            callback()
        self.assertEqual(caught.exception.status, "已停止")
        return caught.exception

    def assert_blocked_call_cancels(self, callback, target, response, during=None):
        entered = threading.Event()
        release = threading.Event()
        operation_finished = threading.Event()
        caller_finished = threading.Event()
        outcome = []

        def blocked(*_args, **_kwargs):
            entered.set()
            try:
                if not release.wait(5):
                    raise AssertionError("Blocked fixture was not released")
                return response
            finally:
                operation_finished.set()

        def caller():
            try:
                outcome.append(callback())
            except BaseException as exc:
                outcome.append(exc)
            finally:
                caller_finished.set()

        operation_patch = patch.object(*target, side_effect=blocked) if isinstance(target, tuple) else patch(target, side_effect=blocked)
        with operation_patch as request:
            thread = threading.Thread(target=caller, daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(2), "Network fixture was not reached")
                self.event.set()
                self.assertTrue(caller_finished.wait(1), "Cancellation waited for blocked IO")
                self.assertIsInstance(outcome[0], TaskCancelledError)
                self.assertEqual(outcome[0].status, "已停止")
                self.assertFalse(operation_finished.is_set())
                if during:
                    during()
                request.assert_called_once()
            finally:
                release.set()
                thread.join(2)
                self.assertTrue(operation_finished.wait(2))
        return request

    def test_stopped_entry_points_do_no_io_even_with_zero_timeout(self):
        reader = self.hotmail()
        self.event.set()
        callbacks = [
            reader.connect,
            partial(reader.wait_for_code, 0, timeout=0),
            partial(reader._wait_for_mail_api_url_code, 0, timeout=0),
            partial(reader._wait_for_sms_url_code, timeout=0),
            partial(refresh_hotmail_access_token, reader.account, Mock(), stop_event=self.event),
        ]
        with patch("adapters.mail_core.requests.get") as get, patch("adapters.mail_core.requests.post") as post, patch("adapters.mail_core.imaplib.IMAP4_SSL") as imap:
            for callback in callbacks:
                with self.subTest(callback=callback):
                    self.assert_cancelled(callback)
            get.assert_not_called()
            post.assert_not_called()
            imap.assert_not_called()

    def test_stop_event_is_forwarded_to_token_refresh(self):
        reader = self.hotmail()
        with patch("adapters.mail_core.refresh_hotmail_access_token", side_effect=TaskCancelledError()) as refresh:
            self.assert_cancelled(partial(reader.wait_for_code, 0))
        refresh.assert_called_once_with(reader.account, reader.log, "", self.event)

    def test_long_http_operations_cancel_before_response_without_fallback(self):
        for mode in ("icloud", "sms", "token"):
            with self.subTest(mode=mode):
                self.event = threading.Event()
                reader = self.hotmail(fallback_proxy_url="http://proxy.example.test:7890")
                response = self.response(mode)
                target = "adapters.mail_core.requests.get"
                if mode == "icloud":
                    reader.account.mail_api_url = "https://mail.example.test/messages"
                    callback = partial(reader.wait_for_code, 0)
                elif mode == "sms":
                    reader.account.auth_phone_sms_url = "https://sms.example.test/code"
                    callback = partial(reader.wait_for_code, 0)
                else:
                    callback = reader.connect
                    target = "adapters.mail_core.requests.post"
                request = self.assert_blocked_call_cancels(callback, target, response)
                self.assertEqual(reader.seen, set())
                if mode == "token":
                    self.assertEqual(request.call_args.kwargs["timeout"], 10)

    def test_token_cancellation_does_not_try_another_endpoint(self):
        cancellation = TaskCancelledError("fixture cancellation")
        with patch("adapters.mail_core.requests.post", side_effect=cancellation) as post:
            caught = self.assert_cancelled(partial(refresh_hotmail_access_token, self.account(), Mock(), stop_event=self.event))
        self.assertIs(caught, cancellation)
        post.assert_called_once()

    def test_cancelled_token_transport_error_does_not_try_another_endpoint(self):
        def fail(*_args, **_kwargs):
            self.event.set()
            raise requests.ConnectionError("fixture failure")

        with patch("adapters.mail_core.requests.post", side_effect=fail) as post:
            self.assert_cancelled(partial(refresh_hotmail_access_token, self.account(), Mock(), stop_event=self.event))
        post.assert_called_once()

    def test_cancelled_connect_error_skips_imap_fallback(self):
        reader = self.hotmail()

        def fail():
            self.event.set()
            raise RuntimeError("browser cancelled")

        with patch.object(reader, "connect", side_effect=fail):
            self.assert_cancelled(partial(reader.wait_for_code, 0))

    def test_sms_cancellation_is_not_swallowed(self):
        reader = self.hotmail()
        reader.account.auth_phone_sms_url = "https://sms.example.test/code"
        cancellation = TaskCancelledError()
        with patch("adapters.mail_core.requests.get", side_effect=cancellation) as get:
            self.assertIs(self.assert_cancelled(reader._wait_for_sms_url_code), cancellation)
        get.assert_called_once()

    def test_icloud_cancelled_transport_error_does_not_retry_proxy(self):
        reader = self.hotmail(fallback_proxy_url="http://proxy.example.test:7890")
        reader.account.mail_api_url = "https://mail.example.test/messages"

        def fail(*_args, **_kwargs):
            self.event.set()
            raise requests.ConnectionError("fixture failure")

        with patch("adapters.mail_core.requests.get", side_effect=fail) as get:
            self.assert_cancelled(partial(reader.wait_for_code, 0))
        get.assert_called_once()

    def test_all_polling_waits_wake_on_stop(self):
        for mode in ("imap", "icloud", "sms"):
            with self.subTest(mode=mode):
                self.event = ObservedEvent()
                reader = self.hotmail()
                if mode == "imap":
                    reader.imap = Mock()
                    reader._scan_folder = Mock(return_value="")
                elif mode == "icloud":
                    reader.account.mail_api_url = "https://mail.example.test/messages"
                else:
                    reader.account.auth_phone_sms_url = "https://sms.example.test/code"
                outcome = []
                finished = threading.Event()

                def caller():
                    try:
                        reader.wait_for_code(0)
                    except BaseException as exc:
                        outcome.append(exc)
                    finally:
                        finished.set()

                with patch("adapters.mail_core.requests.get", return_value=Mock(text="")), patch("core.task_control.time.sleep", side_effect=AssertionError("Uninterruptible sleep")):
                    thread = threading.Thread(target=caller, daemon=True)
                    thread.start()
                    try:
                        self.assertTrue(self.event.wait_started.wait(2))
                        self.event.set()
                        self.assertTrue(finished.wait(1))
                        self.assertIsInstance(outcome[0], TaskCancelledError)
                    finally:
                        self.event.set()
                        thread.join(2)

    def test_code_is_not_returned_after_stop_during_logging(self):
        raw_message = b"Subject: OpenAI verification code\r\nFrom: noreply@openai.com\r\n\r\nCode 123456"
        for mode in ("imap", "icloud", "sms"):
            with self.subTest(mode=mode):
                self.event = threading.Event()
                reader = self.hotmail()

                def log(message):
                    if message.startswith("收到"):
                        self.event.set()

                reader.log = log
                if mode == "imap":
                    reader.imap = Mock()
                    reader.imap.select.return_value = ("OK", [b"1"])
                    reader.imap.search.return_value = ("OK", [b"1"])
                    reader.imap.fetch.return_value = ("OK", [(b"1", raw_message)])
                elif mode == "icloud":
                    reader.account.mail_api_url = "https://mail.example.test/messages"
                else:
                    reader.account.auth_phone_sms_url = "https://sms.example.test/code"
                with patch("adapters.mail_core.requests.get", return_value=self.response(mode)):
                    self.assert_cancelled(partial(reader.wait_for_code, 0, timeout=1))

    def test_imap_cancelled_select_is_not_swallowed_or_retried(self):
        for method in ("_select_folder", "_select_folder_count"):
            with self.subTest(method=method):
                reader = self.hotmail()
                connection = Mock()
                connection.select.side_effect = TaskCancelledError()
                reader.imap = connection
                self.assert_cancelled(partial(getattr(reader, method), "INBOX"))
                connection.select.assert_called_once()
                self.assertIsNone(reader.imap)

    def test_imap_stops_between_folders(self):
        reader = self.hotmail()
        reader.imap = Mock()

        def scan(*_args):
            self.event.set()
            return ""

        reader._scan_folder = Mock(side_effect=scan)
        self.assert_cancelled(partial(reader.wait_for_code, 0))
        reader._scan_folder.assert_called_once()

    def test_blocked_imap_commands_retire_after_io_without_logout_race(self):
        for method in ("select", "search", "fetch", "authenticate"):
            with self.subTest(method=method):
                self.event = threading.Event()
                reader = self.hotmail()
                connection = Mock()
                connection.select.return_value = ("OK", [b"1"])
                connection.search.return_value = ("OK", [b"1"])
                retired = threading.Event()
                connection.shutdown.side_effect = retired.set
                reader.imap = connection
                callback = partial(reader._scan_folder, "INBOX", 0)
                if method == "authenticate":
                    callback = reader.connect

                def during():
                    self.assertIsNone(reader.imap)
                    reader.close()
                    connection.logout.assert_not_called()
                    connection.shutdown.assert_not_called()

                with patch("adapters.mail_core.refresh_hotmail_access_token", return_value="fixture-token"), patch("adapters.mail_core.imaplib.IMAP4_SSL", return_value=connection):
                    self.assert_blocked_call_cancels(callback, (connection, method), ("OK", [b""]), during)
                self.assertTrue(retired.wait(2))
                connection.shutdown.assert_called_once()
                connection.logout.assert_not_called()
                self.assertIsNone(reader.imap)

    def test_cancelled_imap_connect_cannot_publish_late_connection(self):
        for proxy in ("", "http://proxy.example.test:7890"):
            with self.subTest(proxy=proxy):
                self.event = threading.Event()
                reader = self.hotmail(proxy_url=proxy)
                connection = Mock()
                retired = threading.Event()
                connection.shutdown.side_effect = retired.set

                def during():
                    self.assertIsNone(reader.imap)
                    reader.close()
                    connection.shutdown.assert_not_called()

                target = "adapters.mail_core.HotmailOtpReader._connect_imap_via_proxy" if proxy else "adapters.mail_core.imaplib.IMAP4_SSL"
                with patch("adapters.mail_core.refresh_hotmail_access_token", return_value="fixture-token"):
                    self.assert_blocked_call_cancels(reader.connect, target, connection, during)
                self.assertTrue(retired.wait(2))
                connection.authenticate.assert_not_called()
                connection.logout.assert_not_called()
                connection.shutdown.assert_called_once()
                self.assertIsNone(reader.imap)

    def test_close_of_stopped_reader_uses_shutdown_without_logout(self):
        reader = self.hotmail()
        connection = Mock()
        reader.imap = connection
        self.event.set()
        reader.close()
        connection.shutdown.assert_called_once()
        connection.logout.assert_not_called()
        self.assertIsNone(reader.imap)

    def test_proxy_connect_closes_raw_socket_when_cancelled_between_io(self):
        reader = self.hotmail(proxy_url="http://proxy.example.test:7890")
        raw = Mock()

        def receive(*_args):
            self.event.set()
            return b"HTTP/1.1 200 Connection established\r\n\r\n"

        raw.recv.side_effect = receive
        with patch("adapters.mail_core.socket.create_connection", return_value=raw), patch("adapters.mail_core.ssl.create_default_context") as tls, patch("adapters.mail_core.ProxiedIMAP4SSL") as imap:
            self.assert_cancelled(partial(reader._connect_imap_via_proxy, reader.proxy_url))
        raw.close.assert_called_once()
        tls.assert_not_called()
        imap.assert_not_called()

    def test_active_and_legacy_readers_still_return_codes(self):
        for mode in ("icloud", "sms"):
            for stop_event in (None, self.event):
                with self.subTest(mode=mode, cancellable=stop_event is not None):
                    reader = self.hotmail(stop_event=stop_event)
                    if mode == "icloud":
                        reader.account.mail_api_url = "https://mail.example.test/messages"
                    elif mode == "sms":
                        reader.account.auth_phone_sms_url = "https://sms.example.test/code"
                    with patch("adapters.mail_core.requests.get", return_value=self.response(mode)):
                        self.assertEqual(reader.wait_for_code(0, timeout=1), "123456")

    def test_no_event_keeps_requests_and_imap_on_caller_thread(self):
        caller_thread = threading.get_ident()
        reader = self.hotmail(stop_event=None)
        connection = Mock()

        def post(*_args, **_kwargs):
            self.assertEqual(threading.get_ident(), caller_thread)
            return self.response()

        def authenticate(*_args):
            self.assertEqual(threading.get_ident(), caller_thread)

        connection.authenticate.side_effect = authenticate
        with patch("adapters.mail_core.requests.post", side_effect=post), patch("adapters.mail_core.imaplib.IMAP4_SSL", return_value=connection), patch("core.task_control.threading.Thread", side_effect=AssertionError("Legacy path spawned a thread")):
            reader.connect()
            reader.close()
        connection.logout.assert_called_once()
        connection.shutdown.assert_not_called()

    def test_no_event_keeps_token_endpoint_fallback(self):
        response = self.response()
        with patch("adapters.mail_core.requests.post", side_effect=[requests.ConnectionError("fixture failure"), response]) as post:
            self.assertEqual(refresh_hotmail_access_token(self.account(), Mock()), "fixture-token")
        self.assertEqual(post.call_count, 2)

    def test_no_event_keeps_sleep_contract_for_every_polling_path(self):
        for mode in ("imap", "icloud", "sms"):
            with self.subTest(mode=mode):
                reader = self.hotmail(stop_event=None)
                if mode == "imap":
                    reader.imap = Mock()
                    reader._scan_folder = Mock(return_value="")
                elif mode == "icloud":
                    reader.account.mail_api_url = "https://mail.example.test/messages"
                else:
                    reader.account.auth_phone_sms_url = "https://sms.example.test/code"
                with patch("adapters.mail_core.requests.get", return_value=Mock(text="")), patch("core.task_control.time.sleep", side_effect=TimeoutError("fixture sleep")) as sleep:
                    with self.assertRaisesRegex(TimeoutError, "fixture sleep"):
                        reader.wait_for_code(0, timeout=60)
                sleep.assert_called_once_with(5)


if __name__ == "__main__":
    unittest.main()
