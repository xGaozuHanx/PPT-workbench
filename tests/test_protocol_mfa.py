from __future__ import annotations

import base64
import json
import threading
import time
import unittest
from http.cookiejar import Cookie, CookieJar
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.app_models import MailAccount
from engines.protocol_login_core import ProtocolMfaError, enable_totp_mfa_via_protocol
from engines.register_worker import OpenAIRegisterPayLinkWorker
from core.task_control import TaskCancelledError
from core.totp_2fa import generate_totp


def _fake_jwt(exp: int) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"RS256"}').decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class _FakeCookieJar:
    def __init__(self) -> None:
        self.jar = CookieJar()

    def set(self, name: str, value: str, domain: str = ".chatgpt.com", path: str = "/") -> None:
        self.jar.set_cookie(
            Cookie(
                version=0,
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=bool(domain),
                domain_initial_dot=domain.startswith("."),
                path=path,
                path_specified=True,
                secure=True,
                expires=int(time.time()) + 3600,
                discard=False,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": None},
                rfc2109=False,
            )
        )

    def __iter__(self):
        return iter(self.jar)


class _FakeResp:
    def __init__(self, status_code: int = 200, body: dict | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body) if body is not None else text

    def json(self):
        if self._body is not None:
            return self._body
        return json.loads(self.text)


class _FakeMfaHttp:
    def __init__(self, handler) -> None:
        self.headers = {"user-agent": "Mozilla/5.0 Chrome/146.0.0.0"}
        self.cookies = _FakeCookieJar()
        self.calls: list[tuple[str, str, dict | None, dict]] = []
        self._handler = handler
        self.closed = False

    def get(self, url: str, headers=None, **_kwargs):
        self.calls.append(("GET", url, None, dict(headers or {})))
        return self._handler("GET", url, None, dict(headers or {}))

    def post(self, url: str, data=None, headers=None, **_kwargs):
        parsed = json.loads(data) if isinstance(data, str) and data else data
        self.calls.append(("POST", url, parsed, dict(headers or {})))
        return self._handler("POST", url, parsed, dict(headers or {}))

    def close(self) -> None:
        self.closed = True


