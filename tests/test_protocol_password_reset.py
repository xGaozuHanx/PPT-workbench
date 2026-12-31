"""Unit tests for pure-HTTP password setup/reset protocol and TaskEngine integration."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from core.app_models import MailAccount
from core.task_control import TaskCancelledError
from workbench.api.context import WorkbenchRuntime
from workbench.protocol.password_reset import (
    ProtocolPasswordError,
    set_password_via_protocol,
)


class _FakeCookies:
    def __init__(self) -> None:
        self._store: dict[str, str] = {"oai-did": "did-test-123"}

    def set(self, name: str, value: str, **_kw) -> None:
        self._store[name] = value

    def get(self, name: str, default=None):
        return self._store.get(name, default)

    def items(self):
        return list(self._store.items())

    def __iter__(self):
        return iter(self._store)


class _FakeResp:
    def __init__(self, status_code: int, payload=None, *, url: str = "", headers: dict | None = None, text: str = ""):
        self.status_code = status_code
        self.url = url
        self.headers = headers or {}
        if payload is not None:
            self._payload = payload
            self.text = json.dumps(payload)
        else:
            self._payload = None
            self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _FakeHttp:
    def __init__(self, *, fail_first_auth_403: bool = False, require_mfa: bool = False, shared_state: dict | None = None):
        self.headers = {"user-agent": "Mozilla/5.0 TestChrome/146.0"}
        self.cookies = _FakeCookies()
        self.fail_first_auth_403 = fail_first_auth_403
        self.require_mfa = require_mfa
        self.shared_state = shared_state if shared_state is not None else {}
        self.closed = False

    def get(self, url: str, **_kw):
        if "/api/auth/csrf" in url:
            return _FakeResp(200, {"csrfToken": "csrf_abc"}, url=url)
        if "/oauth/authorize" in url:
            count = int(self.shared_state.get("auth_hits") or 0) + 1
            self.shared_state["auth_hits"] = count
            if self.fail_first_auth_403 and count == 1:
                return _FakeResp(403, text="Forbidden", url=url)
            return _FakeResp(200, text="ok", url="https://auth.openai.com/email-verification?auth_page=p1")
        return _FakeResp(200, text="ok", url=url)

    def post(self, url: str, data=None, **_kw):
        body_str = data if isinstance(data, str) else json.dumps(data or {})
        if "/api/auth/signin/openai" in url:
            return _FakeResp(200, {"url": "https://auth.openai.com/oauth/authorize?state=st1"}, url=url)
        if "/api/accounts/password/send-otp" in url:
            return _FakeResp(
                200,
                {
                    "continue_url": "https://auth.openai.com/email-verification?auth_page=p2",
                    "page": {"type": "email_otp_verification"},
                },
                url=url,
            )
        if "/api/accounts/email-otp/validate" in url:
            if self.require_mfa:
                return _FakeResp(
                    200,
                    {
                        "continue_url": "https://auth.openai.com/mfa-challenge/fac_123",
                        "page": {"type": "mfa_challenge"},
                    },
                    url=url,
                )
            return _FakeResp(
                200,
                {
                    "continue_url": "https://auth.openai.com/reset-password/new-password?auth_page=p3",
                    "page": {"type": "reset_password_new_password"},
                },
                url=url,
            )
        if "/api/accounts/password/reset" in url:
            self.shared_state["reset_payload"] = json.loads(body_str)
            return _FakeResp(
                200,
                {
                    "continue_url": "https://auth.openai.com/reset-password/success",
                    "page": {"type": "reset_password_success"},
                },
                url=url,
            )
        return _FakeResp(200, {}, url=url)

    def close(self) -> None:
        self.closed = True


class _FakeOtpReader:
    def __init__(self, code: str = "654321") -> None:
        self._code = code

    def wait_for_code(self, _min_ts: float, **_kw) -> str:
        return self._code


class TestProtocolPasswordReset(unittest.TestCase):
    def test_protocol_password_reset_retries_403_and_hides_plaintext(self) -> None:
        acct = MailAccount("user@example.com", "", "", "", "", mail_api_url="http://127.0.0.1:8665")
        shared: dict = {}
        sessions: list[_FakeHttp] = []
        logs: list[str] = []
        secret_pw = "SuperSecret#2026!"

        def _make_sess(_proxy, **_kw):
            h = _FakeHttp(fail_first_auth_403=True, shared_state=shared)
            sessions.append(h)
            return h

        with patch("workbench.protocol.password_reset.time.sleep", return_value=None):
            res = set_password_via_protocol(
                acct,
                new_password=secret_pw,
                log=logs.append,
                session_factory=_make_sess,
                otp_reader_factory=lambda *_a, **_k: _FakeOtpReader("400882"),
            )

        self.assertEqual(res["password_status"], "updated")
        self.assertEqual(res["method"], "protocol_otp_reset")
        self.assertEqual(shared.get("auth_hits"), 2)
        self.assertEqual(shared.get("reset_payload"), {"password": secret_pw})
        self.assertTrue(all(s.closed for s in sessions))
        for line in logs:
            self.assertNotIn(secret_pw, line)
        self.assertNotIn(secret_pw, str(res.get("message") or ""))

    def test_protocol_password_reset_handles_mfa_challenge(self) -> None:
        acct = MailAccount(
            "mfa@example.com",
            "",
            "",
            "",
            "",
            mail_api_url="http://127.0.0.1:8665",
            openai_totp_secret="JBSWY3DPEHPK3PXP",
        )
        shared: dict = {}
        mfa_called: list[str] = []

        def _fake_mfa(_ua, _http, factor_id, _secret, _ref, **_kw):
            mfa_called.append(factor_id)
            return "https://auth.openai.com/reset-password/new-password?auth_page=after_mfa", "reset_password_new_password"

        with patch("workbench.protocol.password_reset._complete_totp_challenge", side_effect=_fake_mfa):
            res = set_password_via_protocol(
                acct,
                new_password="MfaPassword#2026!",
                session_factory=lambda *_a, **_k: _FakeHttp(require_mfa=True, shared_state=shared),
                otp_reader_factory=lambda *_a, **_k: _FakeOtpReader("112233"),
            )

        self.assertEqual(res["password_status"], "updated")
        self.assertEqual(len(mfa_called), 1)
        self.assertEqual(shared.get("reset_payload"), {"password": "MfaPassword#2026!"})

    def test_protocol_password_reset_propagates_cancellation(self) -> None:
        acct = MailAccount("cancel@example.com", "", "", "", "", mail_api_url="http://127.0.0.1:8665")
        ev = threading.Event()
        ev.set()
        with self.assertRaises(TaskCancelledError):
            set_password_via_protocol(acct, new_password="CancelPass#2026!", stop_event=ev)

    def test_task_engine_password_update_prefers_protocol_and_falls_back_to_browser(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime = WorkbenchRuntime(db_path=os.path.join(tmp, "pw_proto.db"), auto_migrate_legacy=False)
            try:
                runtime.accounts.upsert_account(
                    MailAccount("ic@example.com", "", "", "", "", mail_api_url="http://127.0.0.1:8665")
                )
                captured_proto: list[str] = []
                browser_calls: list[str] = []

                def fake_proto(_acct, *, new_password, **_kw):
                    captured_proto.append(new_password)
                    return {
                        "password_status": "updated",
                        "method": "protocol_otp_reset",
                        "storage_state_json": '{"cookies":[]}',
                    }

                def fake_browser(_acct, _ss, *, new_password, **_kw):
                    browser_calls.append(new_password)
                    return {"password_status": "updated", "storage_state_json": '{"cookies":[]}'}

                with (
                    patch("workbench.jobs.engine.set_password_via_protocol", side_effect=fake_proto),
                    patch("workbench.jobs.engine.run_browser_password_update", side_effect=fake_browser),
                ):
                    rec = runtime.engine.submit_task(
                        "password_update",
                        ["ic@example.com"],
                        config={"auto_generate": True},
                    )
                    self.assertTrue(runtime.engine.wait_for_task_completion(rec["task_id"], timeout=5.0))
                detail = runtime.tasks.get_task_detail(rec["task_id"])
                self.assertEqual(detail["succeeded"], 1)
                self.assertEqual(len(captured_proto), 1)
                self.assertEqual(len(browser_calls), 0)
                saved = runtime.accounts.get_account("ic@example.com")
                self.assertEqual(saved.openai_password, captured_proto[0])

                with (
                    patch(
                        "workbench.jobs.engine.set_password_via_protocol",
                        side_effect=ProtocolPasswordError("blocked 403"),
                    ),
                    patch("workbench.jobs.engine.run_browser_password_update", side_effect=fake_browser),
                ):
                    rec2 = runtime.engine.submit_task(
                        "password_update",
                        ["ic@example.com"],
                        config={"auto_generate": True, "allow_browser_fallback": True},
                    )
                    self.assertTrue(runtime.engine.wait_for_task_completion(rec2["task_id"], timeout=5.0))
                detail2 = runtime.tasks.get_task_detail(rec2["task_id"])
                self.assertEqual(detail2["succeeded"], 1)
                self.assertEqual(len(browser_calls), 1)
            finally:
                runtime.close()


if __name__ == "__main__":
    unittest.main()