class ProtocolMfaTests(unittest.TestCase):
    SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"

    def test_enable_totp_mfa_happy_path_pure_http(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 7200)
        sessions: list[_FakeMfaHttp] = []

        def handler(method, url, payload, headers):
            self.assertEqual(headers.get("authorization"), f"Bearer {fresh_jwt}")
            if method == "GET" and url.endswith("/backend-api/accounts/mfa_info"):
                return _FakeResp(200, {"mfa_enabled": False, "factors": {"totp": []}})
            if method == "POST" and url.endswith("/backend-api/accounts/mfa/enroll"):
                self.assertEqual(payload, {"factor_type": "totp"})
                return _FakeResp(200, {"secret": self.SECRET, "session_id": "sess_mfa_1", "factor": {"id": "fac_1"}})
            if method == "POST" and url.endswith("/backend-api/accounts/mfa/user/activate_enrollment"):
                self.assertEqual(payload["factor_type"], "totp")
                self.assertEqual(payload["session_id"], "sess_mfa_1")
                self.assertEqual(len(payload["code"]), 6)
                self.assertTrue(payload["code"].isdigit())
                return _FakeResp(200, {"success": True, "recovery_codes": ["RC-1", "RC-2"]})
            raise AssertionError(f"Unexpected call: {method} {url}")

        def make_session(*_args, **_kwargs):
            s = _FakeMfaHttp(handler)
            sessions.append(s)
            return s

        res = enable_totp_mfa_via_protocol(
            access_token=fresh_jwt,
            storage_state_json='{"cookies":[{"name":"oai-did","value":"did-1","domain":".chatgpt.com"},{"name":"cf_clearance","value":"stale","domain":".chatgpt.com"}]}',
            session_factory=make_session,
        )
        self.assertTrue(res["mfa_enabled"])
        self.assertEqual(res["mfa_status"], "enabled")
        self.assertEqual(res["mfa_method"], "authenticator")
        self.assertEqual(res["totp_secret"], self.SECRET)
        self.assertEqual(res["recovery_codes"], ["RC-1", "RC-2"])
        self.assertTrue(sessions[0].closed)
        # Ensure stale cf_clearance was NOT injected
        cookie_names = {c.name for c in sessions[0].cookies.jar}
        self.assertNotIn("cf_clearance", cookie_names)

    def test_already_enabled_skips_enroll(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 7200)

        def handler(method, url, _payload, _headers):
            if method == "GET" and url.endswith("/backend-api/accounts/mfa_info"):
                return _FakeResp(200, {"mfa_enabled": True, "factors": {"totp": [{"id": "f1"}]}})
            raise AssertionError(f"Should not call {method} {url}")

        res = enable_totp_mfa_via_protocol(
            access_token=fresh_jwt,
            session_factory=lambda *a, **k: _FakeMfaHttp(handler),
        )
        self.assertTrue(res["mfa_enabled"])
        self.assertEqual(res["mfa_status"], "already_enabled")
        self.assertEqual(res["mfa_method"], "existing")
        self.assertEqual(res["totp_secret"], "")

    def test_recent_auth_403_triggers_pure_http_relogin_and_retries(self):
        old_jwt = _fake_jwt(int(time.time()) + 7200)
        new_jwt = _fake_jwt(int(time.time()) + 86400)
        account = MailAccount("u@icloud.com", "", "", "", "", openai_password="SecretPassword123!")

        def handler(method, url, payload, headers):
            auth = headers.get("authorization")
            if method == "GET" and url.endswith("/backend-api/accounts/mfa_info"):
                return _FakeResp(200, {"mfa_enabled": False})
            if method == "POST" and url.endswith("/backend-api/accounts/mfa/enroll"):
                if auth == f"Bearer {old_jwt}":
                    return _FakeResp(403, {"detail": "recent_authentication_required"})
                self.assertEqual(auth, f"Bearer {new_jwt}")
                return _FakeResp(200, {"secret": self.SECRET, "session_id": "sess_fresh"})
            if method == "POST" and url.endswith("/backend-api/accounts/mfa/user/activate_enrollment"):
                return _FakeResp(200, {"authenticator": "enabled"})
            raise AssertionError(f"Unexpected call: {method} {url}")

        with patch(
            "engines.protocol_login_core.adapter.login_account_via_protocol",
            return_value={
                "access_token": new_jwt,
                "session_json": '{"accessToken":"new"}',
                "storage_state_json": '{"cookies":[{"name":"oai-did","value":"did-2","domain":".chatgpt.com"}]}',
            },
        ) as mock_login:
            res = enable_totp_mfa_via_protocol(
                account=account,
                access_token=old_jwt,
                refresh_session_after_enable=False,
                session_factory=lambda *a, **k: _FakeMfaHttp(handler),
            )
        mock_login.assert_called_once()
        self.assertFalse(mock_login.call_args.kwargs["allow_cookie_refresh"])
        self.assertEqual(res["mfa_status"], "enabled")
        self.assertEqual(res["totp_secret"], self.SECRET)
        self.assertEqual(res["access_token"], new_jwt)

    def test_post_enable_auto_refreshes_session_with_new_totp_and_preserves_secret_on_error(self):
        pre_jwt = _fake_jwt(int(time.time()) + 7200)
        post_jwt = _fake_jwt(int(time.time()) + 864000)
        account = MailAccount("mfa_post@icloud.com", "", "", "", "", openai_password="SecretPassword123!")

        def handler(method, url, _payload, _headers):
            if method == "GET" and url.endswith("/backend-api/accounts/mfa_info"):
                return _FakeResp(200, {"mfa_enabled": False})
            if method == "POST" and url.endswith("/backend-api/accounts/mfa/enroll"):
                return _FakeResp(200, {"secret": self.SECRET, "session_id": "sess_post"})
            if method == "POST" and url.endswith("/backend-api/accounts/mfa/user/activate_enrollment"):
                return _FakeResp(200, {"success": True})
            raise AssertionError(f"Unexpected call: {method} {url}")

        captured_accounts = []

        def fake_login(acct, *_a, **kw):
            captured_accounts.append((acct.openai_totp_secret, acct.openai_mfa_enabled, kw.get("allow_cookie_refresh")))
            return {
                "access_token": post_jwt,
                "session_json": json.dumps({"accessToken": post_jwt}),
                "storage_state_json": '{"cookies":[{"name":"__Secure-next-auth.session-token","value":"mfa-sess","domain":".chatgpt.com"}]}',
            }

        with patch("engines.protocol_login_core.adapter.login_account_via_protocol", side_effect=fake_login):
            res = enable_totp_mfa_via_protocol(
                account=account,
                access_token=pre_jwt,
                session_factory=lambda *a, **k: _FakeMfaHttp(handler),
            )
        self.assertEqual(res["mfa_status"], "enabled")
        self.assertEqual(res["totp_secret"], self.SECRET)
        self.assertTrue(res["session_refreshed_after_mfa"])
        self.assertEqual(res["access_token"], post_jwt)
        self.assertIn("mfa-sess", res["storage_state_json"])
        self.assertEqual(captured_accounts, [(self.SECRET, True, False)])

        # Even if post-MFA relogin raises an error, the newly activated TOTP secret must still be returned!
        with patch("engines.protocol_login_core.adapter.login_account_via_protocol", side_effect=RuntimeError("network blip")):
            res2 = enable_totp_mfa_via_protocol(
                account=account,
                access_token=pre_jwt,
                session_factory=lambda *a, **k: _FakeMfaHttp(handler),
            )
        self.assertTrue(res2["mfa_enabled"])
        self.assertEqual(res2["totp_secret"], self.SECRET)
        self.assertFalse(res2["session_refreshed_after_mfa"])
        self.assertEqual(res2["access_token"], pre_jwt)

    def test_empty_200_activate_body_confirmed_via_mfa_info(self):
        fresh_jwt = _fake_jwt(int(time.time()) + 7200)
        info_calls = [0]

        def handler(method, url, _payload, _headers):
            if method == "GET" and url.endswith("/backend-api/accounts/mfa_info"):
                info_calls[0] += 1
                return _FakeResp(200, {"mfa_enabled": info_calls[0] >= 2})
            if method == "POST" and url.endswith("/backend-api/accounts/mfa/enroll"):
                return _FakeResp(200, {"secret": self.SECRET, "session_id": "s2"})
            if method == "POST" and url.endswith("/backend-api/accounts/mfa/user/activate_enrollment"):
                return _FakeResp(200, {})
            raise AssertionError(f"Unexpected call: {method} {url}")

        res = enable_totp_mfa_via_protocol(
            access_token=fresh_jwt,
            session_factory=lambda *a, **k: _FakeMfaHttp(handler),
        )
        self.assertEqual(info_calls[0], 2)
        self.assertEqual(res["mfa_status"], "enabled")
        self.assertEqual(res["totp_secret"], self.SECRET)

    def test_worker_configure_security_mfa_only_uses_protocol_without_playwright(self):
        account = MailAccount("mfa@icloud.com", "", "", "", "", openai_password="Pass123!")
        proxy = SimpleNamespace(chain_url="", dynamic_proxy="", local_proxy="http://127.0.0.1:7890")
        worker = OpenAIRegisterPayLinkWorker(account, "GPT 安全设置", True, proxy, proxy, Mock())
        worker.existing_access_token = "tok-live"
        persisted: list[str] = []

        fake_mfa = {
            "password_status": "skipped",
            "mfa_status": "enabled",
            "status": "enabled",
            "mfa_enabled": True,
            "mfa_method": "authenticator",
            "totp_secret": self.SECRET,
            "recovery_codes": [],
            "access_token": "tok-live",
            "session_json": "",
            "storage_state_json": '{"cookies":[]}',
        }
        with patch("engines.protocol_login_core.protocol_mfa.enable_totp_mfa_via_protocol", return_value=fake_mfa) as mock_mfa, \
             patch("engines.register_worker.sync_playwright", side_effect=AssertionError("Playwright must not be called!")):
            res = worker.configure_account_security_from_saved_session(
                '{"cookies":[]}',
                new_password="",
                enable_authenticator_mfa=True,
                on_credentials_updated=persisted.append,
            )

        mock_mfa.assert_called_once()
        self.assertEqual(res["mfa_status"], "enabled")
        self.assertEqual(account.openai_totp_secret, self.SECRET)
        self.assertTrue(account.openai_mfa_enabled)
        self.assertEqual(persisted, ["mfa"])

    def test_cancel_before_start_raises_task_cancelled(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(TaskCancelledError):
            enable_totp_mfa_via_protocol(
                access_token="tok",
                stop_event=stop,
                session_factory=lambda *a, **k: self.fail("Should not create HTTP session after cancel"),
            )


if __name__ == "__main__":
    unittest.main()
